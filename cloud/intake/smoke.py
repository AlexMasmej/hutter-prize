"""Exercise full-volume, offline candidate measurement with the internal uncompressed-copy fixture."""
import argparse
from pathlib import Path
import tempfile
from types import SimpleNamespace

from cloud.intake.research_trial import trial_total, validate_environment
from research import hutter, hutter_run
from research.protocol import canonical, digest, require, strict_load


def run(args):
    env = strict_load(args.environment)
    validate_environment(env)
    require(hutter_run.file_hash(args.codec) == args.codec_sha256, "Unexpected smoke codec digest")
    recipe = {"format": "split", "compressor_sha256": args.codec_sha256, "decompressor_sha256": args.codec_sha256,
              "archive_sha256": env["dataset_sha256"], "compress_options": [], "decompress_options": []}
    identity = {"type": "enwik9-infrastructure-smoke-v1", "eligibleForPrize": False, "codecSha256": args.codec_sha256,
                "environmentSha256": digest(env), "runnerSha256": hutter_run.runner_digest()}
    args.out.mkdir(parents=True, exist_ok=True)
    completed = args.out / digest(identity)
    receipt = completed / "smoke.json"
    if receipt.is_file():
        report = strict_load(receipt)
        require(all(report.get(k) == v for k, v in identity.items()) and report["status"] == "passed"
                and report["totalBytes"] == trial_total({"recipe": recipe}, env, report["measurement"]),
                "Existing smoke result differs")
        return receipt
    with tempfile.TemporaryDirectory(dir=args.out) as tmp:
        result = Path(tmp) / "result"
        worker = SimpleNamespace(scratch=args.scratch, cpu=args.cpu, corpus=args.corpus, compressor=args.codec,
                                 decompressor=args.codec, out=result)
        measurement = hutter_run.measure_files(worker, env, recipe, wall_seconds=env.get("research_wall_seconds"))
        total = trial_total({"recipe": recipe}, env, measurement)
        require(measurement["archive_bytes"] == hutter.CORPUS_SIZE
                and total == hutter.CORPUS_SIZE + 2 * args.codec.stat().st_size, "Incorrect copy-codec score")
        (result / "smoke.json").write_bytes(canonical({**identity, "status": "passed", "measurement": measurement,
                                                      "totalBytes": total}))
        result.rename(completed)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("codec", "environment", "corpus", "scratch", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--codec-sha256", required=True, help="Build digest delivered with the trusted smoke job")
    parser.add_argument("--cpu", type=int, default=0)
    print(run(parser.parse_args()))


if __name__ == "__main__":
    main()
