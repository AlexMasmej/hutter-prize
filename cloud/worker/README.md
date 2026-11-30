# Research worker on Compute Engine

The image contains a checksummed copy of enwik9, the exact imported Ubuntu root filesystem from the golden disk, Docker, the trusted verifier, and a compiled fixture that exercises the entire 1 GB compression/decompression path. The baked environment records the CPU model and Docker image ID. Research trials get one logical CPU, 10 GB of memory, a 60 GiB scratch filesystem, and 44 hours per phase. A research trial can run on this profile without a Geekbench score. Prize adjudication requires a separately calibrated and signed environment and parent record.

## Bake the image

Run from the desired repository revision in Cloud Shell in the authorized project. The builder uses a disposable clone of the golden image and never receives a service account. Allow HTTPS to GitHub and egress to Debian package mirrors on the builder network. Debian supplies the Docker and C compiler packages.

```sh
set -e
PROJECT=$(gcloud config get-value project)
ZONE=us-east1-b
REV=$(git rev-parse HEAD)
GOLD=hutter-golden-${REV:0:10}
BUILD=hutter-builder-${REV:0:10}
IMAGE=hutter-worker-${REV:0:10}
gcloud compute disks create "$GOLD" --project="$PROJECT" --zone="$ZONE" \
  --image=rsi-focal-190-july-enwik9-v1 --image-project="$PROJECT" --type=hyperdisk-balanced
gcloud compute instances create "$BUILD" --project="$PROJECT" --zone="$ZONE" \
  --machine-type=n4d-highmem-2 --image=debian-12-bookworm-v20261117 --image-project=debian-cloud \
  --boot-disk-type=hyperdisk-balanced --boot-disk-size=24GB --no-service-account --no-scopes \
  --network-interface=network=default,nic-type=GVNIC \
  --disk="name=$GOLD,device-name=golden,mode=rw,auto-delete=no" \
  --metadata="hutter-source-revision=$REV,enable-oslogin=true,block-project-ssh-keys=true,serial-port-logging-enable=true" \
  --metadata-from-file=startup-script=cloud/worker/build-image.sh \
  --max-run-duration=1h --instance-termination-action=STOP --no-restart-on-failure
```

Wait for the instance to reach `TERMINATED`. Freeze the image only after checking both serial markers from that build.

```sh
test "$(gcloud compute instances describe "$BUILD" --zone="$ZONE" --format='value(status)')" = TERMINATED
BUILD_ID=$(gcloud compute instances describe "$BUILD" --zone="$ZONE" --format='value(id)')
gcloud logging read "resource.labels.instance_id=\"$BUILD_ID\" AND log_id(\"serialconsole.googleapis.com/serial_port_1_output\")" \
  --project="$PROJECT" --freshness=7d --limit=2000 --format=json > "$BUILD.serial"
grep -Eq "HUTTER_IMAGE_PREPARED $REV sha256:[a-f0-9]{64}" "$BUILD.serial"
grep -Eq 'HUTTER_IMAGE_BUILD_END 0([^0-9]|$)' "$BUILD.serial"
gcloud compute images create "$IMAGE" --project="$PROJECT" --source-disk="$BUILD" --source-disk-zone="$ZONE" \
  --guest-os-features=GVNIC,UEFI_COMPATIBLE
gcloud compute images describe "$IMAGE" --project="$PROJECT" --format='value(id)'
```

After the image reaches `READY`, the builder VM, its boot disk and its golden clone can be removed. The original golden image remains the source of subsequent builds. The golden clone and job-data Hyperdisks attach read-write because Hyperdisk Balanced supports that attachment mode. The trusted guest locks the device read-only in the Linux block layer before mounting its filesystem read-only with journal replay disabled. Untrusted processes never receive the block device.

## Prove the baked worker on the real corpus

Create one fresh instance in the same zone and machine family with a 100 GB boot disk, no service account, no external IP, and project SSH keys blocked. Set its metadata startup script to the trusted baked executable and set its role to `smoke`. With the controller's priority-zero egress-deny rule active, use the tag `hutter-trial-offline`. The guest independently denies all non-loopback egress and forwarding before either sandbox starts. The workload requires no network access or job-data disk.

```sh
SMOKE=hutter-smoke-${REV:0:10}
printf '#!/bin/sh\nexec /opt/hutter/app/cloud/worker/guest.sh\n' > "$BUILD-guest-entry.sh"
gcloud compute instances create "$SMOKE" --project="$PROJECT" --zone="$ZONE" \
  --machine-type=n4d-highmem-2 --image="$IMAGE" --image-project="$PROJECT" \
  --boot-disk-type=hyperdisk-balanced --boot-disk-size=100GB --no-service-account --no-scopes \
  --network-interface=subnet=hutter-trial-private,nic-type=GVNIC,no-address --tags=hutter-trial-offline \
  --metadata-from-file=startup-script="$BUILD-guest-entry.sh" \
  --metadata='hutter-role=smoke,enable-oslogin=true,block-project-ssh-keys=true,serial-port-logging-enable=true' \
  --max-run-duration=1h --instance-termination-action=STOP --no-restart-on-failure
```

