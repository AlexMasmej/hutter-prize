import io
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research import hutter_baseline as baseline


class BaselinePreparation(unittest.TestCase):
    def test_reuse_only_exact_inputs(self):
        data = b"reference"
        files = {"example": ("unused", len(data), hashlib.sha256(data).hexdigest())}
        with tempfile.TemporaryDirectory() as tmp, patch.object(baseline, "FILES", files), \
                patch.object(baseline, "reference", return_value={}), \
                patch.object(baseline.urllib.request, "urlopen", return_value=io.BytesIO(data)) as fetch:
            dest = Path(tmp)
            self.assertEqual(baseline.prepare(dest)["status"], "reference_artifacts_checked")
            baseline.prepare(dest)
            fetch.assert_called_once()
            (dest / "example").write_bytes(b"substitut")
            with self.assertRaisesRegex(ValueError, "Incorrect July artifact"):
                baseline.prepare(dest)

    def test_failed_download_cannot_install_partial_artifact(self):
        files = {"example": ("unused", 3, hashlib.sha256(b"abc").hexdigest())}
        with tempfile.TemporaryDirectory() as tmp, patch.object(baseline, "FILES", files):
            for data in (b"", b"abd", b"abcd"):
                with self.subTest(data=data), patch.object(baseline.urllib.request, "urlopen", return_value=io.BytesIO(data)):
                    with self.assertRaises(ValueError):
                        baseline.prepare(Path(tmp))
                    self.assertEqual(list(Path(tmp).iterdir()), [])
