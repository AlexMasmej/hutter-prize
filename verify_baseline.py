"""Audit recovered July fx2-cmix-T artifacts without executing submitted code."""
import argparse
import hashlib
import json
from pathlib import Path

ARCHIVE_SHA256 = "2d368eb6df0da26432e7c19718df96caabcd597afb52d9065d351054305e5c6e"
CORPUS_SHA256 = "159b85351e5f76e60cbe32e04c677847a9ecba3adc79addab6f4c6c7aa3744bc"


def inspect(path):
    digest = hashlib.sha256()
    count = 0
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            count += len(block)
            digest.update(block)
    return count, digest.hexdigest()


def verify(compressor, archive, restored, corpus):
    size, compressor_hash = inspect(compressor)
    if (size, compressor_hash) != (3_428_474, "f8ddc2dfa3188398c4c60932abc5c5f2e1339c9be3769fad7943005ab6d40d30"):
        raise ValueError("Compressor differs from the July reference")
    if inspect(archive) != (96_996_198, ARCHIVE_SHA256):
        raise ValueError("Archive differs from the July reference")
    if inspect(corpus) != (1_000_000_000, CORPUS_SHA256):
        raise ValueError("Invalid original enwik9 corpus")
    with corpus.open("rb") as original, restored.open("rb") as output:
        while True:
            block = original.read(1024 * 1024)
            if block != output.read(1024 * 1024):
                raise ValueError("Restoration differs from the original")
            if not block:
                break
    return {"reference_scored_bytes": size + 96_996_198, "byte_exact": True,
            "compressor_sha256_observed": compressor_hash, "archive_sha256": ARCHIVE_SHA256}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("compressor", "archive", "restored", "corpus"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(**vars(args)), indent=2))
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
