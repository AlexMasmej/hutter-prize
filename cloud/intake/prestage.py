"""Queue immutable research bundles without executing submitted binaries on the staging service."""
import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request

from cloud.intake import candidate, collector
from research.hutter_baseline import reference
from research.protocol import canonical, digest, require, strict_load

QUEUE = "staging/v1/"
SCHEMA = "hutter-research-queue-v1"
SOURCE_LIMIT = 1_000_000_000
# GitHub imposes a 100 MiB limit per regular Git blob. Raw LFS pointers fail the submitted hash check.
BINARY_LIMIT = 100 * 1024 * 1024
ATTEMPTS = 3
JOB_SECONDS = 900


class Store(collector.Gcs):
    def get(self, key):
        return self.read(key, alt="media")

    def put(self, key, stream, size, content_type, generation=0):
        query = urlencode({"uploadType": "media", "name": collector.PREFIX + key, "ifGenerationMatch": generation,
                           "fields": "generation,size"})
        url = "https://storage.googleapis.com/upload/storage/v1/b/" + self.bucket + "/o?" + query
        req = Request(url, data=stream, headers={**self.auth, "Content-Type": content_type, "Content-Length": str(size)})
        try:
            with self.opener.open(req, timeout=180) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code != 412:
                raise
            exc.close()
            return None

    def put_json(self, key, value, generation=0):
        data = canonical(value)
        return self.put(key, io.BytesIO(data), len(data), "application/json", generation)

    def copy_blob(self, item, file):
        key = quote(item["object"], safe="")
        query = urlencode({"alt": "media", "generation": item["generation"]})
        url = "https://storage.googleapis.com/storage/v1/b/" + self.bucket + "/o/" + key + "?" + query
        sha, size = hashlib.sha256(), 0
        with self.opener.open(Request(url, headers=self.auth), timeout=180) as src, file.open("xb") as dst:
            for data in iter(lambda: src.read(1024 * 1024), b""):
                size += len(data)
                require(size <= item["bytes"], "Blob exceeds ticket size")
                dst.write(data)
                sha.update(data)
        require(size == item["bytes"] and sha.hexdigest() == item["sha256"], "Queued blob failed verification")


def own_slot(store, ident, cap):
    for number in range(1, cap + 1):
        key = QUEUE + f"slots/{number:02}/"
        owner = store.get(key + "owner.json")
        if owner is None:
            if store.put_json(key + "owner.json", ident) is not None:
                return key
            owner = store.get(key + "owner.json")
        if owner == ident:
            return key
    return None


def take_attempt(store, slot, now):
    # The Cloud Run timeout is shorter than this lease. Slots and attempt records are never recycled.
    for number in range(1, ATTEMPTS + 1):
        key = slot + f"attempt-{number}.json"
        attempt = store.get(key)
        if attempt is None:
            return store.put_json(key, {"started": now}) is not None
        if attempt["started"] + JOB_SECONDS + 60 > now:
            return False
    return False


def stage_bytes(store, row, sub, download):
    repo = row["sourceRepository"]
    require(re.fullmatch(r"[a-zA-Z0-9-]{1,39}/[a-zA-Z0-9_.-]{1,100}", repo)
            and repo.split("/")[1] not in (".", ".."), "Invalid GitHub repository")
    commit = sub["commit"]
    artifacts = {sub["recipe"]["compressor_sha256"], sub["recipe"]["decompressor_sha256"]} - {None}
    sources = [(sha, f"https://raw.githubusercontent.com/{repo}/{commit}/artifacts/{sha}", BINARY_LIMIT, sha)
               for sha in sorted(artifacts)]
    sources.append(("source.tar.gz", f"https://codeload.github.com/{repo}/tar.gz/{commit}", SOURCE_LIMIT, None))
    files = []
    with tempfile.TemporaryDirectory() as tmp:
        for name, url, limit, expected in sources:
            file = Path(tmp) / name
            sha = download(url, file, limit, expected)
            size = file.stat().st_size
            key = QUEUE + "blobs/" + sha
            with file.open("rb") as src:
                obj = store.put(key, src, size, "application/octet-stream")
            if obj is None:
                obj = store.read(key, fields="generation,size")
            require(obj and int(obj["size"]) == size, "Stored blob size differs")
            files.append({"name": name, "sha256": sha, "bytes": size,
                          "generation": str(obj["generation"]), "object": collector.PREFIX + key})
            file.unlink()
    return {"schema": SCHEMA, "receipt": row, "eligibleForPrize": False, "files": files}


def eligible_pr(pr):
    return (not pr.get("draft") and pr["head"].get("repo") and type(pr["number"]) is int and pr["number"] > 0
            and collector.SHA.fullmatch(pr["head"]["sha"]) and collector.SHA.fullmatch(pr["base"]["sha"]))


