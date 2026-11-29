"""Private importer boundary. The trusted policy comes from the operator, never a submission."""
import base64
import datetime
import hashlib
from functools import lru_cache
import re
import shutil
import sys
import statistics
import subprocess
import tempfile
from pathlib import Path

from .protocol import (BUDGET_SECONDS, GPU, SEEDS, UPSTREAM, LEGACY_BPB_MISSION, HUTTER_VERSION, METRIC_VERSION, SUBMISSION_VERSION, SHA256, SLUG, canonical, digest,
                       exact_keys, matches, number, require, submission_mission, validate_mission, validate_submission)

DOMAIN = b"RSI scientific observation v1\n"
MISSION_DOMAIN = b"RSI scientific observation v2\n"


def observation_payload(obs):
    sub = validate_submission(obs["submission"], allow_legacy=True)
    prefix = MISSION_DOMAIN if sub.get("submission_version") == SUBMISSION_VERSION else DOMAIN
    return prefix + canonical(obs)


CHECKS = {"source_attribution", "independent_reproduction", "novelty_and_lineage",
          "holdout_separation", "hardware_and_budget", "artifact_retention"}
ENV_FIELDS = {"image_sha256", "dataset_manifest_sha256", "holdout_sha256", "evaluator_sha256",
              "upstream_commit", "driver", "gpu", "training_seconds", "seeds"}


def validate_environment(env):
    exact_keys(env, ENV_FIELDS, "environment")
    for field in ("image_sha256", "dataset_manifest_sha256", "holdout_sha256", "evaluator_sha256"):
        matches(env[field], SHA256, field)
    require(env["upstream_commit"] == UPSTREAM, "Unapproved upstream source")
    matches(env["driver"], r"[0-9]+(?:\.[0-9]+){1,3}", "driver")
    require(env["gpu"] == GPU and env["training_seconds"] == BUDGET_SECONDS and env["seeds"] == SEEDS, "Benchmark mismatch")
    return env


