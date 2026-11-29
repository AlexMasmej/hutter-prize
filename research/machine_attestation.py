"""Provider replay receipts and the RSI coordinator's countersignature, for opt-in Hutter policies."""
import argparse
import base64
import subprocess
import tempfile
import sys
from pathlib import Path

from . import hutter, metrics
from .protocol import SHA256, SLUG, canonical, digest, exact_keys, matches, require, strict_load, validate_submission
from .verify import openssl_binary, verify_signature

VERSION = "hutter-machine-v1"
RUN_DOMAIN = b"RSI Hutter provider replay v1\n"
COORDINATOR_DOMAIN = b"RSI Hutter coordinator acceptance v1\n"


def validate_trust(policy, sub):
    from .hutter_baseline import CORPUS_SHA256, reference
    exact_keys(policy, ("mission_id", "reference", "environment", "reviewers", "machine_attestation"), "machine policy")
    trust = policy["machine_attestation"]
    exact_keys(trust, ("version", "runner_sha256", "operators", "coordinator"), "machine trust")
    require(trust["version"] == VERSION and policy["reference"] == reference()
            and policy["mission_id"] == sub["mission_id"] == "hutter-prize"
            and sub["benchmark_version"] == "hutter-enwik9-v1", "Wrong mission or pinned July reference")
    env = hutter.validate_environment(policy["environment"])
    require(env.get("command_profile") == "cmix-enwik9-v1" and env["dataset_sha256"] == CORPUS_SHA256,
            "Wrong Hutter execution profile")
    matches(trust["runner_sha256"], SHA256, "approved provider workload digest")
    providers = policy["reviewers"]
    require(isinstance(providers, dict) and len(providers) == 2, "Two enrolled replay providers required")
    exact_keys(trust["operators"], providers.keys(), "registered provider operators")
    coordinator = trust["coordinator"]
    exact_keys(coordinator, ("id", "github_id", "ed25519_public_hex"), "coordinator identity")
    aliases, accounts, keys, operators = set(), set(), set(), set()

    def identity(alias, identity):
        matches(alias, SLUG, "attestor name")
        uid = matches(identity["github_id"], r"[1-9][0-9]{0,18}", "custodian GitHub account")
        key = matches(identity["ed25519_public_hex"], SHA256, "attestation key")
        require(alias not in aliases and uid not in accounts and key not in keys
                and alias != sub["login"] and uid != sub["github_id"], "Attestor identities must be independent of each other and contributor")
        aliases.add(alias)
        accounts.add(uid)
        keys.add(key)

    identity(coordinator["id"], coordinator)
    for alias, item in providers.items():
        exact_keys(item, ("github_id", "ed25519_public_hex"), "provider identity")
        identity(alias, item)
        operator = matches(trust["operators"][alias], SLUG, "enrolled provider operator")
        require(operator not in operators, "Two separately administered providers required")
        operators.add(operator)
    return trust


def run_payload(policy, sub, report):
    trust = validate_trust(policy, sub)
    exact_keys(report, ("submission_id", "policy_sha256", "reviewer", "run_id", "source_sha256", "measurement"), "provider report")
    require(report["policy_sha256"] == metrics.policy_digest(policy) and report["submission_id"] == digest(sub),
            "Receipt belongs to a different submission or policy")
    require(report["reviewer"] in policy["reviewers"], "Unregistered provider")
    matches(report["run_id"], r"[0-9a-f]{32}", "provider job identifier")
    matches(report["source_sha256"], SHA256, "source digest")
    hutter.measure(sub, policy["environment"], report["measurement"])
    return RUN_DOMAIN + canonical({"runner_sha256": trust["runner_sha256"], "report": report})


