"""Exercise the golden input verifier against both recorded checksum-manifest layouts."""
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


class GoldenInputTest(unittest.TestCase):
    def test_runtime_pinned_even_when_zip_is_unlisted(self):
        script = Path(__file__).with_name("build-image.sh").read_text()
        check = re.search(r'''python3 - "\$gold_root" <<'PYCODE'\n(.*?)\nPYCODE''', script, re.S)[1]
        runtime = b"fixture: immutable root filesystem"
        corpus_zip = b"fixture: corpus ZIP"
        def sha(content):
            return hashlib.sha256(content).hexdigest()
        # Isolate production logic with an inexpensive, independently pinned runtime fixture.
        check = check.replace("4349940e3786da42a4a552fb385e29b303ae79eae55dc05addf87b5cba73b008", sha(runtime))
        check = check.replace("6268928", str(len(runtime)))
        def run():
            return subprocess.run([sys.executable, "-c", check, str(root)], capture_output=True).returncode
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "runtime.tar").write_bytes(runtime)
            (root / "enwik9.zip").write_bytes(corpus_zip)
            original = sha(b"cmix") + "  cmix\n" + sha(runtime) + "  runtime.tar\n"
            manifest = root / "inputs.sha256"
            manifest.write_text(original)
            self.assertEqual(run(), 0)
            manifest.write_text(original + sha(corpus_zip) + "  /opt/rsi/enwik9.zip\n")
            self.assertEqual(run(), 0)
            (root / "enwik9.zip").write_bytes(b"changed")
            self.assertNotEqual(run(), 0)
            tampered = b"x" * len(runtime)
            (root / "runtime.tar").write_bytes(tampered)
            manifest.write_text(sha(tampered) + "  runtime.tar\n")
            self.assertNotEqual(run(), 0)
