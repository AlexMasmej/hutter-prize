"""Independent RSI compression receipts. Official awards are adjudicated separately."""
import hashlib

from .protocol import (HUTTER_VERSION, SHA256, canonical, digest, exact_keys,
                       matches, number, require, validate_submission)

CORPUS_SIZE = 1_000_000_000
CORPUS_SHA1 = "2996e86fb978f93cca8f566cc56998923e7fe581"
CHECKS = {"source_attribution", "independent_reproduction", "novelty_and_lineage", "artifact_retention",
          "osi_source_reviewed", "no_external_inputs", "resource_limits_verified", "instructions_and_sizes_verified"}


def integer(value, lower, upper, label):
    require(type(value) is int and lower <= value <= upper, f"Invalid {label}")
    return value


def validate_artifacts(recipe):
    exact_keys(recipe, ("format", "compressor_sha256", "decompressor_sha256", "archive_sha256",
                        "compress_options", "decompress_options"), "compression recipe")
    require(recipe["format"] in ("self-extracting", "split"), "Unknown archive format")
    for kind in ("compressor_sha256", "archive_sha256"):
        matches(recipe[kind], SHA256, kind)
    if recipe["format"] == "self-extracting":
        require(recipe["decompressor_sha256"] is None, "Self-extracting archive embeds its decoder")
    else:
        matches(recipe["decompressor_sha256"], SHA256, "decoder digest")
    for key in ("compress_options", "decompress_options"):
        opts = recipe[key]
        require(isinstance(opts, list) and len(opts) <= 32, "Invalid option vector")
        for value in opts:
            matches(value, r"[a-zA-Z0-9._+/=:-]{1,128}", "literal application argument")
    return recipe


def score(recipe, compressor, decoder, archive):
    validate_artifacts(recipe)
    integer(compressor, 1, CORPUS_SIZE, "compressor bytes")
    integer(archive, 1, CORPUS_SIZE, "archive bytes")
    integer(decoder, 0 if recipe["format"] == "self-extracting" else 1, CORPUS_SIZE, "decoder bytes")
    if recipe["format"] == "self-extracting":
        require(decoder == 0, "Embedded decoder is counted inside archive length")
        multiplier = 0
    elif recipe["compressor_sha256"] == recipe["decompressor_sha256"]:
        require(compressor == decoder, "Identical executable must have identical size")
        multiplier = 1
    else:
        multiplier = 2
    # Each required space-delimited argument is charged incl. its leading separator.
    option_bytes = sum(len((" " + a).encode("ascii")) for key in ("compress_options", "decompress_options") for a in recipe[key])
    return compressor + multiplier * decoder + archive + option_bytes


def validate_environment(env):
    fields = {"image_sha256", "dataset_sha256", "geekbench5_single_core", "cpu_model", "platform", "logical_cpus", "memory_limit_bytes", "disk_limit_bytes"}
    if isinstance(env,dict) and "command_profile" in env:
        fields.add("command_profile")
        require(env["command_profile"] == "cmix-enwik9-v1", "Unknown Hutter invocation profile")
    exact_keys(env, fields, "Hutter environment")
    integer(env["geekbench5_single_core"], 1, 100_000, "Geekbench 5 single-core score")
    return validate_runtime_limits(env)


def validate_runtime_limits(env):
    for k in ("image_sha256", "dataset_sha256"):
        matches(env[k], SHA256, k)
    matches(env["cpu_model"], r"[\w ().@+/-]{2,100}", "CPU model")
    integer(env["logical_cpus"], 1, 1, "CPU count")
    integer(env["memory_limit_bytes"], 1, 10_000_000_000, "memory limit")
    integer(env["disk_limit_bytes"], 1, 100_000_000_000, "disk limit")
    require(env["platform"] == "linux-x86_64", "Unsupported verifier platform")
    return env


def measure_artifacts(sub, env, m):
    exact_keys(m, ("input_bytes", "input_sha1", "input_sha256", "output_bytes", "output_sha256", "byte_identical",
                   "compressor_bytes", "decompressor_bytes", "archive_bytes", "archive_sha256",
                   "compressor_sha256", "decompressor_sha256", "compress_seconds", "decompress_seconds",
                   "compression_log_sha256", "decompression_log_sha256"), "measurement")
    integer(m["input_bytes"], CORPUS_SIZE, CORPUS_SIZE, "input bytes")
    integer(m["output_bytes"], CORPUS_SIZE, CORPUS_SIZE, "output bytes")
    require(m["input_sha1"] == CORPUS_SHA1 and
            m["input_sha256"] == m["output_sha256"] == env["dataset_sha256"] and m["byte_identical"] is True, "Lossless enwik9 reconstruction required")
    for k in ("archive_sha256", "compressor_sha256", "decompressor_sha256"):
        require(m[k] == sub["recipe"][k], "Artifact differs from submitted hash")
    for k in ("compression_log_sha256", "decompression_log_sha256"):
        matches(m[k], SHA256, k)
    return score(sub["recipe"], m["compressor_bytes"], m["decompressor_bytes"], m["archive_bytes"])


