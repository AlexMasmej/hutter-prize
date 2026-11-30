"""Portable checks for the GCE bootstrap files; remote smoke validates provisioned hardware."""
import ast
from pathlib import Path
import re
import subprocess
import tempfile
import unittest


DIR = Path(__file__).parent


class WorkerBootstrapTest(unittest.TestCase):
    def test_failure_diagnostics_emit_only_trusted_step_line_and_validated_identity(self):
        script = (DIR / "guest.sh").read_text()
        handler = script[script.index("role=unknown"):script.index("meta=http")]
        with tempfile.TemporaryDirectory() as tmp:
            serial = Path(tmp) / "serial"
            # Simulate the tty stream and shutdown in an ordinary local shell.
            handler = handler.replace(">/dev/ttyS0", '>>"$SERIAL"')
            code = ("set -Eeuo pipefail\nsync() { :; }\nsystemctl() { :; }\nSERIAL=$1\n" +
                    handler + "role=$'wrong\\nPAYLOAD'\nticket=$'bad\\nPAYLOAD'\nstep=run-smoke\nfalse\n")
            guest = Path(tmp) / "guest.sh"
            guest.write_text(code)
            proc = subprocess.run(["bash", str(guest), str(serial)])
            self.assertEqual(proc.returncode, 1)
            lines = serial.read_text().splitlines()
            self.assertEqual(lines, [f"HUTTER_WORKER_ERROR step=run-smoke line={len(code.splitlines())} rc=1",
                                     "HUTTER_TRIAL_FAILED invalid invalid 1"])

    def test_all_shell_and_embedded_python_parses(self):
        for file in ("guest.sh", "build-image.sh"):
            script = (DIR / file).read_text()
            subprocess.run(["bash", "-n", str(DIR / file)], check=True)
            for _, program in re.findall(r"<<'([A-Z]+)'\n(.*?)\n\1(?:\n|$)", script, re.S):
                ast.parse(program)

    def test_worker_isolation_precedes_execution(self):
        script = (DIR / "guest.sh").read_text()
        markers = [
            'if [[ $role == prepare ]]',
            "cloud.intake.prestage restore",
            "HUTTER_STAGE_READY",
            "exit 0",
            '[[ $status == 404 ]]',
            'blockdev --setro "$disk"',
            'ro,noload,nodev,nosuid,noexec',
            'docker image inspect',
            'iptables -I OUTPUT',
            'iptables -I FORWARD',
            'runuser -u hutter-run -- python3 -m cloud.intake.smoke',
            'runuser -u hutter-run -- python3 -m cloud.intake.research_trial',
            'HUTTER_TRIAL_RESULT',
        ]
        pos = 0
        for marker in markers:
            pos = script.index(marker, pos) + len(marker)

    def test_builder_pins_inputs_and_confirms_disposable_gold_is_read_only(self):
        script = (DIR / "build-image.sh").read_text()
        markers = ['[[ $accounts == 404 ]]', 'blockdev --setro "$gold"', 'mount -t ext4 -o ro,noload',
                   'Golden input digest mismatch', 'rev-parse HEAD', 'CORPUS_SHA256',
                   'docker import', 'docker run --rm --pull=never --network=none', 'HUTTER_IMAGE_PREPARED']
        pos = 0
        for marker in markers:
            pos = script.index(marker, pos) + len(marker)


if __name__ == "__main__":
    unittest.main()
