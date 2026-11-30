import hashlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import candidate
from .test_collector import Api, pr, HEAD
from research.protocol import canonical, digest, strict_load


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.api = Api()
        self.row = candidate.receipt(pr(), self.api)
        self.sub = self.row["submission"]
        self.policy = {"environment": {"image_sha256": "1" * 64}, "machine_attestation": {"runner_sha256": "2" * 64}}
        self.parent = {"id": self.sub["parent_id"], "mission_id": self.sub["mission_id"],
                       "benchmark_version": self.sub["benchmark_version"], "total_bytes": 100424672,
                       "verification": {"policy_sha256": digest(self.policy),
                                        "environment_sha256": digest(self.policy["environment"])}}

    def current(self, path, **kwargs):
        if path == "pulls/17":
            return {**pr(), "state": "open", "base": {**pr()["base"], "ref": "main"}}
        return self.api(path, **kwargs)

    def test_recheck_rejects_moved_revision(self):
        candidate.current_revision(self.row, self.current)
        with self.assertRaisesRegex(ValueError, "superseded"):
            candidate.current_revision({**self.row, "head": "9" * 40}, self.current)

    def test_wrong_policy_and_wrong_signed_parent_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unapproved"):
            candidate.verified_inputs(self.row, self.policy, {}, "0" * 64)
        with patch.object(candidate, "validate_trust"), patch.object(candidate, "verify_bundle", return_value={**self.parent, "id": "0"*64}):
            with self.assertRaisesRegex(ValueError, "verified parent"):
                candidate.verified_inputs(self.row, self.policy, {}, digest(self.policy))

    def test_step_boundary_and_repeat_safe_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, data in (("receipt", self.row), ("policy", self.policy), ("bundle", {})):
                (root/name).write_bytes(canonical(data))
            stage_args = SimpleNamespace(receipt=root/"receipt", policy=root/"policy", parent_bundle=root/"bundle",
                                         policy_sha256=digest(self.policy), out=root/"stages")
            calls = []

            def download(url, path, maximum, expected=None):
                calls.append(url)
                path.write_bytes(b"fixture")
                return hashlib.sha256(b"fixture").hexdigest()

            with patch.object(candidate, "validate_trust"), patch.object(candidate, "verify_bundle", return_value=self.parent), \
                    patch.object(candidate, "github", side_effect=self.current), patch.object(candidate, "download", side_effect=download):
                stage_dir = candidate.stage(stage_args)
                self.assertEqual(candidate.stage(stage_args), stage_dir)
            self.assertEqual(len(calls), 2)
            self.assertTrue(calls[0].endswith(self.sub["recipe"]["compressor_sha256"]))
            stamp = strict_load(stage_dir / "stage.json")
            args = SimpleNamespace(stage=stage_dir, stage_sha256=digest(stamp), policy_sha256=digest(self.policy),
                                   out=root/"measurements", scratch=root/"scratch", corpus=root/"corpus", cpu=0)

            def score(a):
                self.assertEqual(strict_load(a.parent)["id"], self.sub["parent_id"])
                self.assertEqual(strict_load(a.submission), self.sub)
                a.out.mkdir()
                (a.out/"run.json").write_bytes(canonical({"submission_id": digest(self.sub)}))
                return 123

            with patch.object(candidate, "validate_trust"), patch.object(candidate, "verify_bundle", return_value=self.parent), \
                    patch.object(candidate.hutter_run, "runner_digest", return_value="2"*64), \
                    patch.object(candidate.hutter_run, "signed_candidate", side_effect=score) as runner, \
                    patch.object(candidate, "github", side_effect=AssertionError("Offline measurement used network")):
                path = candidate.measure(args)
                self.assertEqual(candidate.measure(args), path)
                self.assertEqual(strict_load(path/"preliminary-score.json")["totalBytes"], 123)
                self.assertEqual(runner.call_count, 1)
                args.stage_sha256 = "0"*64
                with self.assertRaisesRegex(ValueError, "Stage digest"):
                    candidate.measure(args)


if __name__ == "__main__":
    unittest.main()
