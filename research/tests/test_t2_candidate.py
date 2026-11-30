import hashlib
import unittest
from pathlib import Path

from research import hutter, hutter_baseline, protocol

ROOT = Path(__file__).resolve().parents[2]
COMPRESSOR_SHA256 = "a7846ecc41e6a09b865eb3b741de39b8911a90c111c32699cb785cf2cda7e7cd"
ARCHIVE_SHA256 = "8073256d6098491af886961a1d0d0885e73f6690a326910227154728234c427a"
PARENT_ID = "465a770b7f7fddf09ac4fe9f5d2de2dd9762ff1e8e6355f4b61ee392616fcab9"
COMPRESSOR_BYTES = 3090411
ARCHIVE_BYTES = 96174571
JULY_BYTES = 100424672
TOTAL_BYTES = 99264982
DELTA_BYTES = 1159690


def recipe():
    return {"format": "self-extracting", "compressor_sha256": COMPRESSOR_SHA256,
            "archive_sha256": ARCHIVE_SHA256, "decompressor_sha256": None,
            "compress_options": [], "decompress_options": []}


def stream_sha256(path):
    hashed = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            hashed.update(chunk)
    return hashed.hexdigest()


class T2CandidateTests(unittest.TestCase):
    def test_t2_score_beats_july_reference(self):
        total = hutter.score(recipe(), COMPRESSOR_BYTES, 0, ARCHIVE_BYTES)
        self.assertEqual(COMPRESSOR_BYTES + ARCHIVE_BYTES, TOTAL_BYTES)
        self.assertEqual(total, TOTAL_BYTES)
        self.assertEqual(hutter_baseline.reference()["value"], JULY_BYTES)
        self.assertEqual(JULY_BYTES - total, DELTA_BYTES)

    def test_release_compressor_matches_recipe(self):
        path = ROOT / "artifacts" / COMPRESSOR_SHA256
        if not path.is_file():
            self.skipTest(f"compressor artifact is absent: {path}")
        self.assertEqual(path.stat().st_size, COMPRESSOR_BYTES)
        self.assertEqual(stream_sha256(path), COMPRESSOR_SHA256)

    def test_manifest_is_a_valid_improvement(self):
        path = ROOT / "submissions" / "artsabintsev.json"
        if not path.is_file():
            self.skipTest(f"submission manifest is absent: {path}")
        sub = protocol.validate_submission(protocol.strict_load(path))
        self.assertEqual(sub["mission_id"], "hutter-prize")
        self.assertEqual(sub["benchmark_version"], "hutter-enwik9-v1")
        self.assertEqual(sub["kind"], "improvement")
        self.assertEqual(sub["github_id"], "854860")
        self.assertEqual(sub["login"], "artsabintsev")
        parent = protocol.digest(hutter_baseline.reference())
        self.assertEqual(parent, PARENT_ID)
        self.assertEqual(sub["parent_id"], parent)
        self.assertEqual(sub["recipe"], recipe())
        self.assertEqual(hutter.score(sub["recipe"], COMPRESSOR_BYTES, 0, ARCHIVE_BYTES), TOTAL_BYTES)
        self.assertEqual(len(sub["commit"]), 40)


if __name__ == "__main__":
    unittest.main()