def timestamp(value):
    matches(value, r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", "UTC timestamp")
    time = datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    require(time <= datetime.datetime.now(datetime.timezone.utc), "Verification is in the future")


@lru_cache(maxsize=1)
def openssl_binary():
    candidates = [shutil.which("openssl")]
    if sys.platform == "darwin":
        # The OS binary is LibreSSL; Homebrew OpenSSL is commonly installed keg-only.
        candidates.append(shutil.which("openssl", path="/opt/homebrew/opt/openssl@3/bin:/usr/local/opt/openssl@3/bin"))
    for binary in dict.fromkeys(candidates):
        if binary:
            info = subprocess.run([binary, "version"], capture_output=True, text=True, timeout=5)
            major = re.match(r"OpenSSL (\d+)\.", info.stdout)
            if info.returncode == 0 and major and int(major.group(1)) >= 3:
                return binary
    raise ValueError("Ed25519 verification requires OpenSSL 3 or newer")


def verify_signature(raw_key, signature, message):
    matches(raw_key, SHA256, "Ed25519 public key")
    require(isinstance(signature, str) and len(signature) == 88, "Invalid signature length")
    try:
        sig = base64.b64decode(signature, validate=True)
    except ValueError as exc:
        raise ValueError("Invalid signature encoding") from exc
    require(len(sig) == 64, "Invalid Ed25519 signature")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        # DER-encoded Ed25519 SubjectPublicKeyInfo prefix, RFC 8410.
        (root / "key.der").write_bytes(bytes.fromhex("302a300506032b6570032100" + raw_key))
        (root / "input").write_bytes(message)
        (root / "sig").write_bytes(sig)
        result = subprocess.run([openssl_binary(), "pkeyutl", "-verify", "-rawin", "-pubin",
                                 "-keyform", "DER", "-inkey", str(root / "key.der"),
                                 "-in", str(root / "input"), "-sigfile", str(root / "sig")],
                                capture_output=True, timeout=10)
        require(result.returncode == 0, "Invalid reviewer signature")


def passes_improvement(old, new):
    """Two-sided data are paired by seed; require a one-sided gain on all five."""
    return (len(old) == len(new) == len(SEEDS)
            and all(b < a for a, b in zip(old, new))
            and statistics.median(old) - statistics.median(new) >= 0.0001)


def verified_reviewers(reviewers, sigs, sub, signed):
    require(isinstance(reviewers, dict) and isinstance(sigs, list) and len(sigs) == 2, "Two independent reviewers required")
    aliases, public_keys, accounts = set(), set(), set()
    for sig in sigs:
        exact_keys(sig, ("reviewer", "signature"), "signature")
        alias = matches(sig["reviewer"], SLUG, "reviewer")
        require(alias in reviewers and alias != sub["login"], "Unapproved reviewer or self-review")
        identity = reviewers[alias]
        exact_keys(identity, ("github_id", "ed25519_public_hex"), "reviewer identity")
        account = matches(identity["github_id"], r"[1-9][0-9]{0,18}", "reviewer account ID")
        key = identity["ed25519_public_hex"]
        require(account != sub["github_id"] and account not in accounts and key not in public_keys and alias not in aliases, "Reviewer independence failed")
        verify_signature(key, sig["signature"], signed)
        aliases.add(alias)
        public_keys.add(key)
        accounts.add(account)
    return aliases


def verify_bundle(bundle: dict, policy: dict) -> dict:
    exact_keys(bundle, ("observation", "signatures"), "bundle")
    require(isinstance(policy, dict), "Invalid verifier policy")
    obs = bundle["observation"]
    require(isinstance(obs, dict) and isinstance(obs.get("submission"), dict), "Missing observation submission")
    if obs["submission"].get("benchmark_version") == METRIC_VERSION:
        from .metrics import verify_generic
        return verify_generic(bundle, policy)
    if obs["submission"].get("benchmark_version") == HUTTER_VERSION:
        from .hutter import verify_hutter
        return verify_hutter(bundle, policy)
    require(set(policy) in ({"environment", "reviewers"}, {"environment", "reviewers", "mission_id"}), "Invalid BPB policy fields")
    authorized_mission = validate_mission(policy.get("mission_id", LEGACY_BPB_MISSION))
    env = validate_environment(policy["environment"])
    exact_keys(obs, ("submission", "environment", "runs", "parent_public_scores", "parent_heldout_scores",
                     "review_checks", "verified_at"), "observation")
    require(canonical(obs["environment"]) == canonical(env), "Unapproved benchmark environment")
    sub = validate_submission(obs["submission"], allow_legacy=True)
    require(submission_mission(sub) == authorized_mission, "Policy does not authorize this mission")
    timestamp(obs["verified_at"])
    require(isinstance(obs["review_checks"], dict) and set(obs["review_checks"]) == CHECKS
            and all(v is True for v in obs["review_checks"].values()), "Missing independent review")
    signed = observation_payload(obs)
    aliases = verified_reviewers(policy["reviewers"], bundle["signatures"], sub, signed)
    runs = obs["runs"]
    require(isinstance(runs, list) and len(runs) == len(SEEDS), "Five preregistered seeds required")
    public, heldout = [], []
    for seed, run in zip(SEEDS, runs):
        exact_keys(run, ("seed", "public_bpb", "heldout_bpb", "checkpoint_seconds", "steps", "log_sha256"), "run")
        require(type(run["seed"]) is int and run["seed"] == seed, "Seed mismatch")
        number(run["checkpoint_seconds"], 0.000001, BUDGET_SECONDS, "checkpoint time")
        require(type(run["steps"]) is int and run["steps"] > 0, "Invalid optimizer step count")
        matches(run["log_sha256"], SHA256, "log digest")
        public.append(number(run["public_bpb"], 0.000001, 100, "validation BPB"))
        heldout.append(number(run["heldout_bpb"], 0.000001, 100, "held-out BPB"))
    require(len({r["log_sha256"] for r in runs}) == len(SEEDS), "Repeated run evidence")
    prev, holdprev = obs["parent_public_scores"], obs["parent_heldout_scores"]
    if sub["kind"] == "baseline":
        require(prev == [] and holdprev == [], "Baseline cannot reference another experiment")
    else:
        for old, new in ((prev, public), (holdprev, heldout)):
            require(isinstance(old, list) and len(old) == len(SEEDS), "Parent evidence missing")
            for v in old:
                number(v, 0.000001, 100, "parent BPB")
            if sub["kind"] == "improvement":
                # A preregistered one-sided exact sign test: five of five positive, p = 1/32.
                require(passes_improvement(old, new), "Improvement below evidence threshold")
            else:
                require(all(abs(a - b) <= 0.005 * a for a, b in zip(old, new)), "Replication outside 0.5% tolerance")
    return {"id": digest(sub), "mission_id": submission_mission(sub), "github_id": sub["github_id"], "login": sub["login"],
            "benchmark_version": sub["benchmark_version"], "kind": sub["kind"],
            "val_bpb": statistics.median(public), "parent_id": sub["parent_id"],
            "parent_val_bpb": statistics.median(prev) if prev else None, "commit": sub["commit"],
            "evidence_sha256": hashlib.sha256(signed).hexdigest(), "title": sub["title"],
            "verified_at": obs["verified_at"], "verification": {
                "reviewers": sorted(aliases), "seeds": SEEDS, "public_scores": public,
                "heldout_scores": heldout, "parent_public_scores": prev, "parent_heldout_scores": holdprev,
                "sample_stdev_bpb": statistics.stdev(public), "recipe_sha256": digest(sub["recipe"]),
                "environment_sha256": digest(env), "log_sha256": [r["log_sha256"] for r in runs]}}
