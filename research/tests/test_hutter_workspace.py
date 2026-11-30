import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research.hutter_run import run_logged, run_phase


class PhaseWorkspace(unittest.TestCase):
    def test_tmp_is_writable_private_to_each_phase_and_on_the_metered_disk(self):
        env = {"geekbench5_single_core": 1200, "memory_limit_bytes": 10_000_000_000,
               "image_sha256": "a" * 64}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def docker(args, log, timeout):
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
                return 0

            with patch("research.hutter_run.run_logged", side_effect=docker), patch("research.hutter_run.subprocess.run"):
                for phase in ("encode", "decode"):
                    work = root / phase
                    work.mkdir()
                    run_phase(env, 0, work, [], "/work/program", [], root / (phase + ".log"))

    def test_stream_preserves_exact_small_logs_and_commits_the_whole_oversized_log(self):
        limit = 192 * 1024
        with tempfile.TemporaryDirectory() as tmp, patch("research.hutter_run.LOG_LIMIT", limit):
            root = Path(tmp)
            for size in (0, limit - 1, limit, limit + 1, 5 * limit + 71):
                with self.subTest(size=size):
                    payload = (bytes(range(251)) * (size // 251 + 1))[:size]
                    source, log = root / "input", root / str(size)
                    source.write_bytes(payload)
                    cmd = [sys.executable, "-c", "import sys; sys.stderr.buffer.write(open(sys.argv[1],'rb').read())", str(source)]
                    self.assertEqual(run_logged(cmd, log, 5), 0)
                    if size <= limit:
                        self.assertEqual(log.read_bytes(), payload)
                    else:
                        marker = f"\n[HUTTER_LOG_TRUNCATED total_bytes={size} sha256={hashlib.sha256(payload).hexdigest()}]\n".encode()
                        head = limit // 2
                        self.assertEqual(log.read_bytes(), payload[:head] + marker + payload[-(limit - head - len(marker)):])

    def test_deadline_applies_to_silent_noisy_and_closed_pipe_children(self):
        with tempfile.TemporaryDirectory() as tmp:
            for i, program in enumerate(("import time; time.sleep(30)",
                                         "import os; chunk=b'x'*65536\nwhile True: os.write(1,chunk)",
                                         "import os,time; os.close(1); os.close(2); time.sleep(30)")):
                with self.subTest(program=program), self.assertRaises(subprocess.TimeoutExpired):
                    run_logged([sys.executable, "-c", program], Path(tmp) / str(i), 0.2)
