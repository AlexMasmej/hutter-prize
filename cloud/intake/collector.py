"""Collect immutable, attributed enwik9 research manifests; never execute PR code."""
import base64
import hashlib
import json
import os
import re
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from research.protocol import HUTTER_MISSION, HUTTER_VERSION, SLUG, canonical, digest, validate_submission

REPO = "AlexMasmej/hutter-prize"
PREFIX = "hutter/intake/v1/"
PAGE_SIZE = 5
SHA = re.compile(r"[a-f0-9]{40}")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def github(path, **params):
    url = f"https://api.github.com/repos/{REPO}/{path}?" + urlencode(params)
    request = Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "hutter-intake/1"})
    with build_opener(NoRedirect()).open(request, timeout=20) as response:
        data = response.read(4 * 1024 * 1024 + 1)
    if len(data) > 4 * 1024 * 1024:
        raise RuntimeError("GitHub response exceeded the intake limit")
    return json.loads(data)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def distinct_keys(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, "Duplicate manifest key")
        obj[key] = value
    return obj


def parse_manifest(raw, author):
    try:
        payload = validate_submission(json.loads(raw.decode("utf8"), object_pairs_hook=distinct_keys))
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise ValueError("Invalid submission manifest") from exc
    require(payload["mission_id"] == HUTTER_MISSION and payload["benchmark_version"] == HUTTER_VERSION,
            "Wrong benchmark")
    require(payload["kind"] in ("improvement", "replication"), "Use an improvement or replication manifest")
    require(payload["github_id"] == str(author["id"]) and payload["login"] == author["login"].lower(),
            "Manifest attribution differs from the GitHub PR author")
    return payload


def receipt(pr, api):
    head, base = pr["head"]["sha"], pr["base"]["sha"]
    # Read both endpoints by immutable revision. A concurrent force-push cannot substitute a different blob.
    if not SHA.fullmatch(head) or not SHA.fullmatch(base) or pr["base"]["repo"]["full_name"].lower() != REPO.lower():
        raise RuntimeError("Malformed PR revision from GitHub")
    result = {"version": 1, "repository": REPO, "number": pr["number"], "base": base, "head": head,
              "githubId": str(pr["user"]["id"]), "sourceRepository": pr["head"]["repo"]["full_name"],
              "eligibleForPrize": False}
    login = pr["user"]["login"].lower()
    if not re.fullmatch(SLUG, login):
        return {**result, "status": "ordinary_pr"}
    path = f"submissions/{login}.json"

    def file_at(revision):
        try:
            return api("contents/" + path, ref=revision)
        except HTTPError as exc:
            if exc.code != 404:
                raise
            exc.close()
            return None

    item = file_at(head)
    if item is None:
        return {**result, "status": "ordinary_pr"}
    try:
        require(isinstance(item, dict) and item.get("type") == "file" and item.get("path") == path
                and item.get("encoding") == "base64" and 0 < item.get("size", 0) <= 131072,
                "Expected a regular JSON file of at most 128 KiB")
        previous = file_at(base)
        if isinstance(previous, dict) and previous.get("sha") == item["sha"]:
            return {**result, "status": "ordinary_pr"}
        raw = base64.b64decode(item["content"].replace("\n", ""), validate=True)
        blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        require(len(raw) == item["size"] and blob == item["sha"], "Git blob identity mismatch")
        payload = parse_manifest(raw, pr["user"])
        try:
            lineage = api(f"compare/{payload['commit']}...{head}", per_page=1, page=2)
        except HTTPError as exc:
            if exc.code not in (404, 422):
                raise
            exc.close()
            raise ValueError("The pinned source commit is unavailable") from exc
        require(lineage.get("status") in ("ahead", "identical") and
                (lineage.get("merge_base_commit") or {}).get("sha") == payload["commit"],
                "The pinned source commit is outside this PR history")
        return {**result, "status": "received", "manifestPath": path, "manifestBlob": blob,
                "submissionId": digest(payload), "submission": payload}
    except ValueError as exc:
        return {**result, "status": "rejected", "reason": str(exc)}


def scan(store, api=github):
    page, generation = store.cursor()
    batch = api("pulls", state="open", base="main", sort="created", direction="asc", per_page=PAGE_SIZE, page=page)
    observed = {}
    for pr in batch:
        if pr.get("draft") or not pr["head"].get("repo"):
            continue
        num, head, base = pr["number"], pr["head"]["sha"], pr["base"]["sha"]
        require(type(num) is int and num > 0 and SHA.fullmatch(head) and SHA.fullmatch(base), "Invalid PR identity")
        key = f"revisions/{num}/{head}/{base}.json"
        if store.exists(key):
            continue
        row = receipt(pr, api)
        store.create(key, row)
        observed[row["status"]] = observed.get(row["status"], 0) + 1
    store.advance(page + 1 if len(batch) == PAGE_SIZE else 1, generation)
    return {"page": page, "examined": len(batch), "observed": observed}


class Gcs:
    def __init__(self, bucket):
        self.bucket = quote(bucket, safe="")
        self.opener = build_opener(NoRedirect())
        metadata = Request("http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
                           headers={"Metadata-Flavor": "Google"})
        with self.opener.open(metadata, timeout=5) as response:
            self.auth = {"Authorization": "Bearer " + json.load(response)["access_token"]}

    def read(self, key, **params):
        url = "https://storage.googleapis.com/storage/v1/b/" + self.bucket + "/o/" + quote(PREFIX + key, safe="")
        req = Request(url + "?" + urlencode(params), headers=self.auth)
        try:
            with self.opener.open(req, timeout=20) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code != 404:
                raise
            exc.close()
            return None

    def cursor(self):
        meta = self.read("cursor.json", fields="generation")
        if meta is None:
            return 1, 0
        generation = int(meta["generation"])
        obj = self.read("cursor.json", generation=generation, alt="media")
        if obj is None:
            raise RuntimeError("Cursor advanced during scan setup; retry")
        page = obj["page"]
        require(type(page) is int and page > 0, "Invalid intake cursor")
        return page, generation

    def exists(self, key):
        return self.read(key, fields="generation") is not None

    def write(self, key, row, generation):
        query = urlencode({"uploadType": "media", "name": PREFIX + key, "ifGenerationMatch": generation})
        url = "https://storage.googleapis.com/upload/storage/v1/b/" + self.bucket + "/o?" + query
        req = Request(url, data=canonical(row), headers={**self.auth, "Content-Type": "application/json"})
        try:
            with self.opener.open(req, timeout=30):
                pass
        except HTTPError as exc:
            if exc.code != 412:
                raise
            exc.close()

    def create(self, key, row):
        self.write(key, row, 0)

    def advance(self, page, generation):
        self.write("cursor.json", {"page": page}, generation)


if __name__ == "__main__":
    print(json.dumps(scan(Gcs(os.environ["HUTTER_INTAKE_BUCKET"]))))
