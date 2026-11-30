#!/bin/bash
# Trusted Google guest startup entrypoint. All candidate bytes are handled as data outside the Docker sandbox.
set -Eeuo pipefail
umask 077
exec >>/var/log/hutter-trial-worker.log 2>&1
role=unknown
ticket=none
step=metadata
failed_line=0
finish() {
  rc=$?
  trap - EXIT ERR
  if (( rc != 0 )); then
    case "$role" in prepare|measure|smoke|unknown) ;; *) role=invalid ;; esac
    [[ $ticket == none || $ticket =~ ^[a-f0-9]{64}$ ]] || ticket=invalid
    printf 'HUTTER_WORKER_ERROR step=%s line=%d rc=%d\n' "$step" "$failed_line" "$rc" >/dev/ttyS0
    printf 'HUTTER_TRIAL_FAILED %s %s %d\n' "$ticket" "$role" "$rc" >/dev/ttyS0
  fi
  sync
  systemctl --no-block poweroff
  exit "$rc"
}
trap finish EXIT
trap 'failed_line=$LINENO' ERR
meta=http://metadata.google.internal/computeMetadata/v1
get() { curl -fsS --retry 2 --max-time 10 -H 'Metadata-Flavor: Google' "$meta/instance/attributes/$1"; }
role=$(get hutter-role)
[[ $role == prepare || $role == measure || $role == smoke ]]
cd /opt/hutter/app
if [[ $role != smoke ]]; then
  step=job-disk
  ticket=$(get hutter-ticket-sha)
  slot=$(get hutter-slot)
  [[ $ticket =~ ^[a-f0-9]{64}$ && $slot =~ ^0[1-3]$ ]]
  disk=/dev/disk/by-id/google-job-data
  for i in {1..30}; do [[ -b $disk ]] && break; sleep 1; done
  [[ -b $disk ]]
  mnt=/mnt/hutter-job
  mkdir -p "$mnt"
fi
if [[ $role == prepare ]]; then
  step=prepare-disk
  bucket=$(get hutter-bucket)
  [[ $bucket =~ ^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$ && $(blockdev --getro "$disk") == 0 ]]
  format=$(lsblk -dn -o FSTYPE "$disk")
  if [[ -z $format ]]; then
    [[ -z $(wipefs -n --noheadings -o TYPE "$disk") ]]
    [[ $(lsblk -nr -o NAME "$disk" | wc -l) -eq 1 ]]
    mkfs.ext4 -q -m0 -L hutter-job "$disk"
  else
    [[ $format == ext4 && $(blkid -s LABEL -o value "$disk") == hutter-job ]]
  fi
  mount -t ext4 -o nodev,nosuid,noexec "$disk" "$mnt"
  if [[ -f $mnt/ticket.sha ]]; then [[ $(cat "$mnt/ticket.sha") == "$ticket" ]]; fi
  printf '%s\n' "$ticket" > "$mnt/ticket.sha"
  step=prepare-ticket
  python3 - "$bucket" "$slot" "$ticket" "$mnt/ticket.json" <<'PY'
import sys
from pathlib import Path
from cloud.intake.collector import Gcs
from research.protocol import canonical, digest, require
obj = Gcs(sys.argv[1]).read("staging/v1/slots/" + sys.argv[2] + "/ready.json", alt="media")
require(obj is not None and digest(obj)==sys.argv[3], "Missing or changed ticket")
Path(sys.argv[4]).write_bytes(canonical(obj))
PY
  if [[ ! -d $mnt/stage ]]; then
    step=restore-inputs
    python3 -m cloud.intake.prestage restore --ticket "$mnt/ticket.json" --ticket-sha256 "$ticket" --bucket "$bucket" \
      --environment /opt/hutter/environment.json --out "$mnt/stage"
  fi
  # Only opaque files created by the trusted restore command reside here.
  step=publish-stage
  [[ -z $(find "$mnt/stage" ! -type f ! -type d -print -quit) ]]
  chmod 0755 "$mnt" "$mnt/stage"
  find "$mnt/stage" -type f -exec chmod 0444 -- {} +
  stage=$(python3 -c 'from research.protocol import digest, strict_load; import sys; print(digest(strict_load(sys.argv[1])))' "$mnt/stage/stage.json")
  umount "$mnt"
  printf 'HUTTER_STAGE_READY %s %s\n' "$ticket" "$stage" >/dev/ttyS0
  exit 0
fi

