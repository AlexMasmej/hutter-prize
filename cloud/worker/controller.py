"""Reconcile one lifetime preliminary research slot. The controller never receives candidate executable bytes."""
import base64
import json
import os
import re
import uuid
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request

from cloud.intake import candidate, prestage, research_trial
from research import hutter_baseline, hutter_run
from research.protocol import canonical, digest, exact_keys, require

ZONE = "us-east1-b"
REGION = "us-east1"
NAME = "hutter-trial-01"
DATA = NAME + "-data"
QUEUE = prestage.QUEUE + "slots/01/ready.json"
PREFIX = "workers/v1/slots/01/"
HEX = r"[0-9a-f]{64}"
START = "#!/bin/sh\nexec /opt/hutter/app/cloud/worker/guest.sh\n"
LIMITS = {"prepare": (24, 3600), "measure": (100, 96 * 3600)}
NAMES = {"prepare": NAME + "-prep", "measure": NAME + "-run"}


def labels(sha, role):
    # GCE label values have a 63-character limit.
    return {"hutter-owner": "research-worker-v1", "hutter-slot": "s01", "hutter-role": role,
            "hutter-ticket-a": sha[:32], "hutter-ticket-b": sha[32:]}


class Compute:
    def __init__(self, store, project, image, image_id, prep_account, subnet, firewall="hutter-trial-offline-egress", log_view=None):
        require(re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project), "Invalid project ID")
        for name in (subnet, image, firewall):
            require(re.fullmatch(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?", name), "Invalid Compute resource name")
        require(re.fullmatch(r"[1-9][0-9]{0,19}", image_id), "Use the numeric baked image ID")
        require(re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]@" + re.escape(project) + r"\.iam\.gserviceaccount\.com", prep_account),
                "Expected the dedicated prep service account from this project")
        self.store, self.project, self.image_id = store, project, image_id
        self.prep_account, self.subnet = prep_account, subnet
        self.firewall = firewall
        require(log_view is None or re.fullmatch(r"projects/" + re.escape(project) + r"/locations/[a-z0-9-]+/buckets/[a-z0-9_-]+/views/_AllLogs", log_view), "Invalid project log view")
        self.log_resource = log_view or "projects/" + project
        self.root = f"https://compute.googleapis.com/compute/v1/projects/{project}"
        self.zone = f"{self.root}/zones/{ZONE}"
        self.image = f"{self.root}/global/images/{image}"

    def api(self, url, body=None, *, missing=False, request_id=None):
        if request_id:
            url += ("&" if "?" in url else "?") + urlencode({"requestId": str(uuid.uuid5(uuid.NAMESPACE_URL, request_id))})
        req = Request(url, data=canonical(body) if body is not None else None,
                      headers={**self.store.auth, "Content-Type": "application/json"})
        try:
            with self.store.opener.open(req, timeout=40) as response:
                return json.load(response)
        except HTTPError as exc:
            if missing and exc.code == 404:
                exc.close()
                return None
            raise

    def get(self, kind, name):
        return self.api(f"{self.zone}/{kind}/{name}", missing=True)

    def insert(self, kind, body, sha):
        url = f"{self.zone}/{kind}"
        return self.api(url, body, request_id=f"{url}/{body['name']}:{sha}")

    def checked_image(self):
        img = self.api(self.image)
        require(img["id"] == self.image_id and img["status"] == "READY" and int(img["diskSizeGb"]) <= LIMITS["prepare"][0],
                "Pinned worker image unavailable, replaced, or larger than prep boot disk")

    def checked_network(self, role):
        subnet = self.api(f"{self.root}/regions/{REGION}/subnetworks/{self.subnet}")
        # No IPv6, NAT or route can bypass this per-tag IPv4 deny at the VPC level.
        require(subnet.get("stackType", "IPV4_ONLY") == "IPV4_ONLY", "Use an IPv4-only subnet")
        if role == "prepare":
            require(subnet.get("privateIpGoogleAccess") is True, "Private Google Access is required for staging")
        else:
            rule = self.api(self.root + "/global/firewalls/" + self.firewall)
            require(rule["network"] == subnet["network"] and rule["direction"] == "EGRESS" and rule["priority"] == 0
                    and not rule.get("disabled") and not rule.get("allowed")
                    and "hutter-trial-offline" in rule.get("targetTags", [])
                    and "0.0.0.0/0" in rule.get("destinationRanges", [])
                    and any(entry == {"IPProtocol": "all"} for entry in rule.get("denied", [])),
                    "Missing offline measurement firewall rule")

    def disk_body(self, sha):
        return {"name": DATA, "sizeGb": "10", "provisionedIops": "3000", "provisionedThroughput": "140",
                "type": f"{self.zone}/diskTypes/hyperdisk-balanced", "labels": labels(sha, "data")}

    def vm_body(self, role, sha, stage=None):
        prep = role == "prepare"
        name = NAMES[role]
        size, seconds = LIMITS[role]
        metadata = {"hutter-role": role, "hutter-slot": "01", "hutter-ticket-sha": sha, "hutter-bucket": self.store.bucket,
                    "startup-script": START, "serial-port-logging-enable": "true", "serial-port-enable": "false",
                    "block-project-ssh-keys": "true", "enable-oslogin": "true"}
        if stage:
            metadata["hutter-stage-sha"] = stage
        nic = {"subnetwork": f"{self.root}/regions/{REGION}/subnetworks/{self.subnet}", "nicType": "GVNIC"}
        # Staging uses Private Google Access. Neither VM has an external address.
        return {"name": name, "machineType": f"{self.zone}/machineTypes/n4d-highmem-2",
                "labels": labels(sha, role), "networkInterfaces": [nic],
                "tags": {"items": [] if prep else ["hutter-trial-offline"]},
                "metadata": {"items": [{"key": k, "value": v} for k, v in metadata.items()]},
                "serviceAccounts": ([{"email": self.prep_account, "scopes": ["https://www.googleapis.com/auth/devstorage.read_only"]}] if prep else []),
                "scheduling": {"automaticRestart": False, "onHostMaintenance": "TERMINATE", "maxRunDuration": {"seconds": str(seconds)},
                               "instanceTerminationAction": "STOP", "provisioningModel": "STANDARD"},
                "disks": [{"interface": "NVME", "boot": True, "type": "PERSISTENT", "autoDelete": False,
                           "initializeParams": {"sourceImage": self.image, "diskName": name + "-boot", "diskSizeGb": str(size),
                                                "diskType": f"{self.zone}/diskTypes/hyperdisk-balanced", "provisionedIops": "3000",
                                                "provisionedThroughput": "140", "labels": labels(sha, role)}},
                          {"deviceName": "job-data", "interface": "NVME", "type": "PERSISTENT", "mode": "READ_WRITE",
                           "source": f"{self.zone}/disks/{DATA}", "autoDelete": False}]}

    def verify_stopped_vm(self, vm, role, sha, stage):
        meta = {i["key"]: i["value"] for i in vm["metadata"]["items"]}
        require(meta.get("hutter-role") == role and meta.get("hutter-slot") == "01" and meta.get("hutter-ticket-sha") == sha
                and meta.get("hutter-stage-sha") == stage and meta.get("startup-script") == START, "Unexpected stopped VM metadata")
        boot = self.get("disks", NAMES[role] + "-boot")
        require(boot and boot.get("sourceImageId") == self.image_id, "VM did not boot the pinned image")
        bind(boot, sha, role)
        require(vm["machineType"].endswith("/machineTypes/n4d-highmem-2")
                and all(not n.get("accessConfigs") and not n.get("ipv6AccessConfigs") for n in vm["networkInterfaces"]),
                "Unexpected worker shape or public address")
        if role == "measure":
            require(not vm.get("serviceAccounts") and "hutter-trial-offline" in vm["tags"]["items"],
                    "Measurement VM has credentials or lacks isolation")

    def detach(self, sha):
        name = NAMES["prepare"]
        url = f"{self.zone}/instances/{name}/detachDisk?deviceName=job-data"
        self.api(url, {}, request_id=f"{url}:{sha}")

    def markers(self, vm):
        instance_id = vm["id"]
        require(re.fullmatch(r"[1-9][0-9]{0,19}", instance_id), "Unexpected GCE instance ID")
        request = {"resourceNames": [self.log_resource], "orderBy": "timestamp desc", "pageSize": 100,
                   "filter": (f'resource.type="gce_instance" AND resource.labels.zone="{ZONE}" AND resource.labels.instance_id="{instance_id}" '
                              'AND log_id("serialconsole.googleapis.com/serial_port_1_output") '
                              'AND ("HUTTER_STAGE_READY" OR "HUTTER_TRIAL_RESULT" OR "HUTTER_TRIAL_FAILED")')}
        lines = set()
        for _ in range(8):
            data = self.api("https://logging.googleapis.com/v2/entries:list", request)
            for row in data.get("entries", []):
                payload = row.get("textPayload", row.get("jsonPayload", {}).get("message", ""))
                # Provider entries can preserve CR/LF as two literal characters instead of line delimiters.
                payload = payload.replace(r"\r\n", "\n").replace(r"\n", "\n").replace(r"\r", "\n")
                lines.update(s.strip() for s in payload.splitlines() if s.strip().startswith("HUTTER_"))
            if not data.get("nextPageToken"):
                return lines
            request["pageToken"] = data["nextPageToken"]
        raise ValueError("Excessive serial marker entries")


def bind(resource, sha, role):
    require(all(resource.get("labels", {}).get(key) == val for key, val in labels(sha, role).items()),
            "Existing Compute resource has a different identity")


def result_score(ticket, sha, stage, encoded):
    require(len(encoded) <= 24000, "Oversized serial score")
    raw = base64.b64decode(encoded, validate=True)
    out = json.loads(raw)
    require(raw == canonical(out), "Expected canonical score JSON")
    exact_keys(out, {"protocol", "submissionId", "referenceId", "stageSha256", "runnerSha256", "environmentSha256", "sourceSha256",
                     "eligibleForPrize", "geekbench5SingleCore", "researchWallSeconds", "measurement", "totalBytes", "bytesBelowReference"}, "score")
    sub = candidate.received_submission(ticket["receipt"])
    ref, runner = hutter_baseline.reference(), hutter_run.runner_digest()
    source_sha = next(i["sha256"] for i in ticket["files"] if i["name"] == "source.tar.gz")
    stamp = {"domain": research_trial.DOMAIN, "receipt": digest(ticket["receipt"]), "reference": digest(ref),
             "environment": out["environmentSha256"], "runner": runner}
    require(re.fullmatch(HEX, out["environmentSha256"]) and digest(ticket) == sha
            and digest({"inputs": stamp, "sourceSha256": source_sha}) == stage == out["stageSha256"]
            and out["sourceSha256"] == source_sha and out["runnerSha256"] == runner and out["referenceId"] == sub["parent_id"] == digest(ref)
            and out["submissionId"] == digest(sub) and out["eligibleForPrize"] is False and out["protocol"] == research_trial.DOMAIN,
            "Score differs from trusted ticket, runner or prepared stage")
    env = {"dataset_sha256": hutter_baseline.CORPUS_SHA256}
    wall, gb = out["researchWallSeconds"], out["geekbench5SingleCore"]
    if gb is None:
        require(type(wall) is int and 1 <= wall <= 6 * 86400, "Invalid research wall limit")
        env["research_wall_seconds"] = wall
    else:
        require(wall is None and type(gb) is int and 1 <= gb <= 100_000, "Invalid Geekbench score")
        env["geekbench5_single_core"] = gb
    total = research_trial.trial_total(sub, env, out["measurement"])
    require(type(out["totalBytes"]) is int and type(out["bytesBelowReference"]) is int
            and total == out["totalBytes"] and ref["value"] - total == out["bytesBelowReference"], "Score arithmetic mismatch")
    return out


def preflight(store, cloud):
    """Check actual read-side IAM from the deployed identity without allocating or starting resources."""
    ticket = store.get(QUEUE)
    store.get(PREFIX + "outcome.json")
    cloud.checked_image()
    cloud.checked_network("prepare")
    cloud.checked_network("measure")
    cloud.get("disks", DATA)
    for name in NAMES.values():
        cloud.get("instances", name)
        cloud.get("disks", name + "-boot")
    cloud.api("https://logging.googleapis.com/v2/entries:list", {
        "resourceNames": [cloud.log_resource], "pageSize": 1,
        "filter": 'resource.type="gce_instance" AND log_id("serialconsole.googleapis.com/serial_port_1_output")'})
    return {"state": "idle" if ticket is None else "queued", "preflight": "read-only", "lifetimeSlotCap": 1}


def tick(store, cloud, check_live=prestage.check_live, now=None):
    ticket = store.get(QUEUE)
    if ticket is None:
        return "idle"
    sha = digest(ticket)
    require(ticket["schema"] == prestage.SCHEMA and ticket["eligibleForPrize"] is False
            and candidate.received_submission(ticket["receipt"])["parent_id"] == digest(hutter_baseline.reference()), "Invalid queue ticket")

    def save(key, value):
        if not store.put_json(PREFIX + key, value):
            require(store.get(PREFIX + key) == value, "Conflicting immutable controller state")

    def terminal(reason, **extra):
        save("outcome.json", {"ticketSha256": sha, "eligibleForPrize": False, "status": reason, **extra})
        return reason

    complete = store.get(PREFIX + "outcome.json")
    if complete:
        require(complete["ticketSha256"] == sha, "Lifetime slot already used")
        return complete["status"]
    stage_state = store.get(PREFIX + "prepared.json")
    if stage_state:
        require(stage_state["ticketSha256"] == sha and re.fullmatch(HEX, stage_state["stageSha256"]), "Incorrect prepared ticket")
    cloud.checked_image()
    disk = cloud.get("disks", DATA)
    if not disk:
        require(stage_state is None, "Prepared candidate disk disappeared")
        cloud.insert("disks", cloud.disk_body(sha), sha)
        return "creating-data-disk"
    bind(disk, sha, "data")
    if disk["status"] != "READY":
        return "waiting-for-data-disk"
    if stage_state:
        prep = cloud.get("instances", NAMES["prepare"])
        require(prep and prep["id"] == stage_state["instanceId"], "Trusted preparation VM identity changed")
        bind(prep, sha, "prepare")
        require(prep["status"] == "TERMINATED", "Preparation VM restarted after staging")
        if any(d.get("deviceName") == "job-data" for d in prep["disks"]):
            cloud.detach(sha)
            return "detaching-data-disk"
    role = "measure" if stage_state else "prepare"
    stage = stage_state["stageSha256"] if stage_state else None
    name = NAMES[role]
    vm = cloud.get("instances", name)
    if not vm:
        require(not cloud.get("disks", name + "-boot"), "A previous boot disk exists; automatic replacement is disabled")
        require(not disk.get("users"), "Data disk already attached")
        cloud.checked_network(role)
        try:
            check_live(ticket)
        except ValueError as exc:
            if str(exc) not in ("Queued PR is no longer current", "Queued manifest no longer matches its live PR"):
                raise
            return terminal("superseded")
        except HTTPError as exc:
            if exc.code not in (404, 410):
                raise
            exc.close()
            return terminal("superseded")
        # The immutable launch window plus requestId handles concurrent ticks and lost API responses.
        # An externally deleted instance cannot be recreated hours or days later.
        launch_key = PREFIX + role + "-launch.json"
        launch = store.get(launch_key)
        clock = now or datetime.now(timezone.utc)
        if not launch:
            store.put_json(launch_key, {"ticketSha256": sha, "created": clock.isoformat()})
            launch = store.get(launch_key)
        require(launch and launch["ticketSha256"] == sha, "Launch claim differs from queued ticket")
        require((clock - datetime.fromisoformat(launch["created"])).total_seconds() < 900, "Launch window expired; inspect Compute operations")
        cloud.insert("instances", cloud.vm_body(role, sha, stage), sha)
        return "creating-" + role
    bind(vm, sha, role)
    if vm["status"] != "TERMINATED":
        return "waiting-for-" + role
    cloud.verify_stopped_vm(vm, role, sha, stage)
    lines = cloud.markers(vm)
    failure = {m[1] for line in lines if (m := re.fullmatch(rf"HUTTER_TRIAL_FAILED {sha} {role} ([0-9]{{1,3}})", line))}
    successes = {m[1] for line in lines if (m := re.fullmatch(rf"HUTTER_STAGE_READY {sha} ({HEX})" if role == "prepare" else
                                                            rf"HUTTER_TRIAL_RESULT {sha} {stage} ([A-Za-z0-9+/=]+)", line))}
    require(len(failure) + len(successes) <= 1, "Conflicting provider serial evidence")
    if failure:
        return terminal("guest-failed", role=role, returnCode=int(failure.pop()), instanceId=vm["id"])
    if successes:
        result = successes.pop()
        if role == "prepare":
            save("prepared.json", {"ticketSha256": sha, "stageSha256": result, "instanceId": vm["id"]})
            return "prepared"
        return terminal("measured", stageSha256=stage, instanceId=vm["id"], score=result_score(ticket, sha, stage, result))
    stopped = datetime.fromisoformat(vm["lastStopTimestamp"].replace("Z", "+00:00"))
    if ((now or datetime.now(timezone.utc)) - stopped).total_seconds() > 1800:
        return terminal("stopped-without-marker", role=role, instanceId=vm["id"])
    return "waiting-for-serial-logs"


if __name__ == "__main__":
    env = os.environ
    store = prestage.Store(env["HUTTER_INTAKE_BUCKET"])
    cloud = Compute(store, env["HUTTER_PROJECT"], env["HUTTER_IMAGE"], env["HUTTER_IMAGE_ID"], env["HUTTER_PREP_SA"], env["HUTTER_SUBNET"],
                    env.get("HUTTER_FIREWALL", "hutter-trial-offline-egress"), env.get("HUTTER_LOG_VIEW"))
    if env.get("HUTTER_READ_ONLY_PREFLIGHT") == "1":
        print(json.dumps(preflight(store, cloud)))
    else:
        print(json.dumps({"state": tick(store, cloud), "lifetimeSlotCap": 1}))
