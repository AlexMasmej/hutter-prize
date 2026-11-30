"""Emit a Cloud Run v1 Job spec containing the exact trusted collector and protocol."""
import argparse
import base64
import io
import json
from pathlib import Path
import zipfile


def job(bucket, service_account, image):
    root = Path(__file__).resolve().parents[2]
    modules = {"__main__.py": "cloud/intake/collector.py",
               **{f"research/{name}.py": f"research/{name}.py" for name in ("__init__", "hutter", "protocol")}}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for target, source in modules.items():
            entry = zipfile.ZipInfo(target)
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, (root / source).read_bytes())
    bundle = base64.b64encode(buf.getvalue()).decode("ascii")
    if len(bundle) > 32768:
        raise ValueError("Collector bundle exceeds Cloud Run's per-variable limit")
    initialize = ("import base64,os,runpy; from pathlib import Path; p=Path('/tmp/intake.pyz'); "
                  "p.write_bytes(base64.b64decode(os.environ['HUTTER_APP'],validate=True)); "
                  "runpy.run_path(str(p),run_name='__main__')")
    container = {"image": image, "command": ["python3"], "args": ["-c", initialize],
                 "env": [{"name": "HUTTER_INTAKE_BUCKET", "value": bucket}, {"name": "HUTTER_APP", "value": bundle}],
                 "resources": {"limits": {"cpu": "1", "memory": "512Mi"}}}
    return {"apiVersion": "run.googleapis.com/v1", "kind": "Job", "metadata": {"name": "hutter-candidate-intake"},
            "spec": {"template": {"spec": {"taskCount": 1, "parallelism": 1, "template": {"spec": {
                "serviceAccountName": service_account, "timeoutSeconds": "300", "maxRetries": 2,
                "containers": [container]}}}}}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bucket", help="Private Cloud Storage bucket name")
    parser.add_argument("service_account", help="Collector service account email")
    parser.add_argument("--image", default="docker.io/library/python:3.12-slim")
    args = parser.parse_args()
    print(json.dumps(job(args.bucket, args.service_account, args.image), indent=2))