# Enforce the credential-free contract independently of the launcher.
step=check-credentials
status=$(curl -sS --max-time 5 -H 'Metadata-Flavor: Google' -o /dev/null -w '%{http_code}' "$meta/instance/service-accounts/default/token")
[[ $status == 404 ]]
if [[ $role == measure ]]; then
  step=mount-stage
  stage=$(get hutter-stage-sha)
  [[ $stage =~ ^[a-f0-9]{64}$ ]]
  # Hyperdisk Balanced has no RO attachment mode. Lock the disposable volume in the guest before the sandbox starts.
  blockdev --setro "$disk"
  [[ $(blockdev --getro "$disk") == 1 ]]
  mount -t ext4 -o ro,noload,nodev,nosuid,noexec "$disk" "$mnt"
  [[ $(cat "$mnt/ticket.sha") == "$ticket" ]]
  python3 - "$mnt/stage/environment.json" "$stage" "$mnt/stage/stage.json" <<'PYCODE'
import sys
from research.protocol import strict_load, digest, require
require(strict_load(sys.argv[1]) == strict_load("/opt/hutter/environment.json"), "Environment differs from image")
require(digest(strict_load(sys.argv[3])) == sys.argv[2], "Incorrect stage digest")
PYCODE
fi
step=check-environment
env_image=$(python3 - <<'PYCODE'
from pathlib import Path
from research.protocol import strict_load, require
env = strict_load("/opt/hutter/environment.json")
cpu = next(x.partition(":")[2].strip() for x in Path("/proc/cpuinfo").read_text().splitlines() if x.startswith("model name"))
require(env["cpu_model"] == cpu, "Staged CPU differs from this host")
print("sha256:" + env["image_sha256"])
PYCODE
)
step=start-docker
systemctl start docker
[[ $(docker image inspect --format '{{.Id}}' "$env_image") == "$env_image" ]]
# Block all non-loopback guest traffic, including metadata access, before opaque code ever runs.
step=deny-network
iptables -I OUTPUT 1 ! -o lo -j REJECT
iptables -I FORWARD 1 -j DROP
if [[ -s /proc/net/if_inet6 ]]; then
  ip6tables -I OUTPUT 1 ! -o lo -j REJECT
  ip6tables -I FORWARD 1 -j DROP
fi
step=mount-scratch
base=/var/lib/hutter-trial
mkdir -p "$base"/{scratch,results}
chmod 0755 "$base"
chown hutter-run "$base/results"
[[ ! -e $base/scratch.img && $(df -B1 --output=avail "$base" | tail -1) -gt 68000000000 ]]
fallocate -l 60G "$base/scratch.img"
mkfs.ext4 -q -m0 "$base/scratch.img"
mount -o loop,nodev,nosuid "$base/scratch.img" "$base/scratch"
chown hutter-run "$base/scratch"
umask 022
if [[ $role == smoke ]]; then
  step=check-smoke-codec
  (cd /opt/hutter && sha256sum --check --status smoke-copy.sha256)
  read -r sha _ < /opt/hutter/smoke-copy.sha256
  step=run-smoke
  result=$(runuser -u hutter-run -- python3 -m cloud.intake.smoke --codec /opt/hutter/smoke-copy \
    --codec-sha256 "$sha" --environment /opt/hutter/environment.json --corpus /opt/hutter/data/enwik9 \
    --scratch "$base/scratch" --out "$base/results/smoke")
  step=publish-smoke
  [[ -f $result && $(realpath "$result") == "$base/results/smoke/"* ]]
  payload=$(base64 -w0 <"$result")
  [[ ${#payload} -lt 16384 ]]
  printf 'HUTTER_WORKER_SMOKE_RESULT %s\n' "$payload" >/dev/ttyS0
  exit 0
fi
step=run-research-trial
result=$(runuser -u hutter-run -- python3 -m cloud.intake.research_trial measure --stage "$mnt/stage" \
  --stage-sha256 "$stage" --corpus /opt/hutter/data/enwik9 --scratch "$base/scratch" --out "$base/results" --cpu 0)
# No candidate STDOUT or STDERR is forwarded to the serial evidence channel.
step=publish-score
python3 - "$result" "$base/results" "$ticket" "$stage" <<'PY'
import base64, re, sys
from pathlib import Path
from research.protocol import canonical, strict_load, require
path=Path(sys.argv[1]).resolve(strict=True)
require(path.is_relative_to(Path(sys.argv[2]).resolve()) and path.name=="research-score.json", "Unexpected result path")
obj=strict_load(path)
require(obj["eligibleForPrize"] is False and obj["protocol"]=="hutter-research-trial-v1"
        and obj["stageSha256"]==sys.argv[4] and re.fullmatch("[a-f0-9]{64}",obj["submissionId"]), "Invalid result")
payload=base64.b64encode(canonical(obj)).decode()
require(len(payload)<16384, "Result record too large")
with open("/dev/ttyS0","w") as serial:
    print("HUTTER_TRIAL_RESULT",sys.argv[3],sys.argv[4],payload,file=serial,flush=True)
PY
