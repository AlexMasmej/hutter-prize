"""Render the fixed, trusted reconciliation job for gcloud run jobs replace."""
import argparse
import base64
import io
import json
from pathlib import Path
import re
import zipfile


def job(project, bucket, account, prep_account, image_name, image_id, image, subnet, firewall="hutter-trial-offline-egress", log_view=None):
    if not re.search(r"@sha256:[0-9a-f]{64}$", image):
        raise ValueError("Pin the Python container by digest")
    if not re.fullmatch(r"[1-9][0-9]{0,19}", image_id):
        raise ValueError("Pass the numeric ID of the immutable baked Compute image")
    if account == prep_account:
        raise ValueError("Use separate controller and read-only preparation identities")
    root = Path(__file__).resolve().parents[2]
    files = list((root / "research").glob("*.py"))
    files += [root / "cloud/intake" / (name + ".py") for name in ("candidate", "collector", "prestage", "research_trial")]
    files.append(root / "cloud/worker/controller.py")
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zip_file:
        for path in sorted(files):
            info = zipfile.ZipInfo(path.relative_to(root).as_posix())
            info.compress_type = zipfile.ZIP_DEFLATED
            zip_file.writestr(info, path.read_bytes())
    code = base64.b64encode(archive.getvalue()).decode()
    variables = {"HUTTER_PROJECT": project, "HUTTER_INTAKE_BUCKET": bucket, "HUTTER_PREP_SA": prep_account,
                 "HUTTER_IMAGE": image_name, "HUTTER_IMAGE_ID": image_id, "HUTTER_SUBNET": subnet, "HUTTER_FIREWALL": firewall}
    if log_view:
        variables["HUTTER_LOG_VIEW"] = log_view
    for pos in range(0, len(code), 24000):
        variables[f"HUTTER_APP_{pos // 24000:03}"] = code[pos:pos + 24000]
    start = ("import base64,io,os,runpy,sys,tempfile,zipfile; "
             "p=tempfile.mkdtemp(); data=''.join(os.environ[k] for k in sorted(os.environ) if k.startswith('HUTTER_APP_')); "
             "zipfile.ZipFile(io.BytesIO(base64.b64decode(data,validate=True))).extractall(p); "
             "sys.path.insert(0,p); runpy.run_module('cloud.worker.controller',run_name='__main__')")
    container = {"image": image, "command": ["python3"], "args": ["-c", start],
                 "env": [{"name": k, "value": v} for k, v in variables.items()],
                 "resources": {"limits": {"cpu": "1", "memory": "512Mi"}}}
    return {"apiVersion": "run.googleapis.com/v1", "kind": "Job", "metadata": {"name": "hutter-research-controller"},
            "spec": {"template": {"spec": {"taskCount": 1, "parallelism": 1, "template": {"spec": {
                "serviceAccountName": account, "timeoutSeconds": "300", "maxRetries": 0, "containers": [container]}}}}}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("project", "bucket", "service_account", "prep_account", "image_name", "image_id"):
        parser.add_argument(arg)
    parser.add_argument("--image", required=True)
    parser.add_argument("--subnet", default="default")
    parser.add_argument("--firewall", default="hutter-trial-offline-egress")
    parser.add_argument("--log-view")
    args = parser.parse_args()
    print(json.dumps(job(args.project, args.bucket, args.service_account, args.prep_account, args.image_name,
                         args.image_id, args.image, args.subnet, args.firewall, args.log_view), indent=2))