def scan(store, cap, api=collector.github, fetch=candidate.download, now=None):
    require(type(cap) is int and 1 <= cap <= 20, "Invalid lifetime trial cap")
    now = int(datetime.now(timezone.utc).timestamp()) if now is None else now
    cursor_key = QUEUE + "cursor.json"
    meta = store.read(cursor_key, fields="generation")
    gen = int(meta["generation"]) if meta else 0
    cursor = store.read(cursor_key, generation=gen, alt="media") if gen else {"page": 1}
    require(isinstance(cursor, dict) and type(cursor.get("page")) is int and cursor["page"] > 0,
            "Staging cursor changed; retry")
    page = cursor["page"]
    prs = api("pulls", state="open", base="main", sort="created", direction="asc", page=page, per_page=collector.PAGE_SIZE)
    state = "idle"
    for pr in prs:
        if not eligible_pr(pr):
            continue
        number, head, base = pr["number"], pr["head"]["sha"], pr["base"]["sha"]
        row = store.get(f"revisions/{number}/{head}/{base}.json")
        if row is None or row.get("status") != "received":
            continue
        sub = candidate.received_submission(row)
        if sub["parent_id"] != digest(reference()):
            continue
        require(row["number"] == number and row["head"] == head and row["base"] == base, "Receipt key mismatch")
        ident = {"number": number, "head": head, "submissionId": row["submissionId"]}
        slot = own_slot(store, ident, cap)
        if slot is None:
            state = "capacity"
            continue
        if store.get(slot + "ready.json") or store.get(slot + "rejected.json"):
            continue
        if not take_attempt(store, slot, now):
            state = "reserved"
            continue
        try:
            candidate.current_revision(row, api)
            ticket = stage_bytes(store, row, sub, fetch)
            candidate.current_revision(row, api)
        except (ValueError, HTTPError) as exc:
            if isinstance(exc, HTTPError) and exc.code not in (404, 410):
                raise
            # PR or base can advance during a download. Keep the slot retryable for a fresh receipt.
            if isinstance(exc, ValueError) and str(exc).startswith(("PR closed", "Receipt differs")):
                state = "superseded"
            else:
                store.put_json(slot + "rejected.json", {**ident, "reason": str(exc)[:200]})
                state = "rejected"
        else:
            store.put_json(slot + "ready.json", ticket)
            state = "staged"
        break
    store.put_json(cursor_key, {"page": page + 1 if len(prs) == collector.PAGE_SIZE else 1}, gen)
    return {"page": page, "examined": len(prs), "state": state, "slotCap": cap}


def check_live(ticket, api=collector.github):
    row = ticket["receipt"]
    pr = api(f"pulls/{row['number']}")
    require(pr["state"] == "open" and pr["base"]["ref"] == "main" and eligible_pr(pr)
            and pr["head"]["sha"] == row["head"], "Queued PR is no longer current")
    current = collector.receipt(pr, api)
    # Unrelated merges can advance main while all submitted inputs remain identical.
    require(current == {**row, "base": pr["base"]["sha"]}, "Queued manifest no longer matches its live PR")


def restore(store, ticket, ticket_sha256, env, out, recheck_github=False):
    from cloud.intake import research_trial
    require(digest(ticket) == ticket_sha256 and ticket["schema"] == SCHEMA and ticket["eligibleForPrize"] is False,
            "Untrusted research queue ticket")
    if recheck_github:
        check_live(ticket)
    row = ticket["receipt"]
    descriptor = reference()
    sub, stamp = research_trial.inputs(row, descriptor, env)
    expected = {sub["recipe"]["compressor_sha256"], sub["recipe"]["decompressor_sha256"], "source.tar.gz"} - {None}
    items = ticket["files"]
    require(len(items) == len(expected) and {i["name"] for i in items} == expected, "Incorrect bundle files")
    out.parent.mkdir(parents=True, exist_ok=True)
    require(not out.exists(), "Destination must be new")
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        stage = Path(tmp) / "bundle"
        stage.mkdir(mode=0o700)
        for name, value in (("receipt", row), ("reference", descriptor), ("environment", env)):
            (stage / (name + ".json")).write_bytes(canonical(value))
        for item in items:
            name, sha = item["name"], item["sha256"]
            require(re.fullmatch(r"[0-9a-f]{64}", sha) and (name == "source.tar.gz" or name == sha)
                    and item["object"] == collector.PREFIX + QUEUE + "blobs/" + sha
                    and re.fullmatch(r"[1-9][0-9]{0,30}", item["generation"])
                    and type(item["bytes"]) is int and 0 < item["bytes"] <= (SOURCE_LIMIT if name == "source.tar.gz" else BINARY_LIMIT),
                    "Invalid content-addressed file")
            store.copy_blob(item, stage / name)
        source_sha = next(i["sha256"] for i in items if i["name"] == "source.tar.gz")
        manifest = {"inputs": stamp, "sourceSha256": source_sha}
        (stage / "stage.json").write_bytes(canonical(manifest))
        stage.rename(out)
    return {"stageDirectory": str(out), "stageSha256": digest(manifest)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    launch, unpack, check = (modes.add_parser(x) for x in ("scan", "restore", "check-live"))
    check.add_argument("--ticket", type=Path, required=True)
    check.add_argument("--ticket-sha256", required=True)
    for p in (launch, unpack):
        p.add_argument("--bucket", default=os.environ.get("HUTTER_INTAKE_BUCKET"))
    launch.add_argument("--max-stages", type=int, default=os.environ.get("HUTTER_STAGE_LIMIT"))
    for key in ("ticket", "environment", "out"):
        unpack.add_argument("--" + key, type=Path, required=True)
    unpack.add_argument("--ticket-sha256", required=True)
    unpack.add_argument("--recheck-github", action="store_true", help="Recheck PR when the controller has not already done so")
    args = parser.parse_args()
    if args.mode == "check-live":
        ticket = strict_load(args.ticket)
        require(digest(ticket) == args.ticket_sha256 and ticket["schema"] == SCHEMA, "Untrusted queue ticket")
        check_live(ticket)
        print(json.dumps({"current": True}))
        return
    require(args.bucket, "Missing intake bucket")
    store = Store(args.bucket)
    if args.mode == "scan":
        result = scan(store, args.max_stages)
    else:
        result = restore(store, strict_load(args.ticket), args.ticket_sha256, strict_load(args.environment), args.out, args.recheck_github)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
