"""Stage and measure an unsigned enwik9 experiment against the published July descriptor."""
import argparse
import fcntl
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace

from cloud.intake import candidate
from research import hutter, hutter_baseline, hutter_run
from research.protocol import canonical, digest, exact_keys, number, require, strict_load

DOMAIN = "hutter-research-trial-v1"


def validate_environment(env):
    if isinstance(env, dict) and "research_wall_seconds" in env:
        exact_keys(env, {"research_wall_seconds", "image_sha256", "dataset_sha256", "cpu_model", "platform",
                         "logical_cpus", "memory_limit_bytes", "disk_limit_bytes", "command_profile"}, "research runtime")
        hutter.integer(env["research_wall_seconds"], 1, 6 * 86400, "research wall-clock limit")
        hutter.validate_runtime_limits(env)
    else:
        hutter.validate_environment(env)
    require(env["dataset_sha256"] == hutter_baseline.CORPUS_SHA256 and env.get("command_profile") == "cmix-enwik9-v1",
            "Research environment must pin enwik9 and its published command profile")


def inputs(row, descriptor, env):
    sub = candidate.received_submission(row)
    require(canonical(descriptor) == canonical(hutter_baseline.reference()), "Incorrect July reference descriptor")
    require(sub["parent_id"] == digest(descriptor), "Expected the published research reference as parent")
    validate_environment(env)
    stamp = {"domain": DOMAIN, "receipt": digest(row), "reference": digest(descriptor), "environment": digest(env),
             "runner": hutter_run.runner_digest()}
    return sub, stamp


def trial_total(sub, env, measurement):
    if "research_wall_seconds" not in env:
        return hutter.measure(sub, env, measurement)
    total = hutter.measure_artifacts(sub, env, measurement)
    for phase in ("compress_seconds", "decompress_seconds"):
        number(measurement[phase], 0.000001, env["research_wall_seconds"], phase)
        require(measurement[phase] < env["research_wall_seconds"], "Research phase reached its time limit")
    return total


def stage(args):
    row = strict_load(args.receipt)
    env = strict_load(args.environment)
    descriptor = strict_load(args.reference) if args.reference else hutter_baseline.reference()
    sub, stamp = inputs(row, descriptor, env)
    return candidate.stage_files(args.out / DOMAIN, row, sub, stamp, {"reference": descriptor, "environment": env},
                                 hutter.CORPUS_SIZE)


def measure(args):
    directory = args.stage
    manifest = strict_load(directory / "stage.json")
    require(digest(manifest) == args.stage_sha256, "Stage differs from the trusted dispatch request")
    row, descriptor, env = [strict_load(directory / (name + ".json")) for name in ("receipt", "reference", "environment")]
    sub, stamp = inputs(row, descriptor, env)
    require(manifest["inputs"] == stamp and manifest["sourceSha256"] == hutter_run.file_hash(directory / "source.tar.gz"),
            "Invalid staged research inputs")
    ident = {"protocol": DOMAIN, "submissionId": digest(sub), "referenceId": digest(descriptor),
             "stageSha256": args.stage_sha256, "runnerSha256": stamp["runner"], "environmentSha256": digest(env),
             "sourceSha256": manifest["sourceSha256"], "eligibleForPrize": False,
             "geekbench5SingleCore": env.get("geekbench5_single_core"), "researchWallSeconds": env.get("research_wall_seconds")}
    out = args.out / DOMAIN / digest(sub) / args.stage_sha256
    out.parent.mkdir(parents=True, exist_ok=True)
    with (out.parent / (out.name + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if out.exists():
            result = strict_load(out / "research-score.json")
            require(all(result[k] == v for k, v in ident.items()), "Published trial differs from request")
            require(trial_total(sub, env, result["measurement"]) == result["totalBytes"]
                    and descriptor["value"] - result["totalBytes"] == result["bytesBelowReference"],
                    "Published result differs from measurement")
            return out
        with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
            result_dir = Path(tmp) / "result"
            recipe = sub["recipe"]
            decoder = recipe["decompressor_sha256"]
            worker = SimpleNamespace(corpus=args.corpus, scratch=args.scratch, cpu=args.cpu, out=result_dir,
                                     compressor=directory / recipe["compressor_sha256"],
                                     decompressor=directory / decoder if decoder else None)
            measurement = hutter_run.measure_files(worker, env, recipe, wall_seconds=env.get("research_wall_seconds"))
            total = trial_total(sub, env, measurement)
            result = {**ident, "measurement": measurement, "totalBytes": total,
                      "bytesBelowReference": descriptor["value"] - total}
            (result_dir / "research-score.json").write_bytes(canonical(result))
            result_dir.rename(out)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    online = modes.add_parser("stage", help="Stage a current GitHub PR as opaque data on a trusted host")
    offline = modes.add_parser("measure", help="Run only on a disposable credential-free verifier")
    for mode in (online, offline):
        mode.add_argument("--out", type=Path, required=True)
    online.add_argument("--receipt", type=Path, required=True)
    online.add_argument("--environment", type=Path, required=True, help="Operator-selected, calibrated runtime")
    online.add_argument("--reference", type=Path, help="Defaults to the original published July descriptor")
    for key in ("stage", "scratch", "corpus"):
        offline.add_argument("--" + key, type=Path, required=True)
    offline.add_argument("--stage-sha256", required=True, help="Digest delivered by the trusted dispatcher")
    offline.add_argument("--cpu", type=int, default=0)
    args = parser.parse_args()
    if args.mode == "stage":
        directory = stage(args)
        print(json.dumps({"stageDirectory": str(directory), "stageSha256": digest(strict_load(directory / "stage.json"))}))
    else:
        print(measure(args) / "research-score.json")


if __name__ == "__main__":
    main()
