"""Score pre-reviewed Linux compressors on an isolated verifier with an enforced disk budget."""
import argparse
import datetime
import hashlib
import json
import math
import os
import platform
import selectors
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from .hutter import CHECKS, CORPUS_SHA1, CORPUS_SIZE, score, validate_environment
from .protocol import HUTTER_VERSION, canonical, digest, require, strict_load, validate_submission


LOG_LIMIT = 16 * 1024 * 1024


def runner_digest():
    root = Path(__file__).resolve().parent
    modules = ("hutter_run.py", "hutter.py", "protocol.py")
    return digest({name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in modules})


def regular(path):
    require(stat.S_ISREG(path.lstat().st_mode) and path.stat().st_nlink == 1, "Expected a regular, nonlinked artifact")
    return path


def file_hash(path, max_bytes=CORPUS_SIZE):
    require(regular(path).stat().st_size <= max_bytes, "Artifact exceeds size limit")
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def compare_reconstruction(corpus, output, expected_size=CORPUS_SIZE, expected_sha1=CORPUS_SHA1):
    regular(corpus)
    regular(output)
    require(corpus.stat().st_size == output.stat().st_size == expected_size, "Unexpected corpus or reconstruction length")
    h1, h256 = hashlib.sha1(), hashlib.sha256()
    with corpus.open("rb") as source, output.open("rb") as restored:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            require(block == restored.read(len(block)), "Reconstruction differs from original bytes")
            h1.update(block)
            h256.update(block)
    require(h1.hexdigest() == expected_sha1, "Incorrect reference corpus")
    return h256.hexdigest()


def bind(path, dest, readonly=True):
    require("," not in str(path), "Unsupported mount path")
    return ["--mount", f"type=bind,src={path.absolute()},dst={dest}" + (",readonly" if readonly else "")]


def run_logged(args, log, timeout):
    """Drain the child through its deadline, retaining exact small logs or a committed prefix and tail."""
    deadline = time.monotonic() + timeout
    first_bytes = LOG_LIMIT // 2
    tail = bytearray(LOG_LIMIT - first_bytes)
    full_hash = hashlib.sha256()
    count = 0
    with log.open("xb") as stream, selectors.DefaultSelector() as poll:
        with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
            try:
                poll.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not poll.select(remaining):
                        raise subprocess.TimeoutExpired(args, timeout)
                    block = os.read(proc.stdout.fileno(), min(64 * 1024, len(tail)))
                    if not block:
                        break
                    full_hash.update(block)
                    prefix = min(len(block), max(0, first_bytes - count))
                    stream.write(block[:prefix])
                    count += prefix
                    rest = memoryview(block)[prefix:]
                    if rest:
                        pos = (count - first_bytes) % len(tail)
                        end = min(len(rest), len(tail) - pos)
                        tail[pos:pos + end] = rest[:end]
                        tail[:len(rest) - end] = rest[end:]
                        count += len(rest)
                code = proc.wait(timeout=max(0, deadline - time.monotonic()))
            finally:
                if proc.poll() is None:
                    proc.kill()
        if count <= LOG_LIMIT:
            stream.write(memoryview(tail)[:max(0, count - first_bytes)])
        else:
            marker = f"\n[HUTTER_LOG_TRUNCATED total_bytes={count} sha256={full_hash.hexdigest()}]\n".encode("ascii")
            stream.write(marker)
            # The ring holds the most recent half. Leave room for the full-stream commitment.
            retained = len(tail) - len(marker)
            start = (count - first_bytes - retained) % len(tail)
            end = min(retained, len(tail) - start)
            stream.write(memoryview(tail)[start:start + end])
            stream.write(memoryview(tail)[:retained - end])
    return code


def run_phase(env, cpu, work, mounts, program, options, log, *, wall_seconds=None):
    name = "rsi-hutter-" + uuid.uuid4().hex
    # libc tmpfile() opens /tmp during July preprocessing. Keep temporary
    # bytes on the same metered disk and out of the other phase's namespace.
    phase_tmp = work.parent / (work.name + "-tmp")
    phase_tmp.mkdir(mode=0o700)
    args = ["docker", "run", "--rm", "--pull=never", "--log-driver=none", "--name", name,
            "--platform=linux/amd64", "--runtime=runc", "--network=none", "--read-only", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--pids-limit=64", "--cpuset-cpus", str(cpu), "--cpus=1",
            "--memory", str(env["memory_limit_bytes"]), "--memory-swap", str(env["memory_limit_bytes"]),
            "--ipc=none", "--env", "NVIDIA_VISIBLE_DEVICES=void", "--user", f"{os.getuid()}:{os.getgid()}",
            "--workdir", "/work", *bind(work, "/work", False), *bind(phase_tmp, "/tmp", False)]
    for path, dest in mounts:
        args += bind(path, dest)
    args += ["--entrypoint", program, "sha256:" + env["image_sha256"], *options]
    limit = wall_seconds if wall_seconds is not None else 70_000 * 3600 / env["geekbench5_single_core"]
    start = time.monotonic()
    try:
        code = run_logged(args, log, math.ceil(limit))
        elapsed = time.monotonic() - start
        require(code == 0 and elapsed < limit, "Isolated phase failed or exceeded its time allowance")
        return elapsed
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=45)


def command_profile(env, recipe):
    if env.get("command_profile") == "cmix-enwik9-v1":
        return ("cmix", ["-e","enwik9","enwik9.comp",*recipe["compress_options"]],
                "archive9" if recipe["format"]=="self-extracting" else "archive9.bhm", "enwik9_uncompressed")
    return ("comp9.exe", recipe["compress_options"], "archive9.exe" if recipe["format"]=="self-extracting" else "archive9.bhm", "data9")


