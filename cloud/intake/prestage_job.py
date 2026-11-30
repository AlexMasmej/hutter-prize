"""Package the trusted preliminary prestager in a Cloud Run v1 job with bounded resources."""
import argparse
import base64
import io
import json
from pathlib import Path
import re
import zipfile


def job(bucket, account, cap, image):
    if not (1 <= cap <= 20):
        raise ValueError("Set the lifetime staging limit between 1 and 20")
    if not re.search(r"@sha256:[a-f0-9]{64}$", image):
        raise ValueError("Pin the Python runtime image by digest")
    root = Path(__file__).resolve().parents[2]
    files = list((root / "research").glob("*.py"))
    files += [root / "cloud/intake" / (n + ".py") for n in ("collector", "candidate", "prestage")]
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as target:
        for path in sorted(files):
            info = zipfile.ZipInfo(path.relative_to(root).as_posix())
            info.compress_type = zipfile.ZIP_DEFLATED
            target.writestr(info, path.read_bytes())
    payload = base64.b64encode(archive.getvalue()).decode()
    chunks = [{"name": f"HUTTER_APP_{i // 24000:03}", "value": payload[i:i+24000]} for i in range(0, len(payload), 24000)]
    start = ("import base64,io,os,runpy,sys,tempfile,zipfile; "
             "p=tempfile.mkdtemp(); z=zipfile.ZipFile(io.BytesIO(base64.b64decode(''.join(os.environ[k] "
             "for k in sorted(os.environ) if k.startswith('HUTTER_APP_')),validate=True))); z.extractall(p); "
             "sys.path.insert(0,p); sys.argv=['prestage','scan']; runpy.run_module('cloud.intake.prestage',run_name='__main__')")
    container = {"image": image, "command": ["python3"], "args": ["-c", start],
                 "env": chunks + [{"name": "HUTTER_INTAKE_BUCKET", "value": bucket},
                                  {"name": "HUTTER_STAGE_LIMIT", "value": str(cap)}],
                 "resources": {"limits": {"cpu": "1", "memory": "2Gi"}}}
    return {"apiVersion": "run.googleapis.com/v1", "kind": "Job", "metadata": {"name": "hutter-research-stage"},
            "spec": {"template": {"spec": {"taskCount": 1, "parallelism": 1, "template": {"spec": {
                "serviceAccountName": account, "timeoutSeconds": "900", "maxRetries": 0, "containers": [container]}}}}}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bucket")
    parser.add_argument("service_account")
    parser.add_argument("--image", required=True)
    parser.add_argument("--max-stages", type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(job(args.bucket, args.service_account, args.max_stages, args.image), indent=2))
