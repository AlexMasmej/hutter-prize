import base64
import hashlib
import json
import unittest
from urllib.error import HTTPError

from .collector import REPO, digest, receipt, scan

HEAD, BASE, SOURCE = "a" * 40, "b" * 40, "c" * 40
MANIFEST_PATH = "submissions/alice.json"


def pr():
    return {"number": 17, "user": {"id": 101, "login": "Alice"}, "base": {"sha": BASE, "repo": {"full_name": REPO}},
            "head": {"sha": HEAD, "repo": {"full_name": "Alice/hutter-prize"}}}


def manifest():
    return {"submission_version": 2, "mission_id": "hutter-prize", "benchmark_version": "hutter-enwik9-v1",
            "kind": "improvement", "github_id": "101", "login": "alice", "commit": SOURCE, "parent_id": "4" * 64,
            "title": "Test candidate", "hypothesis": "Alter the order for improved compression.",
            "recipe": {"format": "self-extracting", "compressor_sha256": "5" * 64, "archive_sha256": "6" * 64,
                       "decompressor_sha256": None, "compress_options": [], "decompress_options": []}}


def blob(raw):
    sha = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    return {"sha": sha, "type": "file", "path": MANIFEST_PATH, "encoding": "base64", "size": len(raw),
            "content": base64.b64encode(raw).decode()}


class Api:
    def __init__(self):
        self.items = {HEAD: blob(json.dumps(manifest()).encode())}
        self.status = "ahead"
        self.lookup = []

    def __call__(self, path, **params):
        self.lookup.append((path, params))
        if path == "pulls":
            return [pr()]
        if path == "contents/" + MANIFEST_PATH:
            if params["ref"] not in self.items:
                raise HTTPError("", 404, "", {}, None)
            return self.items[params["ref"]]
        if path == f"compare/{SOURCE}...{HEAD}":
            return {"status": self.status, "merge_base_commit": {"sha": SOURCE}}
        raise AssertionError(path)


class MemoryStore:
    def __init__(self):
        self.rows = {}

    def cursor(self):
        return 1, 0

    def exists(self, key):
        return key in self.rows

    def create(self, key, row):
        assert key not in self.rows
        self.rows[key] = row

    def advance(self, page, generation):
        assert page == 1 and generation == 0


class IntakeTests(unittest.TestCase):
    def test_valid_receipt_binds_author_revision_and_submission(self):
        result = receipt(pr(), Api())
        self.assertEqual(result["status"], "received")
        self.assertEqual(result["submissionId"], digest(manifest()))
        self.assertEqual(result["submission"], manifest())
        self.assertEqual((result["githubId"], result["head"], result["base"]), ("101", HEAD, BASE))
        self.assertFalse(result["eligibleForPrize"])

    def test_attribution_lineage_and_integrity(self):
        api = Api()
        candidate = pr()
        candidate["user"]["id"] = 55
        self.assertEqual(receipt(candidate, api)["status"], "rejected")
        api.status = "diverged"
        self.assertEqual(receipt(pr(), api)["status"], "rejected")
        api.items[HEAD]["sha"] = "0" * 40
        self.assertEqual(receipt(pr(), api)["reason"], "Git blob identity mismatch")

    def test_duplicate_or_missing_manifest_is_ordinary(self):
        api = Api()
        api.items[BASE] = api.items[HEAD]
        self.assertEqual(receipt(pr(), api)["status"], "ordinary_pr")
        del api.items[HEAD]
        self.assertEqual(receipt(pr(), api)["status"], "ordinary_pr")

    def test_duplicate_keys_and_wrong_mission_are_rejected(self):
        api = Api()
        raw = json.dumps(manifest()).replace('"kind":', '"kind":"replication","kind":')
        api.items[HEAD] = blob(raw.encode())
        self.assertEqual(receipt(pr(), api)["status"], "rejected")
        api.items[HEAD] = blob(json.dumps({**manifest(), "mission_id": "other"}).encode())
        self.assertEqual(receipt(pr(), api)["status"], "rejected")

    def test_retry_uses_existing_revision_receipt(self):
        api, store = Api(), MemoryStore()
        self.assertEqual(scan(store, api)["observed"], {"received": 1})
        api.lookup.clear()
        self.assertEqual(scan(store, api)["observed"], {})
        self.assertEqual([path for path, _ in api.lookup], ["pulls"])


if __name__ == "__main__":
    unittest.main()
