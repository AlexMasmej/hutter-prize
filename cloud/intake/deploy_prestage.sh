#!/usr/bin/env bash
# Deploy the preliminary research prestager using the already-provisioned private intake bucket and scheduler identity.
set -euo pipefail
: "${PROJECT:?Google Cloud project ID}" "${REGION:?Cloud Run region}" "${INTAKE_BUCKET:?Private intake bucket}" "${MAX_STAGES:?Lifetime staging capacity}"
cd "$(dirname "$0")/../.."
stage_account="hutter-stage@${PROJECT}.iam.gserviceaccount.com"
scheduler_account="hutter-intake-trigger@${PROJECT}.iam.gserviceaccount.com"
job=hutter-research-stage
root="projects/_/buckets/$INTAKE_BUCKET/objects/hutter/intake/v1"
if ! gcloud iam service-accounts describe "$stage_account" --project="$PROJECT" >/dev/null 2>&1; then
    gcloud iam service-accounts create hutter-stage --display-name='HUTTER research artifact staging' --project="$PROJECT" --quiet
fi
prefix="resource.name.startsWith('$root/staging/v1/')"
gcloud storage buckets add-iam-policy-binding "gs://$INTAKE_BUCKET" --member="serviceAccount:$stage_account" \
    --role=roles/storage.objectViewer --condition="title=hutter-stage-read,expression=resource.name.startsWith('$root/revisions/') || $prefix" --quiet >/dev/null
gcloud storage buckets add-iam-policy-binding "gs://$INTAKE_BUCKET" --member="serviceAccount:$stage_account" \
    --role=roles/storage.objectCreator --condition="title=hutter-stage-create,expression=$prefix" --quiet >/dev/null
gcloud storage buckets add-iam-policy-binding "gs://$INTAKE_BUCKET" --member="serviceAccount:$stage_account" \
    --role=roles/storage.objectUser --condition="title=hutter-stage-cursor,expression=resource.name == '$root/staging/v1/cursor.json'" --quiet >/dev/null
if [[ -z "${IMAGE:-}" ]]; then
    # Resolve Docker's official multi-architecture Python image. Cloud Run selects its amd64 manifest.
    IMAGE=$(python3 - <<'PY'
import json, re, urllib.request as u
with u.urlopen("https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/python:pull", timeout=20) as response:
    token = json.load(response)["token"]
url="https://registry-1.docker.io/v2/library/python/manifests/3.12-slim"
req=u.Request(url,headers={"Authorization":"Bearer "+token,
    "Accept":"application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json"})
with u.urlopen(req,timeout=20) as response:
    manifest=json.load(response)
amd=[entry["digest"] for entry in manifest["manifests"] if entry.get("platform",{}).get("os")=="linux"
     and entry["platform"].get("architecture")=="amd64"]
assert len(amd)==1 and re.fullmatch("sha256:[0-9a-f]{64}",amd[0]), "No unambiguous amd64 Python manifest"
print("docker.io/library/python@"+amd[0])
PY
)
fi
spec=$(mktemp)
trap 'rm -f "$spec"' EXIT
python3 cloud/intake/prestage_job.py "$INTAKE_BUCKET" "$stage_account" --image="$IMAGE" --max-stages="$MAX_STAGES" >"$spec"
gcloud run jobs replace "$spec" --region="$REGION" --project="$PROJECT" --quiet
gcloud run jobs add-iam-policy-binding "$job" --region="$REGION" --project="$PROJECT" \
  --member="serviceAccount:$scheduler_account" --role=roles/run.invoker --quiet >/dev/null
action=create
if gcloud scheduler jobs describe "$job" --project="$PROJECT" --location="$REGION" >/dev/null 2>&1; then action=update; fi
options=(--location="$REGION" --project="$PROJECT" --schedule='7,37 * * * *' --time-zone=Etc/UTC --http-method=POST
  --uri="https://run.googleapis.com/v2/projects/$PROJECT/locations/$REGION/jobs/$job:run"
  --oauth-service-account-email="$scheduler_account" --message-body='{}')
if [[ $action = create ]]; then options+=(--headers='Content-Type=application/json'); else options+=(--update-headers='Content-Type=application/json'); fi
gcloud scheduler jobs "$action" http "$job" "${options[@]}" --quiet
gcloud run jobs execute "$job" --region="$REGION" --project="$PROJECT" --wait