The serial record `HUTTER_WORKER_SMOKE_RESULT <base64>` carries the measured test JSON for exactly 1,000,000,000 input bytes. The source and decoder are test fixtures. This test produces no reference score, submission, prize award, or calibration.

On failure, the trusted guest emits `HUTTER_WORKER_ERROR step=<step> line=<line> rc=<code>` alongside the controller's failure marker. The line number refers to the baked revision of `guest.sh`. Raw program output stays inside the worker.

## Per-job handoff

The Cloud Run controller reserves one trusted queue ticket, checks the current GitHub PR, and supplies its canonical SHA-256 as instance metadata. A short-lived prep VM with staging-prefix read access restores exact Cloud Storage generations to its dedicated job-data disk. Prep checks the receipts and byte digests and emits `HUTTER_STAGE_READY <ticket-sha> <stage-sha>`. It powers off before measurement. Candidate bytes are opaque data on this machine.

The controller rechecks the PR and starts a disposable measurement VM with no service account and no external IP. It supplies the expected stage digest independently. The guest binds a read-only corpus and verified inputs into credential-free, network-disabled containers, runs as a nonroot UID, and checks the reconstructed corpus byte for byte. The serial channel carries only the trusted result object with `eligibleForPrize: false` or a bounded failure marker. Candidate stdout/stderr stay on the worker disk. The controller copies the validated research result to its generation-protected Cloud Storage ledger.

Each phase retains a log of up to 16 MiB. Short logs preserve every byte. When the stream exceeds 16 MiB, the runner keeps the first 8 MiB, a truncation marker containing the full stream's byte count and SHA-256, and the most recent bytes that fit. The existing measurement fields hold the SHA-256 of each retained log. Worker images and the controller must use the same runner revision.

## Deploy the isolated controller

From a trusted checkout in Cloud Shell, provision the dedicated network before launching the smoke VM. The smoke and measurement VMs use `hutter-trial-private` in `us-east1` with tag `hutter-trial-offline`, gVNIC, and no external address.

```sh
python3 cloud/worker/deploy_controller.py network
```

The local review mode accepts an immutable controller commit, the numeric image ID for `hutter-worker-8ab74df9d5`, and a digest-qualified Python image. It renders the Cloud Run job, IAM grants, network, firewall, and serial log routing into a new directory without running gcloud. It checks the runner SHA-256 against `e7a75288e8bb13a2b44db378d33363ed4f2cea0f6b251bb3167e0526fdc038ff`.

```sh
REV=$(git rev-parse HEAD)
python3 cloud/worker/deploy_controller.py plan --revision "$REV" --image-id "$IMAGE_ID" \
  --runtime-image "$RUN_IMAGE" --out /tmp/hutter-one-slot-review
```

After the baked image is READY and the smoke run has passed, supply its independently verified numeric image ID and the full reviewed controller commit. The installer reads the pinned Python runtime from the deployed staging job in `us-east4`. An explicit `--runtime-image` accepts a digest-qualified replacement. The code embedded in the Cloud Run job comes from Git objects for the specified commit. The installer verifies its shared verifier code against the revision inside the GCE image.

```sh
REV=$(git rev-parse HEAD)
python3 -m unittest cloud.worker.test_controller
python3 cloud/worker/deploy_controller.py deploy --revision "$REV" --image-id "$IMAGE_ID"
```

It checks ownership and service identities before changing a pre-existing Run job or Scheduler. A paused schedule leaves deployment paused.

The installer creates dedicated runtime identities and a private IPv4 VPC with Private Google Access. A priority-zero firewall rule denies measurement egress. The controller can use one frozen image, one subnet, and the prep account. Existing VM and disk permissions are conditioned on the two VM names and three disks in the trial. It can create VMs and disks in the project. That creation authority remains a project-level financial capability. The controller receives a log view restricted by a sink to serial records of the two trial VMs, read access to the ticket and slot state, and create-only publication to the slot ledger. The installer grants its scheduling identity invocation access on this job alone. The Cloud administrator retains responsibility for separately granted or inherited roles, including any existing grants on the chosen identities. The evidence bucket must use uniform bucket-level access.

A successful installation runs a read-only preflight under the actual controller identity. It reads the ticket and ledger, checks the image, subnet and firewall, looks up the named VM and disk resources, and queries the dedicated serial log view. It prints the execution ID and observed queue state before enabling ten-minute reconciliation. The first real ticket exercises Compute creation and guest execution. An empty queue yields `idle` without allocating compute or disks. Slot 01 allows up to one hour of preparation and 96 hours of measurement. The 10 GiB handoff disk and 24/100 GiB boot disks remain available for evidence and incur storage charges until removed. Each Hyperdisk uses 3,000 provisioned IOPS and 140 MiB/s. The terminal record cannot be overwritten by the controller.