def coordinator_payload(policy, obs, receipts):
    hutter.validate_observation_fields(obs, policy)
    sub = validate_submission(obs["submission"])
    validate_trust(policy, sub)
    require(isinstance(receipts, list) and len(receipts) == 2, "Two signed provider receipts required")
    runs = obs["reproductions"]
    require(isinstance(runs, list) and len(runs) == 2, "Two measured runs required")
    by_provider = {}
    for run in runs:
        exact_keys(run, ("reviewer", "run_id", "source_sha256", "measurement"), "provider observation")
        alias = matches(run["reviewer"], SLUG, "provider")
        by_provider[alias] = run
    require(set(by_provider) == set(policy["reviewers"]), "Missing a provider run")
    seen = set()
    for receipt in receipts:
        exact_keys(receipt, ("reviewer", "signature"), "provider receipt")
        alias = matches(receipt["reviewer"], SLUG, "provider")
        require(alias in by_provider and alias not in seen, "Duplicate or unexpected provider receipt")
        report = {**by_provider[alias], "submission_id": digest(sub), "policy_sha256": obs["policy_sha256"]}
        verify_signature(policy["reviewers"][alias]["ed25519_public_hex"], receipt["signature"], run_payload(policy, sub, report))
        seen.add(alias)
    return COORDINATOR_DOMAIN + canonical({"observation": obs, "receipts": sorted(receipts, key=lambda r: r["reviewer"])})


def verify_endorsement(bundle, policy):
    signatures = bundle["signatures"]
    exact_keys(signatures, ("providers", "coordinator"), "machine signatures")
    payload = coordinator_payload(policy, bundle["observation"], signatures["providers"])
    verify_signature(policy["machine_attestation"]["coordinator"]["ed25519_public_hex"], signatures["coordinator"], payload)
    return set(policy["reviewers"]), payload


def raw_signature(path):
    raw = path.read_bytes()
    require(len(raw) == 64, "Expected a detached 64-byte Ed25519 signature")
    return base64.b64encode(raw).decode("ascii")


def sign_payload(payload, key, enrolled_public_key):
    # OpenSSL's Ed25519 one-shot mode requires a seekable message input.
    with tempfile.TemporaryDirectory() as tmp:
        message = Path(tmp) / "payload"
        message.write_bytes(payload)
        raw = subprocess.check_output([openssl_binary(), "pkeyutl", "-sign", "-rawin", "-inkey", str(key),
                                      "-in", str(message)], timeout=10)
    verify_signature(enrolled_public_key, base64.b64encode(raw).decode("ascii"), payload)
    return raw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("provider-payload", "provider-sign"):
        run = commands.add_parser(command)
        run.add_argument("--submission", required=True)
        run.add_argument("--report", required=True)
        if command == "provider-sign":
            run.add_argument("--key", type=Path, required=True)
    for command in ("coordinator-payload", "bundle", "endorse"):
        p = commands.add_parser(command)
        p.add_argument("--observation", required=True)
        p.add_argument("--receipt", nargs=2, action="append", required=True, metavar=("PROVIDER", "SIGNATURE_FILE"))
        if command == "endorse":
            p.add_argument("--key", type=Path, required=True)
        if command == "bundle":
            p.add_argument("--coordinator-signature", type=Path, required=True)
    parser.add_argument("--policy", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    policy = strict_load(args.policy)
    if args.command in ("provider-payload", "provider-sign"):
        report = strict_load(args.report)
        payload = run_payload(policy, validate_submission(strict_load(args.submission)), report)
        if args.command == "provider-sign":
            payload = sign_payload(payload, args.key, policy["reviewers"][report["reviewer"]]["ed25519_public_hex"])
    else:
        obs = strict_load(args.observation)
        receipts = [{"reviewer": alias, "signature": raw_signature(Path(path))} for alias, path in args.receipt]
        payload = coordinator_payload(policy, obs, receipts)
        # Run the same scientific checks before presenting bytes to the coordinator for signature.
        hutter.assess_observation(obs, policy, set(policy["reviewers"]), payload)
        if args.command in ("bundle", "endorse"):
            if args.command == "endorse":
                key = policy["machine_attestation"]["coordinator"]["ed25519_public_hex"]
                signature = base64.b64encode(sign_payload(payload, args.key, key)).decode("ascii")
            else:
                signature = raw_signature(args.coordinator_signature)
            bundle = {"observation": obs, "signatures": {"providers": receipts,
                      "coordinator": signature}}
            from .verify import verify_bundle
            verify_bundle(bundle, policy)
            payload = canonical(bundle)
    with args.out.open("xb") as fp:
        fp.write(payload)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        sys.exit(str(error))
