import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cloud.intake import candidate, research_trial as trial
from cloud.intake.test_collector import Api, HEAD, blob, manifest, pr
from research import hutter, hutter_baseline
from research.protocol import canonical, digest, strict_load


class UnsignedResearch(unittest.TestCase):
    def setUp(self):
        self.reference = hutter_baseline.reference()
        sub = manifest()
        sub["parent_id"] = digest(self.reference)
        self.api = Api()
        self.api.items[HEAD] = blob(json.dumps(sub).encode())
        self.row = candidate.receipt(pr(), self.api)
        self.env = {"image_sha256": "0" * 64, "dataset_sha256": hutter_baseline.CORPUS_SHA256,
                    "geekbench5_single_core": 1200, "cpu_model": "test machine", "platform": "linux-x86_64",
                    "logical_cpus": 1, "memory_limit_bytes": 1000000, "disk_limit_bytes": 100000000000,
                    "command_profile": "cmix-enwik9-v1"}

    def test_only_exact_reference_and_environment(self):
        trial.inputs(self.row, self.reference, self.env)
        with self.assertRaisesRegex(ValueError, "Incorrect July reference"):
            trial.inputs(self.row, {**self.reference, "value": self.reference["value"] + 1}, self.env)
        with self.assertRaisesRegex(ValueError, "Research environment"):
            trial.inputs(self.row, self.reference, {**self.env, "dataset_sha256": "2" * 64})
        other = {**self.row["submission"], "parent_id": "a" * 64}
        with self.assertRaisesRegex(ValueError, "research reference as parent"):
            trial.inputs({**self.row, "submission": other, "submissionId": digest(other)}, self.reference, self.env)

    def test_research_path_verifies_measurement_and_publishes_only_unsigned_score(self):
        def download(url, path, limit, expected=None):
            path.write_bytes(b"pinned source")
            return hashlib.sha256(path.read_bytes()).hexdigest()

        def measure(worker, env, recipe, *, wall_seconds):
            self.assertEqual(wall_seconds, 1800)
            worker.out.mkdir()
            return {"archive_bytes": 222, "compressor_bytes": 333, "decompressor_bytes": 0,
                    **{k: recipe[k] for k in ("archive_sha256", "compressor_sha256", "decompressor_sha256")},
                    "input_bytes": hutter.CORPUS_SIZE, "output_bytes": hutter.CORPUS_SIZE,
                    "input_sha1": hutter.CORPUS_SHA1, "input_sha256": env["dataset_sha256"],
                    "output_sha256": env["dataset_sha256"], "byte_identical": True, "compress_seconds": 1,
                    "decompress_seconds": 2, "compression_log_sha256": "1"*64, "decompression_log_sha256": "2"*64}

        def api(path, **kw):
            return {**pr(), "state": "open", "base": {**pr()["base"], "ref": "main"}} if path == "pulls/17" else self.api(path, **kw)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "receipt").write_bytes(canonical(self.row))
            bounded = dict(self.env, research_wall_seconds=1800)
            del bounded["geekbench5_single_core"]
            (root / "env").write_bytes(canonical(bounded))
            request = SimpleNamespace(receipt=root / "receipt", environment=root / "env", reference=None, out=root / "stage")
            with patch.object(candidate, "github", api), patch.object(candidate, "download", side_effect=download):
                directory = trial.stage(request)
            run = SimpleNamespace(stage=directory, stage_sha256=digest(strict_load(directory / "stage.json")),
                                  out=root / "outputs", scratch=root, corpus=root / "enwik9", cpu=0)
            with patch.object(trial.hutter_run, "measure_files", side_effect=measure) as perform:
                target = trial.measure(run)
                self.assertEqual(trial.measure(run), target)
                perform.assert_called_once()
                result = strict_load(target / "research-score.json")
                self.assertFalse(result["eligibleForPrize"])
                self.assertIsNone(result["geekbench5SingleCore"])
                self.assertEqual(result["researchWallSeconds"], 1800)
                with self.assertRaises(ValueError):
                    trial.trial_total(self.row["submission"], bounded, {**result["measurement"], "compress_seconds": 1800})
                with self.assertRaises(ValueError):
                    hutter.validate_environment(bounded)
                self.assertEqual(result["totalBytes"], 555)
                self.assertEqual(result["bytesBelowReference"], self.reference["value"] - 555)
                self.assertEqual({p.name for p in target.iterdir()}, {"research-score.json"})
                (directory / "stage.json").write_bytes(canonical({"inputs": {}}))
                with self.assertRaisesRegex(ValueError, "trusted dispatch"):
                    trial.measure(run)
                perform.assert_called_once()
