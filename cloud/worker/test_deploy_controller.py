"""Offline checks of the deployer's one-slot IAM envelope, routing and immutable code packaging."""
import base64
import io
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import zipfile

from cloud.worker import deploy_controller as deploy


class DeploymentTests(TestCase):
    def test_runtime_grants_for_existing_resources_are_name_scoped(self):
        calls = []
        def role(name, permissions):
            calls.append(("role", name, permissions))
            return name
        with patch.object(deploy, "role", side_effect=role), patch.object(deploy, "account"), patch.object(deploy, "logging"), \
             patch.object(deploy, "gc", side_effect=lambda args: calls.append(("gc", *args))):
            deploy.iam()
        roles = {x[1]: set(x[2]) for x in calls if x[0] == "role"}
        self.assertEqual(roles["hutterWorkerCreateV1"], {"compute.instances.create", "compute.disks.create"})
        self.assertTrue(all(not item.endswith((".delete", ".list", ".setIamPolicy")) for group in roles.values() for item in group))
        bindings = [x for x in calls if x[0] == "gc"]
        for title, resource in [("HutterTwoVMsThreeDisks", "hutter-trial-01-run"),
                                ("HutterFixedInfrastructure", deploy.IMAGE), ("HutterWorkerCreateLedger", deploy.SLOT)]:
            condition, = [arg for row in bindings for arg in row if "title=" + title + "~" in arg]
            self.assertIn(resource, condition)
            self.assertNotIn("slots/02", condition)
            self.assertNotIn("cloudresourcemanager.googleapis.com/Project", condition)
        self.assertEqual(deploy.VMS, ["hutter-trial-01-prep", "hutter-trial-01-run"])
        self.assertEqual(len(deploy.DISKS), 3)
        self.assertEqual(roles["hutterWorkerSubnetV1"], {"compute.subnetworks.get", "compute.subnetworks.use"})
        subnet, = [row for row in bindings if "add-iam-policy-binding" in row and deploy.SUBNET in row]
        self.assertEqual(subnet[1:6], ("compute", "networks", "subnets", "add-iam-policy-binding", deploy.SUBNET))
        self.assertIn("--region=" + deploy.REGION, subnet)
        self.assertFalse(any(arg.startswith("--condition") for arg in subnet))
        self.assertFalse(any("compute.subnetworks.use" in perms for key, perms in roles.items() if key != "hutterWorkerSubnetV1"))

    def test_cloud_run_job_is_pinned_to_reviewed_git_objects(self):
        root = Path(deploy.__file__).resolve().parents[2]
        rev = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
        with tempfile.TemporaryDirectory() as tmp:
            spec = deploy.spec(rev, "12345", "python@sha256:" + "a" * 64, Path(tmp))
            job = json.loads(spec.read_text())
        self.assertEqual(job["metadata"]["labels"]["hutter-source"], rev)
        container = job["spec"]["template"]["spec"]["template"]["spec"]["containers"][0]
        env = {item["name"]: item["value"] for item in container["env"]}
        self.assertEqual(env["HUTTER_LOG_VIEW"], deploy.VIEW)
        self.assertEqual(env["HUTTER_FIREWALL"], deploy.FIREWALL)
        archive = base64.b64decode("".join(env[k] for k in sorted(env) if k.startswith("HUTTER_APP_")), validate=True)
        with zipfile.ZipFile(io.BytesIO(archive)) as files:
            self.assertEqual(files.read("cloud/worker/controller.py"), subprocess.check_output(
                ["git", "-C", str(root), "show", rev + ":cloud/worker/controller.py"]))
            self.assertNotIn("cloud/worker/deploy_controller.py", files.namelist())

    def test_network_and_serial_sink_reject_other_projects_and_vms(self):
        class Checked(Exception):
            pass
        def network_check(group, name, create_args, check, where=()):
            if group == "compute firewall-rules":
                firewall = dict(network="/networks/" + deploy.NETWORK, direction="EGRESS", priority=0,
                                denied=[{"IPProtocol": "all"}], targetTags=["hutter-trial-offline"],
                                destinationRanges=["0.0.0.0/0"], description=deploy.OWNER)
                self.assertTrue(check(firewall))
                self.assertFalse(check(dict(firewall, network="/networks/default")))
                raise Checked
        with patch.object(deploy, "ensure", side_effect=network_check), self.assertRaises(Checked):
            deploy.network()
        with patch.object(deploy, "ensure") as ensure, patch.object(deploy, "project_binding") as grant:
            deploy.logging()
        sink_filter = ensure.call_args.args[2][1]
        for vm in deploy.VMS:
            self.assertIn('="' + vm + '"', sink_filter)
        self.assertIn('log_id("serialconsole.googleapis.com/serial_port_1_output")', sink_filter)
        self.assertEqual(grant.call_args.args, ("roles/logging.viewAccessor", "HutterSlotSerialView", f'resource.name == "{deploy.VIEW}"'))

    def test_existing_targets_and_paused_schedule(self):
        bad = {"metadata": {"labels": {"hutter-owner": "someone-else"}}}
        with patch.object(deploy, "gc", return_value=bad), self.assertRaisesRegex(SystemExit, "different owner"):
            deploy.previous_targets()
        job = {"metadata": {"labels": {"hutter-owner": "research-controller-v1", "hutter-source": "a" * 40}},
               "spec": {"template": {"spec": {"template": {"spec": {"serviceAccountName": deploy.email(deploy.CONTROL)}}}}}}
        uri = f"https://run.googleapis.com/v2/projects/{deploy.PROJECT}/locations/{deploy.REGION}/jobs/{deploy.JOB}:run"
        scheduler = {"description": deploy.OWNER, "state": "PAUSED", "httpTarget": {
            "uri": uri, "httpMethod": "POST", "oauthToken": {"serviceAccountEmail": deploy.email(deploy.TRIGGER)}}}
        with patch.object(deploy, "gc", side_effect=[job, scheduler]) as calls:
            deploy.deploy(SimpleNamespace(revision="a"*40, image_id="123"))
        self.assertEqual(calls.call_count, 2)
        self.assertTrue(all("describe" in c.args[0] for c in calls.call_args_list))
        with patch.object(deploy, "gc", side_effect=[job, dict(scheduler, description="other")]), self.assertRaisesRegex(SystemExit, "Scheduler"):
            deploy.previous_targets()

    def test_full_offline_plan_and_digest(self):
        root = Path(deploy.__file__).resolve().parents[2]
        rev = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "review"
            args = SimpleNamespace(revision=rev, image_id="123", runtime_image="python@sha256:"+"b"*64, out=out)
            deploy.review(args)
            report = json.loads((out / "infrastructure.json").read_text())
            self.assertEqual(report["runnerSha256"], deploy.BAKED_RUNNER)
            self.assertEqual(report["lifetimeSlotCap"], 1)
            self.assertTrue((out / "cloud-run-job.json").is_file())
            self.assertTrue(any("hutterWorkerCreateV1" in " ".join(cmd) for cmd in report["createOrBindOnDeployment"]))
            self.assertTrue(all(cmd[0] == "gcloud" for cmd in report["createOrBindOnDeployment"]))

    def test_describe_recognizes_only_matching_gcloud_missing_errors(self):
        role = "hutterWorkerCreateV1"
        suffix = " This command is authenticated as operator@example.test which is the active account specified by the [core/account] property."
        probes = [
            (["run", "jobs", "describe", deploy.JOB, "--region=" + deploy.REGION],
             f"Cannot find job [{deploy.JOB}]."),
            (["scheduler", "jobs", "describe", deploy.JOB, "--location=" + deploy.REGION], "NOT_FOUND: Job not found."),
            (["iam", "service-accounts", "describe", deploy.email(deploy.CONTROL)], "NOT_FOUND: Unknown service account."),
            (["iam", "roles", "describe", role], f"NOT_FOUND: The role named projects/{deploy.PROJECT}/roles/{role} was not found."),
            (["logging", "buckets", "describe", deploy.LOG_BUCKET, "--location=" + deploy.REGION],
             f"NOT_FOUND: Bucket `{deploy.LOG_BUCKET}` in location `{deploy.REGION}` does not exist."),
            (["logging", "sinks", "describe", deploy.SINK], f"NOT_FOUND: projects/{deploy.PROJECT}/sinks/{deploy.SINK} does not exist."),
            (["compute", "networks", "describe", deploy.NETWORK],
             f"Could not fetch resource:\n - The resource 'projects/{deploy.PROJECT}/global/networks/{deploy.NETWORK}' was not found"),
        ]
        for args, message in probes:
            with self.subTest(args=args):
                prefix = "ERROR: (gcloud." + ".".join(args[:args.index("describe") + 1]) + ") "
                for tail in ("", suffix, suffix[:-1]):
                    response = subprocess.CompletedProcess([], 1, "", prefix + message + tail)
                    with patch.object(subprocess, "run", return_value=response):
                        self.assertIsNone(deploy.gc(args, allow_missing=True, parse=True))
                self.assertFalse(deploy.missing_resource(args, prefix + "PERMISSION_DENIED: " + message))
                self.assertFalse(deploy.missing_resource(args, "ERROR: (gcloud.other.describe) " + message))
                self.assertFalse(deploy.missing_resource(args, prefix + message + " Extra diagnostic."))

    def test_permission_or_wrong_resource_does_not_become_create_authority(self):
        args = ["run", "jobs", "describe", deploy.JOB, "--region=" + deploy.REGION]
        prefix = "ERROR: (gcloud.run.jobs.describe) "
        for message in ("Cannot find job [unrelated].", "NOT_FOUND: Project not found.",
                        "PERMISSION_DENIED: Resource does not exist or permission was denied."):
            with self.subTest(message=message), patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", prefix + message)) as run:
                with self.assertRaises(SystemExit):
                    deploy.gc(args, allow_missing=True, parse=True)
                run.assert_called_once()
        self.assertFalse(deploy.missing_resource([*args[:-1], "--region=us-west1"], prefix + f"Cannot find job [{deploy.JOB}]."))
