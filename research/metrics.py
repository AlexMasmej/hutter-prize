"""Independently reproduced integer measurements under operator-registered scientific protocols."""
import hashlib
from urllib.parse import urlsplit

from .protocol import (METRIC_VERSION, SHA256, canonical, digest, exact_keys, matches, require, validate_submission)

LIMIT = 2**52 - 1
CHECKS = {"source_attribution", "independent_reproduction", "novelty_and_lineage",
          "artifact_retention", "reference_and_protocol_verified"}


def metric_int(value):
    require(type(value) is int and -LIMIT <= value <= LIMIT, "Metric must be an exact signed integer within the supported range")
    return value


def reference_spec(ref, *, hutter=False):
    fields = {"name", "url", "value", "source_commit", "source_sha256", "artifact_sha256"}
    exact_keys(ref, (fields | {"compressor_sha256"}) if hutter else fields, "pinned public reference")
    require(isinstance(ref["name"], str) and 1 <= len(ref["name"]) <= 120 and ref["name"].isprintable(), "Invalid reference name")
    require(isinstance(ref["url"], str) and len(ref["url"]) <= 1024, "Invalid public reference URL")
    url = urlsplit(ref["url"])
    require(url.scheme == "https" and url.hostname and not url.username and not url.password,
            "Reference needs a public HTTPS provenance URL")
    metric_int(ref["value"])
    matches(ref["source_commit"], r"[0-9a-f]{40}", "reference source commit")
    for field in ("source_sha256", "artifact_sha256") + (("compressor_sha256",) if hutter else ()):
        matches(ref[field], SHA256, field)
    return ref


def policy_digest(policy):
    # The public replay copy may omit reviewers who did not sign. Signatures still
    # verify against the independently trusted allowlist. All scientific terms are bound.
    if "machine_attestation" in policy:
        return digest(policy)  # The new version pins all three public keys and both provider identities.
    return digest({k: v for k, v in policy.items() if k != "reviewers"})


def validate_metric_spec(metric, reference):
    exact_keys(metric, ("key", "unit", "direction", "protocol_sha256", "reference_sha256"), "registered metric")
    matches(metric["key"], r"[a-z][a-z0-9_]{0,47}", "metric key")
    matches(metric["unit"], r"[a-zA-Z0-9%µ][a-zA-Z0-9 %µ./_-]{0,47}", "metric unit")
    require(metric["direction"] in ("lower", "higher"), "Invalid registered direction")
    matches(metric["protocol_sha256"], SHA256, "metric protocol")
    require(metric["reference_sha256"] == digest(reference_spec(reference)), "Incorrect pinned reference digest")


def independent_runs(obs, policy, signers, evaluate):
    require(obs["policy_sha256"] == policy_digest(policy), "Observation is bound to a different scientific policy")
    runs = obs["reproductions"]
    require(isinstance(runs,list) and len(runs) == 2, "Require two independent reproductions")
    copies, measurement_ids, operators, evidence, values, sources = set(), set(), set(), [], [], set()
    for run in runs:
        exact_keys(run, ("reviewer", "run_id", "source_sha256", "measurement"), "independent run")
        reviewer = run["reviewer"]
        require(isinstance(reviewer,str) and reviewer in signers and reviewer not in operators,
                "Each signing reviewer must attest their own run")
        run_id = matches(run["run_id"], r"[0-9a-f]{32}", "fresh independent run ID")
        source = matches(run["source_sha256"], SHA256, "source bundle digest")
        m = run["measurement"]
        require(isinstance(m,dict), "Missing independent raw measurement")
        mid = digest(m)
        require(run_id not in copies and mid not in measurement_ids, "Identical run or evidence reused")
        copies.add(run_id); measurement_ids.add(mid); operators.add(reviewer); sources.add(source)
        values.append(evaluate(m))
        evidence.append({"reviewer":reviewer, "run_id":run_id, "measurement_sha256":mid})
    require(len(sources) == 1 and values[0] == values[1], "Independent runs disagree")
    return values[0], next(iter(sources)), evidence


def verify_generic(bundle, policy):
    from .verify import observation_payload, timestamp, verified_reviewers
    exact_keys(policy, ("mission_id", "metric", "reference", "reviewers"), "registered scientific policy")
    metric, ref = policy["metric"], policy["reference"]
    validate_metric_spec(metric, ref)
    obs = bundle["observation"]
    exact_keys(obs, ("submission", "policy_sha256", "reproductions", "parent_metric_value", "review_checks", "verified_at"), "metric observation")
    sub = validate_submission(obs["submission"])
    require(sub["mission_id"] == policy["mission_id"] and sub["benchmark_version"] == METRIC_VERSION, "Wrong mission or metric")
    timestamp(obs["verified_at"])
    exact_keys(obs["review_checks"], CHECKS, "metric review checks")
    require(all(v is True for v in obs["review_checks"].values()), "Incomplete metric review")
    signed = observation_payload(obs)
    signers = verified_reviewers(policy["reviewers"], bundle["signatures"], sub, signed)
    recipe = sub["recipe"]

    def measure(m):
        exact_keys(m, ("value", "artifact_sha256", "log_sha256"), "independent metric measurement")
        matches(m["log_sha256"], SHA256, "run evidence digest")
        require(m["artifact_sha256"] == recipe["artifact_sha256"], "Measured artifact differs")
        return metric_int(m["value"])

    value, source, runs = independent_runs(obs, policy, signers, measure)
    require(source == recipe["source_sha256"], "Reproduction source differs from submission")
    parent = obs["parent_metric_value"]
    baseline = sub["kind"] == "baseline"
    if baseline:
        require(parent is None and value == ref["value"] and recipe["artifact_sha256"] == ref["artifact_sha256"]
                and source == ref["source_sha256"] and sub["commit"] == ref["source_commit"],
                "Baseline must reproduce the preregistered reference")
    else:
        metric_int(parent)
        delta = (parent-value) if metric["direction"] == "lower" else (value-parent)
        require(delta > 0 if sub["kind"] == "improvement" else delta == 0, "Candidate does not satisfy registered metric direction")
    return {**{field:sub[field] for field in ("mission_id","benchmark_version","kind","github_id","login","commit","title","parent_id")},
            "id":digest(sub), "val_bpb":None, "parent_val_bpb":None, "verified_at":obs["verified_at"],
            "evidence_sha256":hashlib.sha256(signed).hexdigest(), "metric_value":value, "parent_metric_value":parent,
            "metric_key":metric["key"], "metric_unit":metric["unit"], "metric_direction":metric["direction"],
            "verification":{"environment_sha256":digest(metric), "recipe_sha256":digest(recipe), "reviewers":sorted(signers),
                            "reference":ref, "reference_sha256":digest(ref), "policy_sha256":obs["policy_sha256"],
                            "strong_baseline":baseline, "reproductions":runs, "source_sha256":source,
                            "artifact_sha256":recipe["artifact_sha256"], "protocol_sha256":metric["protocol_sha256"]}}
