import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research.hutter_run import run_phase


class PhaseWorkspace(unittest.TestCase):
    def test_tmp_is_writable_private_to_each_phase_and_on_the_metered_disk(self):
        env = {"geekbench5_single_core": 1200, "memory_limit_bytes": 10_000_000_000,
               "image_sha256": "a" * 64}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def docker(args, **kwargs):
                if args[:2] == ["docker", "run"]:
                    self.assertIn("--read-only", args)
                    self.assertIn("--network=none", args)
                    mounts = [dict(field.split("=", 1) for field in args[i + 1].split(","))
                              for i, flag in enumerate(args) if flag == "--mount"]
                    scratch, = [m for m in mounts if m["dst"] == "/tmp"]
                    self.assertEqual(scratch["type"], "bind")
                    directory = Path(scratch["src"])
                    self.assertEqual(directory.parent, root)
                    # Creating the same temporary filename twice catches phase reuse.
                    (directory / "only-this-phase").touch(exist_ok=False)
                return subprocess.CompletedProcess(args, 0)

            with patch("research.hutter_run.subprocess.run", side_effect=docker):
                for phase in ("encode", "decode"):
                    work = root / phase
                    work.mkdir()
                    run_phase(env, 0, work, [], "/work/program", [], root / (phase + ".log"))
