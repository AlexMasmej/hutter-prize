#!/bin/bash
# Startup script of a disposable Debian 12 bootstrap VM with NO service account.
set -Eeuo pipefail
exec >>/var/log/hutter-image-build.log 2>&1
finish() {
  rc=$?
  trap - EXIT
  printf 'HUTTER_IMAGE_BUILD_END %d\n' "$rc" >/dev/ttyS0
  sync
  systemctl --no-block poweroff
  exit "$rc"
}
trap finish EXIT
trap 'printf "HUTTER_IMAGE_BUILD_ERROR line=%d rc=%d\n" "$LINENO" "$?" >/dev/ttyS0' ERR
progress() { printf 'HUTTER_IMAGE_BUILD_STEP %s\n' "$1" >/dev/ttyS0; }
progress metadata
source /etc/os-release
[[ $ID == debian && $VERSION_ID == 12 && $(uname -m) == x86_64 ]]
meta=http://metadata.google.internal/computeMetadata/v1
hdr='Metadata-Flavor: Google'
rev=$(curl -fsS --retry 3 -H "$hdr" "$meta/instance/attributes/hutter-source-revision")
[[ $rev =~ ^[a-f0-9]{40}$ ]]
# The builder never receives an account with a token for the project.
accounts=$(curl -sS --retry 2 -H "$hdr" -o /dev/null -w '%{http_code}' "$meta/instance/service-accounts/default/token")
[[ $accounts == 404 ]]
export DEBIAN_FRONTEND=noninteractive
progress packages
apt-get -qq update
apt-get -qy --no-install-recommends install docker.io git ca-certificates curl python3 util-linux iptables e2fsprogs gcc libc6-dev
systemctl enable --now docker
progress golden
gold=/dev/disk/by-id/google-golden-part1
for i in {1..30}; do [[ -b $gold ]] && break; sleep 1; done
[[ -b $gold ]]
# Hyperdisk Balanced supports RW attachment only. This is a disposable clone; freeze it before opening the filesystem.
blockdev --setro "${gold%-part1}"
blockdev --setro "$gold"
[[ $(blockdev --getro "$gold") == 1 ]]
mkdir -p /mnt/hutter-golden /opt/hutter/data
mount -t ext4 -o ro,noload,nodev,nosuid,noexec "$gold" /mnt/hutter-golden
gold_root=/mnt/hutter-golden/opt/rsi
# The original manifest predates the corpus ZIP. Pin the original runtime and check the decompressed corpus independently.
python3 - "$gold_root" <<'PYCODE'
import hashlib, re, sys
from pathlib import Path
gold = Path(sys.argv[1])
expected = {}
for line in (gold / "inputs.sha256").read_text().splitlines():
    match = re.fullmatch(r"([0-9a-fA-F]{64}) [ *](.+)", line)
    if match:
        path = Path(match[2])
        if path.is_absolute() and path.is_relative_to("/opt/rsi"):
            path = path.relative_to("/opt/rsi")
        if str(path) in {"runtime.tar", "enwik9.zip"}:
            if str(path) in expected: raise ValueError("Duplicate golden input")
            expected[str(path)] = match[1].lower()
runtime_sha = "4349940e3786da42a4a552fb385e29b303ae79eae55dc05addf87b5cba73b008"
if expected.get("runtime.tar") != runtime_sha or (gold / "runtime.tar").stat().st_size != 6268928:
    raise ValueError("Golden runtime identity differs from the independent reference")
for name, checksum in expected.items():
    sha = hashlib.sha256()
    with (gold / name).open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""): sha.update(block)
    if sha.hexdigest() != checksum: raise ValueError("Golden input digest mismatch: " + name)

PYCODE
progress source
git init -q /opt/hutter/app
git -C /opt/hutter/app fetch -q --depth=1 https://github.com/AlexMasmej/hutter-prize.git "$rev"
git -C /opt/hutter/app checkout -q --detach FETCH_HEAD
[[ $(git -C /opt/hutter/app rev-parse HEAD) == "$rev" ]]
cd /opt/hutter/app
python3 -m cloud.intake.prestage restore --help >/dev/null
python3 -m cloud.intake.research_trial measure --help >/dev/null
[[ -x cloud/worker/guest.sh ]]
python3 -m cloud.intake.smoke --help >/dev/null
cc -std=c11 -O2 -static -s cloud/intake/smoke_copy.c -o /opt/hutter/smoke-copy
(cd /opt/hutter && sha256sum smoke-copy > smoke-copy.sha256)
progress corpus
python3 - "$gold_root/enwik9.zip" /opt/hutter/data/enwik9 <<'PY'
import hashlib, sys, zipfile
from research.hutter import CORPUS_SIZE
from research.hutter_baseline import CORPUS_SHA256
with zipfile.ZipFile(sys.argv[1]) as z:
    info = z.getinfo("enwik9")
    if info.file_size != CORPUS_SIZE: raise ValueError("Incorrect corpus member size")
    sha, count = hashlib.sha256(), 0
    with z.open(info) as src, open(sys.argv[2], "xb") as out:
        for block in iter(lambda: src.read(1 << 20), b""):
            count += len(block)
            if count > CORPUS_SIZE: raise ValueError("Corpus size mismatch")
            out.write(block)
            sha.update(block)
    if count != CORPUS_SIZE or sha.hexdigest() != CORPUS_SHA256: raise ValueError("Incorrect decompressed corpus digest")
PY
progress runtime
image=$(docker import "$gold_root/runtime.tar" hutter-research-runtime:reference)
[[ $image =~ ^sha256:[a-f0-9]{64}$ ]]
docker run --rm --pull=never --network=none --cap-drop ALL --read-only --user 65534:65534 \
  --tmpfs /tmp:rw,nosuid,nodev,mode=1777 --entrypoint /bin/sh "$image" -ec ': > /tmp/workcheck'
python3 - "$image" "$rev" <<'PY'
import json, sys
from pathlib import Path
from research.hutter_baseline import CORPUS_SHA256
from cloud.intake.research_trial import validate_environment
from research.hutter_run import runner_digest
from research.protocol import canonical
cpu = next(x.partition(":")[2].strip() for x in Path("/proc/cpuinfo").read_text().splitlines() if x.startswith("model name"))
env = {"image_sha256":sys.argv[1][7:], "dataset_sha256": CORPUS_SHA256, "command_profile":"cmix-enwik9-v1",
       "cpu_model":cpu,"platform":"linux-x86_64","logical_cpus":1,"memory_limit_bytes":10_000_000_000,
       "disk_limit_bytes":60 * 1024**3,"research_wall_seconds":44*3600}
validate_environment(env)
Path("/opt/hutter/environment.json").write_bytes(canonical(env))
Path("/opt/hutter/image-identity.json").write_bytes(canonical({"sourceCommit":sys.argv[2],"runnerDigest":runner_digest(),"environment":env}))
PY
progress finalize
useradd --system --create-home --groups docker --shell /usr/sbin/nologin hutter-run
chmod 0444 /opt/hutter/data/enwik9 /opt/hutter/environment.json /opt/hutter/image-identity.json
umount /mnt/hutter-golden
printf 'HUTTER_IMAGE_PREPARED %s %s\n' "$rev" "$image" >/dev/ttyS0
