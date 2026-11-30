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

## Stage and measure a candidate

Commit the Linux compressor to `artifacts/<compressor_sha256>` at the source commit specified in the manifest. A split submission with a distinct decompressor also needs `artifacts/<decompressor_sha256>`. The verifier generates the archive afresh. It treats the binary and source archive as opaque downloads on the staging host.

The dispatch service takes its policy digest from operator configuration, the parent bundle from the accepted record store, and a received manifest from the private intake store. A preliminary reference digest can identify the research target during preparation. To dispatch, the manifest must name the actual accepted record ID. The two enrolled replay providers and coordinator named in the pinned policy must have signed that record.

```sh
python3 -m cloud.intake.candidate stage --receipt receipt.json --policy policy.json \
  --policy-sha256 "$POLICY_DIGEST" --parent-bundle accepted-parent.json --out /staging
```

The staging command verifies the signed parent and rechecks the live PR before and after fetching its artifacts. It outputs the stage directory and digest. Copy that directory onto a dedicated, credential-free Linux verifier through the trusted operator. Supply the policy digest and stage digest through the trusted job configuration. The offline worker needs the pinned Docker image, the exact enwik9 corpus, a supported nonroot account, OpenSSL 3, and a scratch filesystem within the policy's disk limit.

```sh
python3 -m cloud.intake.candidate measure --stage "$STAGED_BUNDLE" --policy-sha256 "$POLICY_DIGEST" \
  --stage-sha256 "$STAGE_DIGEST" --corpus /data/enwik9 --scratch /scratch --out /evidence
```

The worker retains the measured score, observation, and logs. Repeating a completed job returns its existing result. Both providers must produce independent evidence for any eventual scientific acceptance. Production needs a trusted dispatch trigger, a transfer of the pinned bundle to each isolated provider, and an evidence return path. This CLI has no signing key, reward publisher or payment operation.

## Run a research trial against the July release

The unsigned research path accepts a preliminary receipt naming the published reference digest above. A trusted staging host selects the runtime environment (image digest, CPU, RAM, disk limits and timing mode) separately from the candidate PR. The runner checks the published reference descriptor and corpus identity, runs compression and decompression in isolated containers, and compares every restored byte. If you supply an existing reference descriptor with `--reference`, it must exactly match the original July release.

```sh
python3 -m cloud.intake.research_trial stage --receipt receipt.json --environment environment.json --out /staging
python3 -m cloud.intake.research_trial measure --stage "$STAGE_DIRECTORY" --stage-sha256 "$STAGE_SHA256" \
  --corpus /data/enwik9 --scratch /scratch --out /research-results
```

Transfer the staged directory read-only to a disposable, credential-free Linux verifier and deliver the digest independently through the trusted dispatcher. The measurement command emits a research-only result path. Its JSON includes counted bytes, the difference from the published reference, artifact and corpus hashes, and `eligibleForPrize: false`. Measure only one candidate per machine at a time. The first command works while the separate Google Cloud reference replay is in progress. Signed parent verification and paid adjudication use the distinct commands above.

For an uncalibrated research VM, specify integer `research_wall_seconds` in the operator environment in place of `geekbench5_single_core`. Both phases must individually finish within this bound (maximum 518400 seconds per phase). The trial records the actual durations and a null Geekbench score. The signed verifier continues to require its registered Geekbench score.
