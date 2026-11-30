# enwik9 candidate intake

Open a non-draft pull request against `AlexMasmej/hutter-prize:main` adding or updating `submissions/<your-lowercase-github-login>.json`. The accepted manifest format is [submission.schema.json](../../research/submission.schema.json). Set the mission to `hutter-prize`, the benchmark to `hutter-enwik9-v1`, and the kind to `improvement` or `replication`. Pin the candidate source in a commit reachable from the PR head. Use your own numeric GitHub ID and login. Source and build instructions can accompany the manifest in the same PR.

The preliminary parent for experiments against the July release is the digest of `research.hutter_baseline.reference()`, `465a770b7f7fddf09ac4fe9f5d2de2dd9762ff1e8e6355f4b61ee392616fcab9`. Official prize eligibility requires an accepted parent and the project's separate adjudication process.

The collector scans up to five open PRs per invocation, rotating through pages. It checks manifest identity against the Git blob, validates all recipe fields, verifies authorship against GitHub and checks source ancestry. It records each observed pair of head and base commits once, under `hutter/intake/v1/revisions/<PR>/<head>/<base>.json` in the private evidence bucket. Received records carry the normalized manifest and candidate digest. The logical queue for dispatch consists of received entries whose PR remains open, ready, and at the recorded revision. Consumers must recheck that state. Intake alone establishes neither a measured score nor a reward. The job runs only publisher-controlled Python.

## Deploy

Use a dedicated runtime service account. Scope Cloud Storage read/create permissions to `hutter/intake/v1/revisions/` and read/create/replace permissions to `hutter/intake/v1/cursor.json`. The cursor uses object generations for safe concurrent updates. The scheduler's service account needs Cloud Run Invoker on this job.

From the repository root, generate a Cloud Run Job revision containing the collector and the existing protocol modules. Google Cloud resolves the Python image to a digest on deployment. The job requires Python's standard library only.

```sh
python3 cloud/intake/job.py "$INTAKE_BUCKET" "$INTAKE_SERVICE_ACCOUNT" > /tmp/hutter-intake-job.yaml
gcloud run jobs replace /tmp/hutter-intake-job.yaml --region="$REGION" --project="$PROJECT"
gcloud run jobs execute hutter-candidate-intake --region="$REGION" --project="$PROJECT" --wait
gcloud scheduler jobs create http hutter-candidate-intake --project="$PROJECT" --location="$REGION" \
  --schedule='*/30 * * * *' --time-zone=Etc/UTC --http-method=POST \
  --uri="https://run.googleapis.com/v2/projects/$PROJECT/locations/$REGION/jobs/hutter-candidate-intake:run" \
  --oauth-service-account-email="$SCHEDULER_SERVICE_ACCOUNT" \
  --headers='Content-Type=application/json' --message-body='{}'
```

An empty scan writes a cursor and emits an examined count of zero. Run the offline validation and retry tests with `python3 -m unittest cloud.intake.test_collector`.
