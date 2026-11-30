"""Stage receipt-backed candidates online; measure a staged candidate on a dedicated offline verifier."""
import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
from urllib.request import Request, build_opener

from cloud.intake.collector import NoRedirect, REPO, github, receipt
from research import hutter_run
from research.hutter import CORPUS_SIZE
from research.machine_attestation import validate_trust
from research.protocol import HUTTER_MISSION, HUTTER_VERSION, canonical, digest, require, strict_load, validate_submission
from research.verify import verify_bundle


def received_submission(row):
    require(row["repository"] == REPO and row["version"] == 1 and row["status"] == "received",
            "Expected a successful project intake receipt")
    sub = validate_submission(row["submission"])
    require(sub["mission_id"] == HUTTER_MISSION and sub["benchmark_version"] == HUTTER_VERSION
            and sub["kind"] in ("improvement", "replication") and digest(sub) == row["submissionId"]
            and sub["github_id"] == row["githubId"], "Candidate identity mismatch")
    return sub


def verified_inputs(row, policy, parent_bundle, trusted_policy):
    require(digest(policy) == trusted_policy and "machine_attestation" in policy, "Unapproved machine policy")
    sub = received_submission(row)
    validate_trust(policy, sub)
    parent = verify_bundle(parent_bundle, policy)
    require(parent["mission_id"] == HUTTER_MISSION and parent["benchmark_version"] == HUTTER_VERSION
            and parent["id"] == sub["parent_id"] and parent["verification"]["policy_sha256"] == trusted_policy,
            "Candidate must name the verified parent under this policy")
    require(parent["verification"]["environment_sha256"] == digest(policy["environment"]),
            "Verified parent belongs to a different environment")
    return sub, parent


def current_revision(row, api):
    n = row["number"]
    require(type(n) is int and n > 0, "Invalid PR number")
    pr = api(f"pulls/{n}")
    require(pr["state"] == "open" and not pr.get("draft") and pr["base"]["ref"] == "main"
            and pr["head"].get("repo") and pr["head"]["sha"] == row["head"]
            and pr["base"]["sha"] == row["base"], "PR closed, draft, superseded, or targeting a different base")
    require(canonical(receipt(pr, api)) == canonical(row), "Receipt differs from GitHub's current revision")


def download(url, path, maximum, expected=None):
    sha = hashlib.sha256()
    count = 0
    request = Request(url, headers={"User-Agent": "hutter-candidate-staging/1"})
    with build_opener(NoRedirect()).open(request, timeout=45) as remote, path.open("xb") as out:
        for chunk in iter(lambda: remote.read(1024 * 1024), b""):
            count += len(chunk)
            require(count <= maximum, "Candidate artifact exceeds limit")
            sha.update(chunk)
            out.write(chunk)
    require(count > 0 and (expected is None or expected == sha.hexdigest()), "Candidate artifact digest mismatch")
    return sha.hexdigest()


def stage(args):
    row, policy, bundle = (strict_load(p) for p in (args.receipt, args.policy, args.parent_bundle))
    sub, parent = verified_inputs(row, policy, bundle, args.policy_sha256)
    stamp = {"receipt": digest(row), "policy": args.policy_sha256, "parent": parent["id"]}
    return stage_files(args.out, row, sub, stamp, {"policy": policy, "parent-bundle": bundle},
                       min(parent["total_bytes"], CORPUS_SIZE))