def measure(sub, env, m):
    total = measure_artifacts(sub, env, m)
    for k in ("compress_seconds", "decompress_seconds"):
        number(m[k], 0.000001, 252_000_000, k)
        require(m[k] * env["geekbench5_single_core"] < 70_000 * 3600, "Run exceeds per-program resource limit")
    return total


def verify_hutter(bundle, policy):
    from .verify import observation_payload, verified_reviewers
    obs = bundle["observation"]
    validate_observation_fields(obs, policy)
    if "machine_attestation" in policy:
        from .machine_attestation import verify_endorsement
        reviewers, signed = verify_endorsement(bundle, policy)
    else:
        sub = validate_submission(obs["submission"])
        signed = observation_payload(obs)
        reviewers = verified_reviewers(policy["reviewers"], bundle["signatures"], sub, signed)
    return assess_observation(obs, policy, reviewers, signed)


def validate_observation_fields(obs, policy):
    modern = "reference" in policy
    keys = {"environment", "reviewers", "mission_id"}
    if "machine_attestation" in policy:
        keys.add("machine_attestation")
    exact_keys(policy, keys | ({"reference"} if modern else set()), "Hutter verifier policy")
    fields = {"submission", "environment", "measurement", "parent_total_bytes", "review_checks", "verified_at"}
    exact_keys(obs, fields | ({"reproductions","policy_sha256"} if modern else set()), "compression observation")


def assess_observation(obs, policy, reviewers, signed):
    from .verify import timestamp
    modern = "reference" in policy
    sub = validate_submission(obs["submission"])
    require(sub["benchmark_version"] == HUTTER_VERSION and sub["mission_id"] == policy["mission_id"], "Policy does not authorize this Hutter mission")
    env = validate_environment(obs["environment"])
    require(canonical(env) == canonical(policy["environment"]), "Unapproved Hutter environment")
    timestamp(obs["verified_at"])
    exact_keys(obs["review_checks"], CHECKS, "review checks")
    require(all(v is True for v in obs["review_checks"].values()), "Independent reviews incomplete")
    m = obs["measurement"]
    total = measure(sub, env, m)
    details = {"strong_baseline":False}
    if modern:
        require(env.get("command_profile") == "cmix-enwik9-v1", "Progressive Hutter must pin the published executable interface")
        from .metrics import independent_runs, reference_spec
        ref = reference_spec(policy["reference"], hutter=True)
        require(ref["name"] == "fx2-cmix-T (2026-07-24)" and ref["url"] == "https://prize.hutter1.net/"
                and ref["value"] == 100_424_672, "Hutter progressive mining requires the approved named reference")
        score2, source, runs = independent_runs(obs, policy, reviewers, lambda raw: measure(sub, env, raw))
        require(score2 == total and canonical(m) == canonical(obs["reproductions"][0]["measurement"]), "Primary and independent evidence disagree")
        # An independent replay of an archived record can qualify the same reference
        # without mutating the original record or awarding its historical frontier delta.
        strong = (total == ref["value"] and m["compressor_bytes"] == 3_428_474 and m["archive_bytes"] == 96_996_198
                  and sub["recipe"]["format"] == "self-extracting" and m["archive_sha256"] == ref["artifact_sha256"]
                  and m["compressor_sha256"] == ref["compressor_sha256"] and source == ref["source_sha256"]
                  and sub["commit"] == ref["source_commit"])
        if sub["kind"] == "baseline":
            require(strong, "Baseline must reproduce the published Hutter artifacts and score")
        details = {"strong_baseline": strong, "reference":ref, "reference_sha256":digest(ref),
                   "policy_sha256":obs["policy_sha256"], "source_sha256":source, "reproductions":runs}
    if "machine_attestation" in policy:
        trust = policy["machine_attestation"]
        details.update(attestation_version=trust["version"], coordinator=trust["coordinator"]["id"],
                       provider_operators=trust["operators"], runner_sha256=trust["runner_sha256"])
    prev = obs["parent_total_bytes"]
    if sub["kind"] == "baseline":
        require(prev is None, "Baseline cannot reference a previous size")
    else:
        integer(prev, 1, 4 * CORPUS_SIZE + 10_000, "parent total bytes")
        require((total < prev if sub["kind"] == "improvement" else total == prev), "Invalid improvement or replication")
    return {"id": digest(sub), "mission_id": sub["mission_id"], "benchmark_version": HUTTER_VERSION,
            "kind": sub["kind"], "github_id": sub["github_id"], "login": sub["login"], "commit": sub["commit"],
            "parent_id": sub["parent_id"], "parent_total_bytes": prev, "verified_at": obs["verified_at"], "title": sub["title"],
            "total_bytes": total, "archive_bytes": m["archive_bytes"], "val_bpb": None, "parent_val_bpb": None,
            "evidence_sha256": hashlib.sha256(signed).hexdigest(), "verification": {
                "environment_sha256": digest(env), "recipe_sha256": digest(sub["recipe"]), "reviewers": sorted(reviewers),
                "archive_sha256": m["archive_sha256"], "reconstruction_sha256": m["output_sha256"],
                "official_award_status": "unconfirmed", **details}}
