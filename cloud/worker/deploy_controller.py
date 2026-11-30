#!/usr/bin/env python3
"""Deploy the isolated, single-slot preliminary controller from an immutable Git revision."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import tempfile

PROJECT = "vocal-spirit-516006-c0"
NUMBER = "702918662527"
REGION = "us-east1"
ZONE = REGION + "-b"
BUCKET = "hutter-intake-" + NUMBER
NETWORK = "hutter-trial-vpc"
SUBNET = "hutter-trial-private"
CIDR = "10.224.24.0/28"
FIREWALL = "hutter-trial-isolated-egress"
LOG_BUCKET = "hutter-trial-serial"
SINK = "hutter-trial-serial"
IMAGE = "hutter-worker-8ab74df9d5"
BAKED_CODE = "8ab74df9d5e12b9fab8ee53e3937f80533705957"
BAKED_RUNNER = "e7a75288e8bb13a2b44db378d33363ed4f2cea0f6b251bb3167e0526fdc038ff"
REVIEW = None
CONTROL = "hutter-trial-control"
PREP = "hutter-trial-prep"
TRIGGER = "hutter-intake-trigger"
JOB = "hutter-research-controller"
OWNER = "Hutter single-slot research worker v1"
VMS = ["hutter-trial-01-prep", "hutter-trial-01-run"]
DISKS = [v + "-boot" for v in VMS] + ["hutter-trial-01-data"]
VIEW = f"projects/{PROJECT}/locations/{REGION}/buckets/{LOG_BUCKET}/views/_AllLogs"
GCS = f"projects/_/buckets/{BUCKET}/objects/hutter/intake/v1/"
SLOT = GCS + "workers/v1/slots/01/"
TICKET = GCS + "staging/v1/slots/01/ready.json"


def require(test, msg):
    if not test:
        raise SystemExit(msg)


def missing_resource(args, stderr):
    """Only recognize a describe error for the named resource in the requested parent."""
    if "describe" not in args:
        return False
    index = args.index("describe")
    if index + 1 >= len(args):
        return False
    group, name, flags = tuple(args[:index]), args[index + 1], args[index + 2:]
    prefix = "ERROR: (gcloud." + ".".join((*group, "describe")) + ") "
    message = stderr.strip()
    if not message.startswith(prefix):
        return False
    message = message[len(prefix):]
    # gcloud may append the active-account annotation to API errors. Do not strip diagnostic errors.
    message = re.sub(r"\s+This command is authenticated as [^\s]+ which is the active account specified "
                     r"by the \[core/account\] property\.?\Z", "", message)
    if group == ("run", "jobs"):
        regional_job = (name == JOB and flags == ["--region=" + REGION]) or (
            name in ("hutter-research-stage", "hutter-candidate-intake") and flags == ["--region=us-east4"])
        return regional_job and message == f"Cannot find job [{name}]."
    if group == ("scheduler", "jobs"):
        return (name == JOB and flags == ["--location=" + REGION] and message == "NOT_FOUND: Job not found.")
    if group == ("iam", "service-accounts"):
        return not flags and name in (email(PREP), email(CONTROL)) and message == "NOT_FOUND: Unknown service account."
    if group == ("iam", "roles"):
        return not flags and message == f"NOT_FOUND: The role named projects/{PROJECT}/roles/{name} was not found."
    if group == ("logging", "buckets"):
        return (name == LOG_BUCKET and flags == ["--location=" + REGION]
                and message == f"NOT_FOUND: Bucket `{name}` in location `{REGION}` does not exist.")
    if group == ("logging", "sinks"):
        return not flags and name == SINK and message == f"NOT_FOUND: projects/{PROJECT}/sinks/{name} does not exist."
    compute = {
        ("compute", "networks"): (NETWORK, [], f"global/networks/{NETWORK}"),
        ("compute", "networks", "subnets"): (SUBNET, ["--region=" + REGION], f"regions/{REGION}/subnetworks/{SUBNET}"),
        ("compute", "firewall-rules"): (FIREWALL, [], f"global/firewalls/{FIREWALL}"),
    }
    if group in compute:
        target, required_flags, path = compute[group]
        detail = f"The resource 'projects/{PROJECT}/{path}' was not found"
        return (name == target and flags == required_flags
                and message in (f"Could not fetch resource:\n - {detail}", f"NOT_FOUND: {detail}", f"NOT_FOUND: {detail}."))
    return False


def gc(args, *, allow_missing=False, parse=False):
    cmd = ["gcloud", *args, "--project=" + PROJECT, "--quiet"]
    if parse:
        cmd.append("--format=json")
    if REVIEW is not None:
        require(not parse, "Unexpected live lookup while rendering the local review")
        REVIEW.append(cmd)
        return ""
    # Metadata reads and IAM bindings can lag creation. Never retry an ambiguous insert after a transport failure.
    for attempt in range(7):
        process = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if not process.returncode:
            break
        absent = missing_resource(args, process.stderr)
        if allow_missing and absent:
            return None
        if allow_missing and re.search(r"PERMISSION_DENIED|UNAUTHENTICATED|HTTPError (401|403)", process.stderr, re.I):
            break
        retryable = absent or re.search(r"etag|concurrent policy|ABORTED|rate.limit|temporarily unavailable|not yet propagated|"
                              r"service account.*(does not exist|not found)|role.*(does not exist|not found)|"
                              r"PERMISSION_DENIED|Permission.*denied", process.stderr, re.I)
        if not retryable or attempt == 6:
            break
        time.sleep(min(8 * 2**attempt, 50))
    if process.returncode:
        raise SystemExit(process.stderr.strip() or "gcloud request failed")
    return json.loads(process.stdout) if parse else process.stdout.strip()


def ensure(group, name, create_args, check, where=(), verb="describe"):
    args = group.split()
    if REVIEW is not None:
        gc([*args, "create", name, *where, *create_args])
        return
    obj = gc([*args, verb, name, *where], allow_missing=True, parse=True)
    if obj is None:
        gc([*args, "create", name, *where, *create_args])
        obj = gc([*args, verb, name, *where], parse=True)
    require(check(obj), "Refusing to reuse incompatible " + group + " " + name)
    return obj


def network():
    ensure("compute networks", NETWORK, ["--subnet-mode=custom", "--description=" + OWNER],
           lambda n: not n.get("autoCreateSubnetworks") and not n.get("peerings") and n.get("description") == OWNER)
    ensure("compute networks subnets", SUBNET, ["--network=" + NETWORK, "--range=" + CIDR,
           "--enable-private-ip-google-access", "--description=" + OWNER],
           lambda n: n["network"].endswith("/networks/" + NETWORK) and n["ipCidrRange"] == CIDR
           and n.get("privateIpGoogleAccess") and n.get("stackType", "IPV4_ONLY") == "IPV4_ONLY"
           and n.get("description") == OWNER, ["--region=" + REGION])
    ensure("compute firewall-rules", FIREWALL, ["--network=" + NETWORK, "--direction=EGRESS", "--priority=0",
           "--action=DENY", "--rules=all", "--destination-ranges=0.0.0.0/0", "--target-tags=hutter-trial-offline",
           "--description=" + OWNER], lambda f: f["network"].endswith("/networks/" + NETWORK) and f["direction"] == "EGRESS"
           and f["priority"] == 0 and not f.get("disabled") and f["denied"] == [{"IPProtocol": "all"}]
           and f["targetTags"] == ["hutter-trial-offline"] and f["destinationRanges"] == ["0.0.0.0/0"] and f.get("description") == OWNER)


def email(name):
    return f"{name}@{PROJECT}.iam.gserviceaccount.com"


def member(name):
    return "serviceAccount:" + email(name)


def account(name):
    if REVIEW is not None:
        gc(["iam", "service-accounts", "create", name, "--display-name=" + OWNER + " " + name])
        return
    obj = gc(["iam", "service-accounts", "describe", email(name)], allow_missing=True, parse=True)
    if not obj:
        gc(["iam", "service-accounts", "create", name, "--display-name=" + OWNER + " " + name])
        obj = gc(["iam", "service-accounts", "describe", email(name)], parse=True)
    require(obj["email"] == email(name) and not obj.get("disabled") and obj.get("displayName") == OWNER + " " + name,
            "Unexpected service account " + name)


def role(name, permissions):
    ensure("iam roles", name, ["--stage=GA", "--title=" + name, "--permissions=" + ",".join(permissions)],
           lambda role: not role.get("deleted") and set(role["includedPermissions"]) == set(permissions))
    return f"projects/{PROJECT}/roles/{name}"


def bind(target, principal, role_name, title=None, expression=None, extra=()):
    condition = "--condition=None"
    if title:
        # gcloud's dictionary parser supports a custom delimiter. CEL arrays contain commas.
        condition = "--condition=^~^title=" + title + "~expression=" + expression
    conditions = [] if target[:2] == ["run", "jobs"] else [condition]
    gc([*target, "--member=" + member(principal), "--role=" + role_name, *conditions, *extra])


def scope_names(names):
    return " || ".join("resource.name == " + json.dumps(name) for name in names)


def project_binding(name, title, expression):
    bind(["projects", "add-iam-policy-binding", PROJECT], CONTROL, name, title, expression)


def logging():
    ensure("logging buckets", LOG_BUCKET, ["--retention-days=30", "--description=" + OWNER],
           lambda b: b.get("description") == OWNER and b.get("lifecycleState", "ACTIVE") == "ACTIVE"
           and int(b["retentionDays"]) == 30, ["--location=" + REGION])
    dest = f"logging.googleapis.com/projects/{PROJECT}/locations/{REGION}/buckets/{LOG_BUCKET}"
    selector = (f'log_id("serialconsole.googleapis.com/serial_port_1_output") AND resource.type="gce_instance" '
                f'AND resource.labels.zone="{ZONE}" AND '
                '(labels."compute.googleapis.com/resource_name"="hutter-trial-01-prep" OR '
                'labels."compute.googleapis.com/resource_name"="hutter-trial-01-run")')
    ensure("logging sinks", SINK, [dest, "--log-filter=" + selector, "--description=" + OWNER],
           lambda s: s["destination"] == dest and s["filter"] == selector and not s.get("disabled") and s.get("description") == OWNER)
    project_binding("roles/logging.viewAccessor", "HutterSlotSerialView", f'resource.name == "{VIEW}"')


def iam():
    account(PREP)
    account(CONTROL)
    # Account and IAM role propagation can take a few minutes. All steps are safe to repeat.
    create = role("hutterWorkerCreateV1", ["compute.disks.create", "compute.instances.create"])
    parent = 'resource.type == "cloudresourcemanager.googleapis.com/Project"'
    zones = f"projects/{PROJECT}/zones/{ZONE}"
    vms = [zones + "/instances/" + n for n in VMS]
    disks = [zones + "/disks/" + n for n in DISKS]
    # Only creation can be authorized project-wide. It cannot modify, attach or read an existing VM or disk.
    project_binding(create, "HutterCreateSlotOrParent", "(" + parent + ") || (" + scope_names(vms + disks) + ")")
    existing = role("hutterWorkerExistingV1", [
        "compute.instances.get", "compute.instances.attachDisk", "compute.instances.detachDisk", "compute.instances.setLabels",
        "compute.instances.setMetadata", "compute.instances.setServiceAccount", "compute.instances.setTags",
        "compute.disks.get", "compute.disks.use", "compute.disks.setLabels"])
    # Some insert field permissions are checked on the parent. Updates to existing supported Compute resources
    # are checked on the resource and must match its complete name.
    project_binding(existing, "HutterTwoVMsThreeDisks", scope_names(vms + disks))
    insert_fields = role("hutterWorkerInsertFieldsV1", ["compute.instances.setLabels", "compute.instances.setMetadata",
                       "compute.instances.setServiceAccount", "compute.instances.setTags", "compute.disks.setLabels"])
    project_binding(insert_fields, "HutterInsertOnParent", parent)
    use = role("hutterWorkerImageFirewallV1", ["compute.images.get", "compute.images.useReadOnly", "compute.firewalls.get"])
    base = "projects/" + PROJECT
    project_binding(use, "HutterFixedInfrastructure", scope_names([base + "/global/images/" + IMAGE, base + "/global/firewalls/" + FIREWALL]))
    # Subnets have resource-level IAM. They don't supply resource.name for a project-level CEL binding.
    subnet_role = role("hutterWorkerSubnetV1", ["compute.subnetworks.get", "compute.subnetworks.use"])
    gc(["compute", "networks", "subnets", "add-iam-policy-binding", SUBNET, "--region=" + REGION,
        "--member=" + member(CONTROL), "--role=" + subnet_role])
    bind(["iam", "service-accounts", "add-iam-policy-binding", email(PREP)], CONTROL, "roles/iam.serviceAccountUser")
    gets = role("hutterWorkerGetObjectV1", ["storage.objects.get"])
    creates = role("hutterWorkerCreateObjectV1", ["storage.objects.create"])
    bucket = ["storage", "buckets", "add-iam-policy-binding", "gs://" + BUCKET]
    bind(bucket, PREP, gets, "HutterWorkerStageInputs", f'resource.name == "{TICKET}" || resource.name.startsWith("{GCS}staging/v1/blobs/")')
    bind(bucket, CONTROL, gets, "HutterWorkerTicketAndLedger", f'resource.name == "{TICKET}" || resource.name.startsWith("{SLOT}")')
    bind(bucket, CONTROL, creates, "HutterWorkerCreateLedger", f'resource.name.startsWith("{SLOT}")')
    logging()


def spec(revision, image_id, runtime, tmp):
    root = Path(__file__).resolve().parents[2]
    require(re.fullmatch("[0-9a-f]{40}", revision), "Pass the reviewed full deployment commit as --revision")
    require(re.fullmatch(r"\S+@sha256:[0-9a-f]{64}", runtime), "Pass a digest-pinned Python runtime")
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args])
    require(git("show", revision + ":cloud/worker/deploy_controller.py") == Path(__file__).read_bytes(),
            "Deployment script differs from the requested commit")
    snapshot = tmp / "src"
    snapshot.mkdir()
    # Read only committed regular Python sources. Untracked or modified local files cannot enter the job.
    paths = git("ls-tree", "-r", "--name-only", revision, "research").decode().splitlines()
    paths = [p for p in paths if re.fullmatch(r"research/[a-z_][a-z0-9_]*\.py", p)]
    paths += [f"cloud/intake/{n}.py" for n in ("collector", "candidate", "prestage", "research_trial")]
    paths += ["cloud/worker/controller.py", "cloud/worker/controller_job.py"]
    for p in paths:
        data = git("show", revision + ":" + p)
        if not p.startswith("cloud/worker/"):
            require(data == git("show", BAKED_CODE + ":" + p), "Controller/worker sources differ for " + p)
        path = snapshot / p
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)
    hashes = {name: hashlib.sha256((snapshot / "research" / name).read_bytes()).hexdigest()
              for name in ("hutter_run.py", "hutter.py", "protocol.py")}
    computed = hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    require(computed == BAKED_RUNNER, "Packaged runner differs from the independently verified GCE worker")
    args = [PROJECT, BUCKET, email(CONTROL), email(PREP), IMAGE, image_id, "--image", runtime, "--subnet", SUBNET,
            "--firewall", FIREWALL, "--log-view", VIEW]
    body = subprocess.check_output([sys.executable, "-I", str(snapshot / "cloud/worker/controller_job.py"), *args])
    target = tmp / "job.json"
    doc = json.loads(body)
    # Use a valid user label (63-character limit) as reviewable provenance.
    doc["metadata"]["labels"] = {"hutter-source": revision, "hutter-owner": "research-controller-v1"}
    target.write_text(json.dumps(doc))
    return target


def deployed_runtime():
    for name in ("hutter-research-stage", "hutter-candidate-intake"):
        job = gc(["run", "jobs", "describe", name, "--region=us-east4"], allow_missing=True, parse=True)
        if job is None:
            continue
        # gcloud returns the v1-shaped spec, or the v2 shape for newer releases.
        v1 = (job.get("spec", {}).get("template", {}).get("spec", {})
              .get("template", {}).get("spec", {}).get("containers", []))
        v2 = job.get("template", {}).get("template", {}).get("containers", [])
        for c in (v1 or v2):
            if re.fullmatch(r"\S+@sha256:[0-9a-f]{64}", c["image"]):
                return c["image"]
    raise SystemExit("No digest-pinned Python runtime found on the us-east4 staging/intake jobs; supply --runtime-image")


def verify_execution():
    # A never-before-used identity can require several minutes for its bucket binding to propagate.
    for attempt in range(4):
        try:
            execution = gc(["run", "jobs", "execute", JOB, "--region=" + REGION, "--wait",
                            "--update-env-vars=HUTTER_READ_ONLY_PREFLIGHT=1", "--format=value(metadata.name)"])
            break
        except SystemExit:
            if attempt == 3:
                raise
            time.sleep(40)
    require(re.fullmatch(r"hutter-research-controller-[a-z0-9]+", execution), "Could not identify the completed execution: " + execution)
    selector = (f'resource.type="cloud_run_job" AND resource.labels.job_name="{JOB}" AND '
                f'labels."run.googleapis.com/execution_name"="{execution}" AND '
                '(jsonPayload.state:* OR textPayload:"lifetimeSlotCap")')
    for _ in range(30):
        rows = gc(["logging", "read", selector, "--freshness=1h", "--limit=10"], parse=True)
        for row in rows:
            result = row.get("jsonPayload")
            if result is None:
                try:
                    result = json.loads(row.get("textPayload", ""))
                except ValueError:
                    continue
            if isinstance(result, dict) and result.get("lifetimeSlotCap") == 1 and result.get("preflight") == "read-only" and result.get("state"):
                print(json.dumps({"verifiedExecution": execution, "actualControllerState": result["state"]}), flush=True)
                return
        time.sleep(5)
    raise SystemExit("Execution succeeded; controller state has not appeared in Cloud Logging for " + execution)


def previous_targets():
    job = gc(["run", "jobs", "describe", JOB, "--region=" + REGION], allow_missing=True, parse=True)
    if job is not None:
        labels = job.get("metadata", {}).get("labels", job.get("labels", {}))
        template = job.get("spec", {}).get("template", {}).get("spec", {}).get("template", {}).get("spec", {})
        v2 = job.get("template", {}).get("template", {})
        principal = template.get("serviceAccountName", v2.get("serviceAccount"))
        require(labels.get("hutter-owner") == "research-controller-v1"
                and re.fullmatch("[0-9a-f]{40}", labels.get("hutter-source", ""))
                and principal == email(CONTROL), "Existing Run Job has a different owner or runtime identity")
    scheduler = gc(["scheduler", "jobs", "describe", JOB, "--location=" + REGION], allow_missing=True, parse=True)
    uri = f"https://run.googleapis.com/v2/projects/{PROJECT}/locations/{REGION}/jobs/{JOB}:run"
    if scheduler is not None:
        require(scheduler.get("description") == OWNER and scheduler["httpTarget"].get("uri") == uri
                and scheduler["httpTarget"].get("httpMethod") == "POST"
                and scheduler["httpTarget"].get("oauthToken", {}).get("serviceAccountEmail") == email(TRIGGER),
                "Existing Scheduler job has a different owner, target or principal")
    return scheduler, uri


def deploy(args):
    require(args.revision and args.image_id, "deploy requires --revision and --image-id")
    old, uri = previous_targets()
    if old and old.get("state") == "PAUSED":
        print("Managed scheduler is paused. Deployment made no changes.")
        return
    runtime = args.runtime_image or deployed_runtime()
    frozen = gc(["compute", "images", "describe", IMAGE], parse=True)
    require(frozen["status"] == "READY" and str(frozen["id"]) == args.image_id and int(frozen["diskSizeGb"]) <= 24,
            "The expected image must be READY, fit the prep disk and match the independently confirmed ID")
    with tempfile.TemporaryDirectory() as tmp:
        path = spec(args.revision, args.image_id, runtime, Path(tmp))
        network()
        iam()
        gc(["run", "jobs", "replace", str(path), "--region=" + REGION])
        bind(["run", "jobs", "add-iam-policy-binding", JOB], TRIGGER, "roles/run.invoker", extra=["--region=" + REGION])
        verify_execution()
        where = ["--location=" + REGION]
        gc(["scheduler", "jobs", "update" if old else "create", "http", JOB, *where,
            "--description=" + OWNER, "--schedule=*/10 * * * *", "--time-zone=Etc/UTC", "--http-method=POST", "--uri=" + uri,
            "--oauth-service-account-email=" + email(TRIGGER)])
        print("Deployed", JOB, args.revision, "with numeric worker image", args.image_id)


def review(args):
    from shutil import copyfile
    global REVIEW
    require(args.revision and args.runtime_image and args.image_id and args.out,
            "plan requires --revision, --runtime-image, --image-id and a new --out directory")
    output = Path(args.out)
    output.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory() as tmp:
        path = spec(args.revision, args.image_id, args.runtime_image, Path(tmp))
        copyfile(path, output / "cloud-run-job.json")
    REVIEW = []
    try:
        network()
        iam()
        bind(["run", "jobs", "add-iam-policy-binding", JOB], TRIGGER, "roles/run.invoker", extra=["--region=" + REGION])
        report = {"project": PROJECT, "zone": ZONE, "image": IMAGE, "imageId": args.image_id, "bakedRevision": BAKED_CODE,
                  "runnerSha256": BAKED_RUNNER, "controllerRevision": args.revision, "lifetimeSlotCap": 1,
                  "scheduler": {"interval": "*/10 * * * *", "timeZone": "Etc/UTC", "principal": email(TRIGGER),
                                "uri": f"https://run.googleapis.com/v2/projects/{PROJECT}/locations/{REGION}/jobs/{JOB}:run"},
                  "createOrBindOnDeployment": REVIEW}
        (output / "infrastructure.json").write_text(json.dumps(report, indent=2) + "\n")
    finally:
        REVIEW = None
    print("Local review files:", output / "cloud-run-job.json", output / "infrastructure.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["plan", "network", "deploy"])
    parser.add_argument("--revision")
    parser.add_argument("--image-id")
    parser.add_argument("--runtime-image")
    parser.add_argument("--out", help="New local directory for plan results")
    args = parser.parse_args()
    if args.mode == "plan":
        review(args)
        return
    project = gc(["projects", "describe", PROJECT], parse=True)
    require(str(project["projectNumber"]) == NUMBER, "Unexpected GCP project number")
    if args.mode == "network":
        network()
        print("Verified isolated trial VPC, private subnet and tagged deny-all egress")
    else:
        deploy(args)


if __name__ == "__main__":
    main()