def stage_files(out, row, sub, stamp, metadata, max_artifact_bytes):
    current_revision(row, github)
    repo = row["sourceRepository"]
    require(re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9_.-]{1,100}", repo)
            and repo.split("/")[1] not in (".", ".."), "Invalid GitHub source repository")
    out.mkdir(parents=True, exist_ok=True)
    destination = out / row["submissionId"] / digest(stamp)
    destination.parent.mkdir(exist_ok=True)
    if destination.exists():
        require(strict_load(destination / "stage.json")["inputs"] == stamp, "Existing stage differs")
        return destination
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        directory = Path(tmp) / "stage"
        directory.mkdir(mode=0o700)
        for name, data in {"receipt": row, **metadata}.items():
            (directory / (name + ".json")).write_bytes(canonical(data))
        artifacts = sub["recipe"]
        hashes = {value for value in (artifacts["compressor_sha256"], artifacts["decompressor_sha256"]) if value}
        for artifact in hashes:
            url = f"https://raw.githubusercontent.com/{repo}/{sub['commit']}/artifacts/{artifact}"
            download(url, directory / artifact, max_artifact_bytes, artifact)
        source = download(f"https://codeload.github.com/{repo}/tar.gz/{sub['commit']}",
                          directory / "source.tar.gz", CORPUS_SIZE)
        (directory / "stage.json").write_bytes(canonical({"inputs": stamp, "sourceSha256": source}))
        # Recheck before handing the revision to any verifier after a slow download.
        current_revision(row, github)
        try:
            directory.rename(destination)
        except OSError:
            if not destination.is_dir() or strict_load(destination / "stage.json")["inputs"] != stamp:
                raise
    return destination


def measure(args):
    directory = args.stage
    row, policy, bundle = [strict_load(directory / name) for name in ("receipt.json", "policy.json", "parent-bundle.json")]
    sub, parent = verified_inputs(row, policy, bundle, args.policy_sha256)
    require(hutter_run.runner_digest() == policy["machine_attestation"]["runner_sha256"], "Unexpected verifier build")
    stamp = strict_load(directory / "stage.json")
    require(digest(stamp) == args.stage_sha256, "Stage digest differs from the trusted dispatch request")
    require(stamp["inputs"] == {"receipt": digest(row), "policy": args.policy_sha256, "parent": parent["id"]}
            and stamp["sourceSha256"] == hutter_run.file_hash(directory / "source.tar.gz"), "Invalid staged inputs")
    output = args.out / row["submissionId"] / digest(stamp)
    output.parent.mkdir(parents=True, exist_ok=True)
    with (output.parent / (output.name + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if output.exists():
            require(strict_load(output / "run.json")["submission_id"] == digest(sub), "Existing result differs")
            return output
        with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
            work = Path(tmp)
            for name, data in (("submission", sub), ("parent", parent), ("environment", policy["environment"])):
                (work / (name + ".json")).write_bytes(canonical(data))
            dec = sub["recipe"]["decompressor_sha256"]
            result = work / "result"
            total = hutter_run.signed_candidate(SimpleNamespace(submission=work / "submission.json",
                parent=work / "parent.json", environment=work / "environment.json", cpu=args.cpu,
                scratch=args.scratch, corpus=args.corpus, compressor=directory / sub["recipe"]["compressor_sha256"],
                decompressor=directory / dec if dec else None, out=result))
            (result / "preliminary-score.json").write_bytes(canonical({"status": "measured", "totalBytes": total,
                "submissionId": digest(sub), "parentId": parent["id"], "sourceSha256": stamp["sourceSha256"]}))
            result.rename(output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="command", required=True)
    first = cmds.add_parser("stage", help="Run on a staging host with read access to GitHub and the intake receipts")
    second = cmds.add_parser("measure", help="Run on an isolated, uncredentialed Linux Docker verifier")
    for p in (first, second):
        p.add_argument("--policy-sha256", required=True, help="Policy authorized by the operator independently of the PR")
        p.add_argument("--out", type=Path, required=True)
    for key in ("receipt", "policy", "parent-bundle"):
        first.add_argument("--" + key, type=Path, required=True)
    for key in ("stage", "corpus", "scratch"):
        second.add_argument("--" + key, type=Path, required=True)
    second.add_argument("--stage-sha256", required=True, help="Stage digest passed separately by the dispatcher")
    second.add_argument("--cpu", type=int, default=0)
    args = parser.parse_args()
    if args.command == "stage":
        directory = stage(args)
        print(json.dumps({"stageDirectory": str(directory), "stageSha256": digest(strict_load(directory / "stage.json"))}))
    else:
        print(measure(args))


if __name__ == "__main__":
    main()
