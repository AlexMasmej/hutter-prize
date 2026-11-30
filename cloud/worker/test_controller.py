import base64
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import Mock

from cloud.intake import collector, prestage
from cloud.intake.test_collector import Api, HEAD, blob, manifest, pr
from cloud.intake.test_prestage import Memory
from cloud.worker import controller as c
from cloud.worker.controller_job import job
from research import hutter, hutter_baseline
from research.protocol import canonical, digest


class ControllerTests(TestCase):
    def setUp(self):
        sub = manifest()
        ref = hutter_baseline.reference()
        sub["parent_id"] = digest(ref)
        api = Api()
        api.items[HEAD] = blob(canonical(sub))
        self.row = collector.receipt(pr(), api)
        self.store = Memory()
        self.store.bucket = "test-bucket"
        self.ticket = {"schema": prestage.SCHEMA, "receipt": self.row, "eligibleForPrize": False,
                       "files": [{"name": "source.tar.gz", "sha256": "7" * 64}]}
        self.sha = digest(self.ticket)
        self.params = ("example-project", "frozen-image", "12345", "hutter-prep@example-project.iam.gserviceaccount.com", "default")
        self.cloud = c.Compute(self.store, *self.params)
        self.resources = {}
        self.cloud.get = lambda kind, name: self.resources.get((kind, name))
        self.cloud.insert = Mock()
        self.cloud.detach = Mock()
        self.cloud.markers = Mock()
        self.cloud.verify_stopped_vm = Mock()
        self.cloud.checked_image = Mock()
        self.cloud.checked_network = Mock()
        self.live = Mock()
        self.clock = datetime.now(timezone.utc)

    def tick(self):
        return c.tick(self.store, self.cloud, self.live, self.clock)

    def queued(self):
        self.store.data[c.QUEUE] = self.ticket
        self.resources["disks", c.DATA] = {"labels": c.labels(self.sha, "data"), "status": "READY"}

    def stopped(self, role):
        vm = {"id": "123" if role == "prepare" else "987", "status": "TERMINATED", "labels": c.labels(self.sha, role),
              "disks": [], "lastStopTimestamp": self.clock.isoformat()}
        self.resources["instances", c.NAMES[role]] = vm
        return vm

    def test_idempotent_immutable_slot_and_credential_boundary(self):
        self.assertEqual(self.tick(), "idle")
        self.cloud.checked_image.assert_not_called()
        self.queued()
        self.assertEqual(self.tick(), "creating-prepare")
        self.assertEqual(self.tick(), "creating-prepare")
        prep = self.cloud.insert.call_args.args[1]
        self.assertEqual(prep["serviceAccounts"][0]["scopes"], ["https://www.googleapis.com/auth/devstorage.read_only"])
        vm = self.stopped("prepare")
        vm["disks"].append({"deviceName": "job-data"})
        self.cloud.markers.return_value = [f"HUTTER_STAGE_READY {self.sha} {'7'*64}"]
        self.assertEqual(self.tick(), "prepared")
        self.assertEqual(self.tick(), "detaching-data-disk")
        self.assertEqual(self.live.call_count, 2)
        self.live.reset_mock()
        vm["disks"] = []
        self.assertEqual(self.tick(), "creating-measure")
        self.live.assert_called_once_with(self.ticket)
        worker = self.cloud.insert.call_args.args[1]
        self.assertEqual(worker["serviceAccounts"], [])
        self.assertFalse(worker["networkInterfaces"][0].get("accessConfigs"))
        self.assertEqual(worker["tags"]["items"], ["hutter-trial-offline"])
        self.assertEqual(worker["disks"][1]["interface"], "NVME")
        self.assertFalse(worker["scheduling"]["automaticRestart"])
        self.assertEqual(worker["scheduling"]["maxRunDuration"]["seconds"], str(96*3600))
        self.stopped("measure")
        self.cloud.markers.return_value = [f"HUTTER_TRIAL_FAILED {self.sha} measure 4"]
        self.assertEqual(self.tick(), "guest-failed")
        self.assertEqual(self.tick(), "guest-failed")
        self.assertEqual(self.store.data[c.PREFIX + "outcome.json"]["returnCode"], 4)

    def test_closed_pr_unrelated_resource_and_orphan_fail_closed(self):
        self.queued()
        self.resources["disks", c.DATA]["labels"] = c.labels("1"*64, "data")
        with self.assertRaisesRegex(ValueError, "different identity"):
            self.tick()
        self.queued()
        self.resources["disks", c.NAMES["prepare"]+"-boot"] = {"id": "1"}
        with self.assertRaisesRegex(ValueError, "replacement"):
            self.tick()
        self.stopped("prepare")
        self.store.data[c.PREFIX + "prepared.json"] = {"ticketSha256": self.sha, "stageSha256": "7"*64, "instanceId": "123"}
        self.live.side_effect = ValueError("Queued PR is no longer current")
        self.assertEqual(self.tick(), "superseded")
        self.cloud.insert.assert_not_called()

    def test_log_grace_and_conflicting_markers(self):
        self.queued()
        self.stopped("prepare")
        self.cloud.markers.return_value = []
        self.assertEqual(self.tick(), "waiting-for-serial-logs")
        self.cloud.markers.return_value = [f"HUTTER_STAGE_READY {self.sha} {'a'*64}", f"HUTTER_TRIAL_FAILED {self.sha} prepare 3"]
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            self.tick()
        self.cloud.markers.return_value = []
        self.clock += timedelta(hours=1)
        self.assertEqual(self.tick(), "stopped-without-marker")

    def test_result_round_trip_and_arithmetic(self):
        ref = hutter_baseline.reference()
        envsha = "4" * 64
        runner = c.hutter_run.runner_digest()
        source = self.ticket["files"][0]["sha256"]
        stage = digest({"inputs": {"domain": c.research_trial.DOMAIN, "receipt": digest(self.row),
                                   "reference": digest(ref), "environment": envsha, "runner": runner}, "sourceSha256": source})
        recipe = self.row["submission"]["recipe"]
        m = {"archive_bytes": 222, "compressor_bytes": 333, "decompressor_bytes": 0,
             **{k: recipe[k] for k in ("archive_sha256", "compressor_sha256", "decompressor_sha256")},
             "input_bytes": hutter.CORPUS_SIZE, "output_bytes": hutter.CORPUS_SIZE, "input_sha1": hutter.CORPUS_SHA1,
             "input_sha256": hutter_baseline.CORPUS_SHA256, "output_sha256": hutter_baseline.CORPUS_SHA256,
             "byte_identical": True, "compress_seconds": 1, "decompress_seconds": 2,
             "compression_log_sha256": "1"*64, "decompression_log_sha256": "2"*64}
        score = {"protocol": c.research_trial.DOMAIN, "submissionId": self.row["submissionId"], "referenceId": digest(ref),
                 "stageSha256": stage, "runnerSha256": runner, "environmentSha256": envsha, "sourceSha256": source,
                 "eligibleForPrize": False, "geekbench5SingleCore": None, "researchWallSeconds": 1800,
                 "measurement": m, "totalBytes": 555, "bytesBelowReference": ref["value"] - 555}
        encode = lambda doc: base64.b64encode(canonical(doc)).decode()
        self.assertEqual(c.result_score(self.ticket, self.sha, stage, encode(score)), score)
        with self.assertRaisesRegex(ValueError, "arithmetic"):
            c.result_score(self.ticket, self.sha, stage, encode(dict(score, totalBytes=1)))
        with self.assertRaisesRegex(ValueError, "prepared stage"):
            c.result_score(self.ticket, self.sha, "0"*64, encode(score))

    def test_first_execution_validates_read_only_access(self):
        cloud = Mock()
        cloud.log_resource = "projects/example/locations/us-east1/buckets/hutter-trial-serial/views/_AllLogs"
        self.assertEqual(c.preflight(self.store, cloud), {"state": "idle", "preflight": "read-only", "lifetimeSlotCap": 1})
        cloud.checked_image.assert_called_once()
        self.assertEqual([call.args[0] for call in cloud.checked_network.call_args_list], ["prepare", "measure"])
        self.assertEqual(cloud.get.call_count, 5)
        self.assertEqual(cloud.api.call_args.args[1]["resourceNames"], [cloud.log_resource])
        cloud.insert.assert_not_called()
        cloud.detach.assert_not_called()

    def test_provider_serial_log_line_endings_and_restricted_view(self):
        cloud = c.Compute(self.store, *self.params, firewall="hutter-trial-isolated-egress",
                          log_view="projects/example-project/locations/us-east1/buckets/hutter-trial-serial/views/_AllLogs")
        ready = "HUTTER_STAGE_READY " + "a" * 64 + " " + "b" * 64
        failed = "HUTTER_TRIAL_FAILED " + "a" * 64 + " prepare 2"
        cloud.api = Mock(return_value={"entries": [
            {"textPayload": r"boot\r\n" + ready + r"\n" + failed + r"\r\nshutdown"},
            {"textPayload": "other\r\n" + ready + "\r\n"}]})
        self.assertEqual(cloud.markers({"id": "765"}), {ready, failed})
        self.assertEqual(cloud.api.call_args.args[1]["resourceNames"], [cloud.log_resource])
        disk = cloud.disk_body(self.sha)
        self.assertEqual((disk["sizeGb"], disk["provisionedIops"], disk["provisionedThroughput"]), ("10", "3000", "140"))

    def test_deterministic_job_and_network_check(self):
        args = ("test-project", "bucket", "controller", "prep", "worker", "123", "python@sha256:"+"b"*64, "default")
        self.assertEqual(job(*args), job(*args))
        self.cloud = c.Compute(self.store, *self.params)
        self.cloud.api = Mock(side_effect=[{"network": "test-network"}, {"network": "other", "direction": "EGRESS", "priority": 0}])
        with self.assertRaisesRegex(ValueError, "firewall"):
            self.cloud.checked_network("measure")
