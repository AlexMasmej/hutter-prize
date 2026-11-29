"""Prepare independent reviewer measurements and a common unsigned observation."""
import argparse
import datetime
import json
from pathlib import Path

from . import hutter, metrics
from .hutter_run import file_hash
from .protocol import (HUTTER_VERSION, METRIC_VERSION, SLUG, canonical,digest,exact_keys,matches,require,
                       strict_load,validate_submission)


def run_record(args):
    sub=validate_submission(strict_load(args.submission))
    policy=strict_load(args.policy)
    require(policy["mission_id"] == sub["mission_id"], "Wrong mission policy")
    reviewer=matches(args.reviewer,SLUG,"reviewer")
    require(reviewer in policy["reviewers"], "Reviewer is outside policy")
    source_sha=file_hash(args.source)
    raw=strict_load(args.result)
    if sub["benchmark_version"]==HUTTER_VERSION:
        require("reference" in policy and canonical(raw["submission"])==canonical(sub) and raw["environment"]==policy["environment"],
                "Hutter worker and registered policy must match")
        receipt=raw["measurement"]
        hutter.measure(sub,policy["environment"],receipt)
        # Confirm both actual worker logs are retained, not just their digest strings.
        for name in ("compression","decompression"):
            require(file_hash(args.result.parent / (name+".log"),16*1024*1024)==receipt[name+"_log_sha256"], "Reproduction logs differ")
        # hutter_run creates this identifier once per execution, never during packaging.
        invocation=strict_load(args.result.parent/"run.json")
        require(invocation["submission_id"]==digest(sub) and invocation["measurement_sha256"]==digest(receipt),
                "Hutter run provenance differs from measurement")
        if "machine_attestation" in policy:
            from .machine_attestation import validate_trust
            trust = validate_trust(policy, sub)
            require(invocation.get("runner_sha256") == trust["runner_sha256"], "Unapproved Hutter runner build")
        run_id=invocation["run_id"]
    elif sub["benchmark_version"]==METRIC_VERSION:
        metrics.validate_metric_spec(policy["metric"],policy["reference"])
        require(args.protocol and args.artifact and args.log, "Generic run needs actual protocol, artifact and measurement log files")
        require(file_hash(args.protocol)==policy["metric"]["protocol_sha256"], "Wrong registered evaluator artifact")
        artifact=file_hash(args.artifact)
        require(source_sha==sub["recipe"]["source_sha256"] and artifact==sub["recipe"]["artifact_sha256"], "Source or test artifact mismatch")
        exact_keys(raw,("run_id","submission_id","protocol_sha256","artifact_sha256","value","log_sha256"),"isolated evaluator output")
        require(raw["submission_id"]==digest(sub) and raw["protocol_sha256"]==policy["metric"]["protocol_sha256"]
                and raw["artifact_sha256"]==artifact and raw["log_sha256"]==file_hash(args.log,16*1024*1024),"Metric provenance mismatch")
        receipt={"value":metrics.metric_int(raw["value"]),"artifact_sha256":artifact,"log_sha256":raw["log_sha256"]}
        run_id=raw["run_id"]
    else:
        raise ValueError("Progressive evidence needs an integer metric")
    return {"submission_id":digest(sub),"policy_sha256":metrics.policy_digest(policy),"reviewer":reviewer,
            "run_id":matches(run_id,r"[0-9a-f]{32}","unique worker invocation"),"source_sha256":source_sha,"measurement":receipt}