def measure_files(args, env, recipe, *, wall_seconds=None):
    """Measure one pair of isolated executions without adjudicating its parent or eligibility."""
    require(platform.system() == "Linux" and platform.machine() == "x86_64" and os.getuid() != 0,
            "Run with a nonroot account on a dedicated native Linux x86-64 verifier")
    scratch = args.scratch.resolve(strict=True)
    fs = os.statvfs(scratch)
    require(fs.f_frsize * fs.f_blocks <= env["disk_limit_bytes"], "Use a dedicated filesystem no larger than the attested disk limit")
    require(args.cpu >= 0, "Invalid CPU number")
    corpus, comp, dec = args.corpus, args.compressor, args.decompressor
    require(regular(corpus).stat().st_size == CORPUS_SIZE and file_hash(corpus) == env["dataset_sha256"],
            "Input must match the operator-pinned enwik9 dataset before mounting")
    require(file_hash(comp) == recipe["compressor_sha256"], "Compressor hash mismatch")
    if recipe["format"] == "split" and recipe["compressor_sha256"] == recipe["decompressor_sha256"] and dec is None:
        dec = comp
    require((dec is not None) == (recipe["format"] == "split"), "Supply a separate decoder only for split archives")
    if dec:
        require(file_hash(dec) == recipe["decompressor_sha256"], "Decoder hash mismatch")
    # The only persistent writable files visible to programs live on the size-bounded disk.
    dest = args.out
    dest.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="hutter-", dir=scratch) as tmp:
        root = Path(tmp)
        enc, restore = root / "encode", root / "decode"
        enc.mkdir()
        restore.mkdir()
        read_comp, read_dec = root / "comp9.exe", root / "decomp9.exe"
        shutil.copyfile(comp, read_comp)
        read_comp.chmod(0o555)
        if dec:
            shutil.copyfile(dec, read_dec)
            read_dec.chmod(0o555)
        cl, dl = root / "compression.log", root / "decompression.log"
        exe, options, name, restored_name = command_profile(env, recipe)
        comp_time = run_phase(env, args.cpu, enc, [(corpus, "/work/enwik9"), (read_comp, "/work/"+exe)],
                              "/work/"+exe, options, cl, wall_seconds=wall_seconds)
        archive = regular(enc / name)
        require(file_hash(archive) == recipe["archive_sha256"], "Produced archive differs from submission")
        archive.chmod(0o555)
        mounts = [(archive, "/work/" + name)]
        program = "/work/" + name
        if dec:
            program = "/work/decomp9.exe"
            mounts.append((read_dec, program))
        decomp_time = run_phase(env, args.cpu, restore, mounts, program, recipe["decompress_options"], dl, wall_seconds=wall_seconds)
        recovered_digest = compare_reconstruction(corpus, restore / restored_name)
        require(recovered_digest == env["dataset_sha256"], "Dataset differs from trusted policy")
        measurement = {"input_bytes": CORPUS_SIZE, "input_sha1": CORPUS_SHA1, "input_sha256": recovered_digest,
                       "output_bytes": CORPUS_SIZE, "output_sha256": recovered_digest, "byte_identical": True,
                       "compressor_bytes": read_comp.stat().st_size, "decompressor_bytes": read_dec.stat().st_size if dec else 0,
                       "archive_bytes": archive.stat().st_size, "archive_sha256": file_hash(archive), "compressor_sha256": file_hash(read_comp),
                       "decompressor_sha256": file_hash(read_dec) if dec else None, "compress_seconds": comp_time, "decompress_seconds": decomp_time,
                       "compression_log_sha256": file_hash(cl, LOG_LIMIT), "decompression_log_sha256": file_hash(dl, LOG_LIMIT)}
        for path in (cl, dl):
            shutil.copyfile(path, dest / path.name)
    return measurement


def signed_candidate(args):
    sub = validate_submission(strict_load(args.submission))
    require(sub["benchmark_version"] == HUTTER_VERSION, "Expected Hutter submission")
    recipe = sub["recipe"]
    env = validate_environment(strict_load(args.environment))
    parent = strict_load(args.parent) if args.parent else None
    if sub["kind"] == "baseline":
        require(parent is None, "Baseline does not take a parent")
    else:
        require(parent and parent["id"] == sub["parent_id"] and parent["mission_id"] == sub["mission_id"]
                and parent["benchmark_version"] == HUTTER_VERSION and parent["verification"]["environment_sha256"] == digest(env),
                "Parent must be an accepted Hutter record in the same environment")
        if sub["kind"] == "replication":
            require(parent["verification"]["recipe_sha256"] == digest(recipe), "Must reproduce the exact parent recipe")
    measurement = measure_files(args, env, recipe)
    dest = args.out
    observation = {"submission": sub, "environment": env, "measurement": measurement, "parent_total_bytes": parent["total_bytes"] if parent else None,
                   "verified_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "review_checks": dict.fromkeys(sorted(CHECKS), False)}
    (dest / "observation.json").write_bytes(canonical(observation))
    (dest / "run.json").write_bytes(canonical({"submission_id":digest(sub),"run_id":uuid.uuid4().hex,"runner_sha256":runner_digest(),
                                              "measurement_sha256":digest(measurement)}))
    return score(recipe, measurement["compressor_bytes"], measurement["decompressor_bytes"], measurement["archive_bytes"])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("submission")
    for key in ("environment", "scratch", "corpus", "compressor", "out"):
        p.add_argument("--" + key, required=True, type=Path)
    p.add_argument("--cpu", type=int, default=0)
    p.add_argument("--decompressor", type=Path)
    p.add_argument("--parent", type=Path)
    try:
        print(json.dumps({"total_bytes": signed_candidate(p.parse_args()), "status": "awaiting_independent_review"}))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
