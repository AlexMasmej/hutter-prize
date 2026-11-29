"""Public, deterministic submission format. No contributor code is executed."""
import hashlib
import json
import math
import re
from pathlib import Path

VERSION = "rsi-bpb-v1"
LEGACY_BPB_MISSION = "five-minute-frontier"
HUTTER_MISSION = "hutter-prize"
HUTTER_VERSION = "hutter-enwik9-v1"
METRIC_VERSION = "rsi-metric-v1"
SUBMISSION_VERSION = 2
MISSION_ID = r"[a-z0-9]+(?:-[a-z0-9]+)*"
SEEDS = [17, 42, 73, 101, 137]
GPU = "NVIDIA H100 80GB HBM3"
BUDGET_SECONDS = 300
BASELINE = {"layers": 6, "width": 384, "heads": 6, "batch_size": 8,
            "learning_rate": 0.0006, "weight_decay": 0.1, "activation": "gelu",
            "optimizer": "adamw", "lr_schedule": "constant"}
ALLOWED = {
    "layers": [4, 6, 8, 12], "width": [256, 384, 512, 768], "heads": [4, 6, 8, 12],
    "batch_size": [4, 8, 16], "activation": ["gelu", "silu"],
    "optimizer": ["adamw", "sgd"], "lr_schedule": ["constant", "cosine"],
}
SLUG = r"[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?"
SHA256 = r"[a-f0-9]{64}"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def exact_keys(value, keys, name):
    require(isinstance(value, dict) and set(value) == set(keys), f"Invalid {name} fields")


def matches(value, pattern, name):
    require(isinstance(value, str) and re.fullmatch(pattern, value, flags=re.ASCII), f"Invalid {name}")
    return value


def number(value, lo, hi, name):
    require(type(value) in (int, float) and math.isfinite(value) and lo <= value <= hi, f"Invalid {name}")
    return value


def canonical(obj):
    return json.dumps(obj, ensure_ascii=True, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()


def digest(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()


def strict_load(path):
    def pairs(items):
        out = {}
        for key, val in items:
            require(key not in out, f"Duplicate JSON key: {key}")
            out[key] = val
        return out
    file = Path(path)
    require(file.stat().st_size <= 131072, "JSON exceeds 128 KiB")
    return json.loads(file.read_bytes(), object_pairs_hook=pairs, parse_constant=lambda x: require(False, "Nonfinite JSON value"))


def validate_recipe(recipe):
    exact_keys(recipe, BASELINE, "recipe")
    for key, values in ALLOWED.items():
        require(type(recipe[key]) is type(values[0]) and recipe[key] in values, f"Invalid {key}")
    require(recipe["width"] % recipe["heads"] == 0, "Heads must divide model width")
    number(recipe["learning_rate"], 0.00001, 0.1, "learning_rate")
    number(recipe["weight_decay"], 0, 1, "weight_decay")
    # Canonical numeric representations prevent trivial duplicate recipe identities.
    return {**recipe, "learning_rate": float(recipe["learning_rate"]), "weight_decay": float(recipe["weight_decay"])}


def validate_mission(value):
    require(isinstance(value, str) and 1 <= len(value) <= 64, "Invalid mission ID")
    return matches(value, MISSION_ID, "mission ID")


def submission_mission(sub):
    # Legacy records predate the multi-mission format and belong to the inaugural mission.
    return sub.get("mission_id", LEGACY_BPB_MISSION)


def validate_submission(sub, *, allow_legacy=False):
    fields = ["benchmark_version", "kind", "github_id", "login", "commit", "parent_id", "title", "hypothesis", "recipe"]
    if not (allow_legacy and isinstance(sub, dict) and "submission_version" not in sub and "mission_id" not in sub):
        fields += ["submission_version", "mission_id"]
    exact_keys(sub, fields, "submission")
    if "mission_id" in sub:
        require(type(sub["submission_version"]) is int and sub["submission_version"] == SUBMISSION_VERSION, "Unknown submission version")
        validate_mission(sub["mission_id"])
    hutter = sub["benchmark_version"] == HUTTER_VERSION
    require(sub["benchmark_version"] in (VERSION, HUTTER_VERSION, METRIC_VERSION), "Unknown benchmark version")
    mission = submission_mission(sub)
    require((mission != HUTTER_MISSION or hutter) and
            (mission != LEGACY_BPB_MISSION or sub["benchmark_version"] == VERSION), "Reserved mission and benchmark must match")
    require(not hutter or "mission_id" in sub, "Hutter evidence must explicitly bind a mission")
    require(sub["kind"] in ("baseline", "improvement", "replication"), "Unknown contribution kind")
    matches(sub["github_id"], r"[1-9][0-9]{0,18}", "GitHub account ID")
    matches(sub["login"], SLUG, "lowercase GitHub login")
    matches(sub["commit"], r"[a-f0-9]{40}", "source commit")
    for field, minimum, maximum in (("title", 6, 120), ("hypothesis", 20, 1600)):
        value = sub[field]
        require(isinstance(value, str) and value == value.strip() and minimum <= len(value) <= maximum and all(c.isprintable() for c in value), f"Invalid {field}")
    if sub["benchmark_version"] == METRIC_VERSION:
        require("mission_id" in sub, "A metric requires an explicit registered mission")
        recipe = sub["recipe"]
        exact_keys(recipe, ("source_sha256", "artifact_sha256"), "candidate specification")
        for field in recipe:
            matches(recipe[field], SHA256, field)
    elif hutter:
        from .hutter import validate_artifacts
        recipe = validate_artifacts(sub["recipe"])
    else:
        recipe = validate_recipe(sub["recipe"])
    if sub["kind"] == "baseline":
        require(sub["parent_id"] is None and (sub["benchmark_version"] != VERSION or recipe == BASELINE), "Baseline must use the reference recipe")
    else:
        matches(sub["parent_id"], SHA256, "parent record ID")
    return {**sub, "recipe": recipe}

UPSTREAM = "c2450add72cc80317be1fe8111974b892da10944"
DATA_REVISION = "915333b4f8b8684f39aeaafea600fea6f43fb703"