def assemble(sub,policy,reports,parent,at):
    sub=validate_submission(sub)
    require(sub["mission_id"]==policy["mission_id"] and len(reports)==2,"Mismatched policy or number of reports")
    require(bool(parent)==(sub["kind"]!="baseline"),"Baseline starts a frontier; others require an accepted parent")
    if parent:
        require(parent["id"]==sub["parent_id"] and parent["mission_id"]==sub["mission_id"]
                and parent["benchmark_version"]==sub["benchmark_version"],"Incorrect parent")
        require(parent["verification"].get("policy_sha256")==metrics.policy_digest(policy),"Parent belongs to another scientific policy")
    observations=[]
    for r in reports:
        exact_keys(r,("submission_id","policy_sha256","reviewer","run_id","source_sha256","measurement"),"reviewer report")
        require(r["submission_id"]==digest(sub) and r["policy_sha256"]==metrics.policy_digest(policy),"Attempt to mix reports")
        observations.append({k:v for k,v in r.items() if k not in ("submission_id","policy_sha256")})
    reviewers={r["reviewer"] for r in observations}
    require(len(reviewers)==2 and reviewers <= set(policy["reviewers"]), "Two distinct trusted operators required")
    out={"submission":sub,"reproductions":observations,"policy_sha256":metrics.policy_digest(policy),"verified_at":at}
    if sub["benchmark_version"]==HUTTER_VERSION:
        env=hutter.validate_environment(policy["environment"])
        metrics.reference_spec(policy["reference"],hutter=True)
        metrics.independent_runs(out,policy,reviewers,lambda m:hutter.measure(sub,env,m))
        out.update(environment=env, measurement=observations[0]["measurement"],parent_total_bytes=parent["total_bytes"] if parent else None,
                   review_checks=dict.fromkeys(sorted(hutter.CHECKS),False))
    else:
        require(sub["benchmark_version"]==METRIC_VERSION,"Unsupported progressive benchmark")
        metrics.validate_metric_spec(policy["metric"],policy["reference"])
        metrics.independent_runs(out,policy,reviewers,lambda m:metrics.metric_int(m["value"]))
        out.update(parent_metric_value=parent["metric_value"] if parent else None,review_checks=dict.fromkeys(sorted(metrics.CHECKS),False))
    return out


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    cmds=parser.add_subparsers(dest="command",required=True)
    r=cmds.add_parser("capture",help="verify files retained from a single independent verifier run")
    for k in ("submission","policy","source","result","out"):
        r.add_argument("--"+k,type=Path,required=True)
    r.add_argument("--reviewer",required=True)
    for k in ("protocol","artifact","log"):
        r.add_argument("--"+k,type=Path)
    a=cmds.add_parser("assemble",help="assemble a two-run observation for offline inspection and signing")
    for k in ("submission","policy","out"):
        a.add_argument("--"+k,type=Path,required=True)
    a.add_argument("--run",type=Path,action="append",required=True)
    a.add_argument("--parent",type=Path)
    ref=cmds.add_parser("hutter-reference",help="pin a published reference after obtaining its official artifacts")
    for k in ("source","archive","compressor","out"):
        ref.add_argument("--"+k,type=Path,required=True)
    ref.add_argument("--commit",required=True)
    args=parser.parse_args()
    try:
        if args.command=="capture":
            result=run_record(args)
        elif args.command=="assemble":
            now=datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            result=assemble(strict_load(args.submission),strict_load(args.policy),[strict_load(p) for p in args.run],
                            strict_load(args.parent) if args.parent else None,now)
        else:
            require(args.archive.stat().st_size==96_996_198 and args.compressor.stat().st_size==3_428_474,"Wrong published Hutter artifact sizes")
            result={"name":"fx2-cmix-T (2026-07-24)","url":"https://prize.hutter1.net/","value":100_424_672,
                    "source_commit":matches(args.commit,r"[0-9a-f]{40}","reference commit"),
                    "artifact_sha256":file_hash(args.archive),"compressor_sha256":file_hash(args.compressor),"source_sha256":file_hash(args.source)}
        with args.out.open("x") as fp:
            json.dump(result,fp,indent=2,allow_nan=False)
            fp.write("\n")
    except (ValueError,KeyError,OSError) as e:
        raise SystemExit(str(e)) from None


if __name__=="__main__":
    main()
