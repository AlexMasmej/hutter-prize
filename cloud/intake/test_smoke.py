from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cloud.intake import smoke
from research import hutter, hutter_baseline, hutter_run
from research.protocol import canonical, strict_load


class InfrastructureSmoke(unittest.TestCase):
    def test_unsigned_control_uses_whole_corpus_and_separate_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codec = root / "test-control"
            codec.write_bytes(b"copy")
            env = {"image_sha256": "0" * 64, "dataset_sha256": hutter_baseline.CORPUS_SHA256,
                   "cpu_model": "test cpu", "platform": "linux-x86_64", "logical_cpus": 1,
                   "memory_limit_bytes": 10**9, "disk_limit_bytes": 10**11, "research_wall_seconds": 3600,
                   "command_profile": "cmix-enwik9-v1"}
            (root / "env").write_bytes(canonical(env))
            args = SimpleNamespace(corpus=root / "enwik9", scratch=root, out=root / "smoke",
                                   environment=root / "env", cpu=0, codec=codec, codec_sha256=hutter_run.file_hash(codec))

            def measure(worker, env, recipe, *, wall_seconds):
                self.assertEqual(wall_seconds, 3600)
                self.assertEqual(worker.decompressor, worker.compressor)
                worker.out.mkdir()
                return {"input_bytes": 10**9, "output_bytes": 10**9, "archive_bytes": 10**9, "compressor_bytes": 4,
                        "decompressor_bytes": 4, "input_sha1": hutter.CORPUS_SHA1, "input_sha256": env["dataset_sha256"],
                        "output_sha256": env["dataset_sha256"], "byte_identical": True, "compress_seconds": 4,
                        "decompress_seconds": 5, "compression_log_sha256": "1"*64, "decompression_log_sha256": "2"*64,
                        **{k: recipe[k] for k in ("archive_sha256", "compressor_sha256", "decompressor_sha256")}}

            with patch.object(hutter_run, "measure_files", side_effect=measure) as runner:
                receipt = smoke.run(args)
                self.assertEqual(smoke.run(args), receipt)
                runner.assert_called_once()
                result = strict_load(receipt)
                self.assertEqual(result["totalBytes"], 1000000008)
                self.assertFalse(result["eligibleForPrize"])
                self.assertNotIn("submissionId", result)
                self.assertNotIn("githubId", result)
                args.codec_sha256 = "3"*64
                with self.assertRaisesRegex(ValueError, "codec digest"):
                    smoke.run(args)
