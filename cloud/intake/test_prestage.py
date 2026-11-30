import hashlib
from pathlib import Path
import tempfile
import unittest

from cloud.intake import collector, prestage, prestage_job
from cloud.intake.test_collector import Api, BASE, HEAD, blob, manifest, pr
from research.hutter_baseline import CORPUS_SHA256, reference
from research.protocol import canonical, digest, strict_load


class Memory:
    def __init__(self):
        self.blobs, self.data = {}, {}

    def get(self, key):
        return self.data.get(key)

    def read(self, key, **kwargs):
        if key in self.blobs:
            return {"generation": "1", "size": str(len(self.blobs[key]))}
        return self.get(key) if kwargs.get("alt") == "media" else {"generation": "1"} if key in self.data else None

    def put_json(self, key, doc, generation=0):
        if key in self.data and not generation:
            return None
        self.data[key] = doc
        return {"generation": "1"}

    def put(self, key, stream, size, *_):
        if key in self.blobs:
            return None
        self.blobs[key] = stream.read()
        assert len(self.blobs[key]) == size
        return self.read(key)

    def copy_blob(self, item, file):
        data = self.blobs[item["object"][len(collector.PREFIX):]]
        assert hashlib.sha256(data).hexdigest() == item["sha256"]
        file.write_bytes(data)


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.store, self.api = Memory(), Api()
        self.raw = b"opaque binary"
        m = manifest()
        m["parent_id"] = digest(reference())
        m["recipe"]["compressor_sha256"] = hashlib.sha256(self.raw).hexdigest()
        self.api.items[HEAD] = blob(canonical(m))
        self.current_pr = {**pr(), "state": "open", "base": {**pr()["base"], "ref": "main"}}
        row = collector.receipt(self.current_pr, self.api)
        self.store.data[f"revisions/17/{HEAD}/{BASE}.json"] = row
        self.slot = prestage.QUEUE + "slots/01/"

    def current(self, path, **params):
        if path == "pulls/17":
            return self.current_pr
        return self.api(path, **params)

    def download(self, url, path, limit, expected=None):
        b = self.raw if expected else b"opaque tar"
        path.write_bytes(b)
        sha = hashlib.sha256(b).hexdigest()
        assert expected is None or sha == expected
        return sha

    def test_immutable_queue_and_digest_bound_restoration(self):
        self.assertEqual(prestage.scan(self.store, 1, self.current, self.download, now=5)["state"], "staged")
        self.assertEqual(prestage.scan(self.store, 1, self.current, self.download, now=6)["state"], "idle")
        ticket = self.store.data[self.slot + "ready.json"]
        self.assertEqual(len(self.store.blobs), 2)
        env = {"cpu_model": "Test CPU", "platform": "linux-x86_64", "image_sha256": "7"*64,
               "dataset_sha256": CORPUS_SHA256, "geekbench5_single_core": 123, "logical_cpus": 1,
               "memory_limit_bytes": 10_000_000_000, "disk_limit_bytes": 60_000_000_000,
               "command_profile": "cmix-enwik9-v1"}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "stage"
            result = prestage.restore(self.store, ticket, digest(ticket), env, out)
            self.assertEqual(result["stageSha256"], digest(strict_load(out / "stage.json")))
            self.assertEqual((out / "source.tar.gz").read_bytes(), b"opaque tar")
            with self.assertRaisesRegex(ValueError, "Untrusted"):
                prestage.restore(self.store, ticket, "0"*64, env, out)
            bad = {**ticket, "files": [{**item, "object": "private/unknown"} for item in ticket["files"]]}
            with self.assertRaisesRegex(ValueError, "Invalid content-addressed"):
                prestage.restore(self.store, bad, digest(bad), env, Path(tmp)/"bad")

    def test_current_revision_rechecked_before_queue_and_dispatch(self):
        def race(*args):
            self.current_pr["draft"] = True
            return self.download(*args)
        result = prestage.scan(self.store, 1, self.current, race, now=100)
        self.assertEqual(result["state"], "superseded")
        self.assertNotIn(self.slot+"ready.json", self.store.data)
        self.current_pr["draft"] = False
        self.assertEqual(prestage.scan(self.store, 1, self.current, self.download, now=110)["state"], "reserved")
        self.assertEqual(prestage.scan(self.store, 1, self.current, self.download, now=1080)["state"], "staged")
        ticket = self.store.data[self.slot+"ready.json"]
        self.current_pr["base"]["sha"] = "3"*40
        prestage.check_live(ticket,self.current)
        self.current_pr["state"] = "closed"
        with self.assertRaisesRegex(ValueError, "no longer"):
            prestage.check_live(ticket,self.current)

    def test_fixed_capacity_and_explicit_retry_limit(self):
        self.assertEqual(prestage.own_slot(self.store, {"x": 1}, 1), self.slot)
        self.assertIsNone(prestage.own_slot(self.store, {"x": 2}, 1))
        for n in range(prestage.ATTEMPTS):
            self.assertTrue(prestage.take_attempt(self.store, self.slot, n*1000))
            self.assertFalse(prestage.take_attempt(self.store, self.slot, n*1000+10))
        self.assertFalse(prestage.take_attempt(self.store, self.slot, 99999))
        with self.assertRaisesRegex(ValueError, "digest"):
            prestage_job.job("b", "sa", 1, "python:latest")


if __name__ == "__main__":
    unittest.main()
