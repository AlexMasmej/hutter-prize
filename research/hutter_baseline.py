"""Prepare and replay the archived July 2026 Hutter reference. Produces unsigned evidence."""
import argparse
import json
import tempfile
import urllib.request
from pathlib import Path
from types import SimpleNamespace

from . import evidence, hutter_run
from .protocol import require, strict_load, validate_submission

COMMIT = "e5ff9403dbccbcb1ca7a8c99e12f49130301de90"
CORPUS_SHA256 = "159b85351e5f76e60cbe32e04c677847a9ecba3adc79addab6f4c6c7aa3744bc"
# Original files linked in the July entry of https://mattmahoney.net/dc/text.html
FILES = {
    "source.tar.gz": ("11Vljjo9pAY7nPgSDa-apjnltRO2bWh-4", 70097602,
                      "dde722b1e48710ffea4074f823e4101a1da637585f140a9ddc165b8be3fa15b3"),
    "cmix": ("1bZ957n049YTJgzD3LQUvooEZn9_ISLDo", 3428474,
             "f8ddc2dfa3188398c4c60932abc5c5f2e1339c9be3769fad7943005ab6d40d30"),
    "archive9": ("1JsmbKfdxmq0bv7YE7ZKtzpHPVbottFly", 96996198,
                 "2d368eb6df0da26432e7c19718df96caabcd597afb52d9065d351054305e5c6e"),
}


def check_file(path, size, digest):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size == size
            and hutter_run.file_hash(path, size) == digest, f"Incorrect July artifact: {path.name}")


def reference():
    return {"name": "fx2-cmix-T (2026-07-24)", "url": "https://prize.hutter1.net/",
            "value": FILES["cmix"][1] + FILES["archive9"][1], "source_commit": COMMIT,
            "source_sha256": FILES["source.tar.gz"][2], "compressor_sha256": FILES["cmix"][2],
            "artifact_sha256": FILES["archive9"][2]}


def prepare(directory):
    directory.mkdir(parents=True, exist_ok=True)
    for name, (file_id, size, digest) in FILES.items():
        dest = directory / name
        if not dest.exists():
            url = "https://drive.usercontent.google.com/download?export=download&confirm=t&id=" + file_id
            with tempfile.TemporaryDirectory(dir=directory) as tmp:
                staged = Path(tmp) / name
                with urllib.request.urlopen(url, timeout=90) as src, staged.open("xb") as out:
                    count = 0
                    for chunk in iter(lambda: src.read(1 << 20), b""):
                        count += len(chunk)
                        require(count <= size, f"Download exceeds expected size: {name}")
                        out.write(chunk)
                check_file(staged, size, digest)
                staged.replace(dest)
        check_file(dest, size, digest)
    return {"status": "reference_artifacts_checked", "reference": reference()}


def replay(args):
    # The published archive is used only for identity checking. The encoder must regenerate it.
    for name, (_, size, sha) in FILES.items():
        check_file(args.inputs / name, size, sha)
    policy = strict_load(args.policy)
    sub = validate_submission(strict_load(args.submission))
    require(policy["mission_id"] == sub["mission_id"] == "hutter-prize"
            and args.reviewer in policy["reviewers"] and policy["reference"] == reference(),
            "Approved policy must match the July reference and assigned reviewer")
    if "machine_attestation" in policy:
        from .machine_attestation import validate_trust
        require(hutter_run.runner_digest() == validate_trust(policy, sub)["runner_sha256"],
                "Installed replay worker differs from the approved build")
    expected = {"format": "self-extracting", "decompressor_sha256": None,
                "compress_options": [], "decompress_options": [], "archive_sha256": FILES["archive9"][2],
                "compressor_sha256": FILES["cmix"][2]}
    require(sub["kind"] == "baseline" and sub["benchmark_version"] == "hutter-enwik9-v1"
            and sub["commit"] == COMMIT and sub["recipe"] == expected, "Wrong baseline submission")
    env = policy["environment"]
    require(env.get("command_profile") == "cmix-enwik9-v1" and env["dataset_sha256"] == CORPUS_SHA256,
            "Wrong scoring environment or corpus")
    with tempfile.TemporaryDirectory() as tmp:
        env_path = Path(tmp) / "environment.json"
        env_path.write_text(json.dumps(env))
        score = hutter_run.signed_candidate(SimpleNamespace(submission=args.submission, environment=env_path,
            scratch=args.scratch, corpus=args.corpus, compressor=args.inputs / "cmix", decompressor=None,
            parent=None, out=args.out, cpu=args.cpu))
    require(score == reference()["value"], "Reproduced score differs from published reference")
    report = evidence.run_record(SimpleNamespace(submission=args.submission, policy=args.policy,
        reviewer=args.reviewer, source=args.inputs / "source.tar.gz", result=args.out / "observation.json"))
    with (args.out / "reviewer-run.json").open("x") as fp:
        json.dump(report, fp, indent=2)
    return {"status": "unsigned_reproduction", "run_id": report["run_id"], "total_bytes": score}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("inputs", type=Path)
    r = sub.add_parser("replay", help="Run offline on one independently operated approved verifier")
    for flag in ("inputs", "policy", "submission", "corpus", "scratch", "out"):
        r.add_argument("--" + flag, type=Path, required=True)
    r.add_argument("--reviewer", required=True)
    r.add_argument("--cpu", type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.inputs) if args.command == "prepare" else replay(args), indent=2))


if __name__ == "__main__":
    main()
