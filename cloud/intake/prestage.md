# Research staging

The staging job checks open PRs against intake receipts from the private bucket. It accepts improvement and replication manifests that name the July research reference. For each eligible revision it downloads the SHA-256-addressed binaries and the source archive from the pinned GitHub commit. It treats those files as opaque data. GitHub authorship, ancestry, PR state and manifest contents are rechecked before and after download.

The immutable ticket is published last at `hutter/intake/v1/staging/v1/slots/01/ready.json` (then 02, etc.). It contains the complete receipt and the object name, generation, length and SHA-256 of every staged file. Consumers read the particular object generations in that ticket. A ticket is preliminary and conveys no score or prize eligibility.

The initial deployment has three lifetime staging slots, shared across overlapping job executions. The worker controller can consume any ready ticket while another slot is awaiting artifacts. Its separate lifetime execution limit and single-worker concurrency limit govern compute use. Each distinct PR head and submission identity consumes one slot. There are at most three 15-minute staging attempts per slot. Each slot can fetch at most two 100 MiB executable blobs and one 1 GB source archive per attempt. Valid blobs are deduplicated by their digest. Storage permissions for this job allow writes only to the staging prefix. Provisioning and running measurement machines is a separate role.

## Deployment

Set `PROJECT`, `REGION`, `INTAKE_BUCKET`, `STAGE_ACCOUNT` (email of the dedicated Cloud Run service account), `SCHEDULER_ACCOUNT`, and `IMAGE` (the digest-pinned Python runtime of the deployed intake job). The bucket and service accounts should already exist. The service account needs the following bucket-level conditional bindings, with separate conditions for each entry. It uses point reads and needs no bucket-wide object listing.

| Role | Object name condition |
|---|---|
| `roles/storage.objectViewer` | Prefix `hutter/intake/v1/revisions/` |
| `roles/storage.objectViewer` | Prefix `hutter/intake/v1/staging/v1/` |
| `roles/storage.objectCreator` | Prefix `hutter/intake/v1/staging/v1/` |
| `roles/storage.objectUser` | Exact name `hutter/intake/v1/staging/v1/cursor.json` |

For each prefix use `resource.name.startsWith('projects/_/buckets/BUCKET/objects/PREFIX')`. For the cursor use equality. Uniform bucket-level access is required for IAM conditions.

```sh
python3 cloud/intake/prestage_job.py "$INTAKE_BUCKET" "$STAGE_ACCOUNT" \
  --image "$IMAGE" --max-stages 3 > /tmp/hutter-stage-job.json
gcloud run jobs replace /tmp/hutter-stage-job.json --region="$REGION" --project="$PROJECT"
gcloud run jobs add-iam-policy-binding hutter-research-stage --region="$REGION" --project="$PROJECT" \
  --member="serviceAccount:$SCHEDULER_ACCOUNT" --role=roles/run.invoker
gcloud scheduler jobs create http hutter-research-stage --location="$REGION" --project="$PROJECT" \
  --schedule='7,37 * * * *' --time-zone=Etc/UTC --http-method=POST \
  --uri="https://run.googleapis.com/v2/projects/$PROJECT/locations/$REGION/jobs/hutter-research-stage:run" \
  --oauth-service-account-email="$SCHEDULER_ACCOUNT" --headers='Content-Type=application/json' --message-body='{}'
gcloud run jobs execute hutter-research-stage --region="$REGION" --project="$PROJECT" --wait
```

The credentialed controller verifies the ticket digest from its trusted dispatch instruction and rechecks the current GitHub PR before starting a measurement. Unrelated merges to main are acceptable if the PR revision, normalized manifest, attribution and ancestry all match.

```sh
python3 -m cloud.intake.prestage check-live --ticket ready.json --ticket-sha256 "$TICKET_SHA256"
```

The trusted preparation host uses a Google Cloud service account with read-only access to the staging objects; it downloads the specific generations in the ticket and rehashes each file to prepare an input disk for the credential-free measurement worker. The destination must be new. The command prints the stage directory and the digest to supply independently to the measurement worker.

```sh
python3 -m cloud.intake.prestage restore --bucket "$INTAKE_BUCKET" --ticket ready.json \
  --ticket-sha256 "$TICKET_SHA256" --environment environment.json --out /mnt/input/stage
```
