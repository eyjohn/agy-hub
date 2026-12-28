import json
import os
import subprocess
import urllib.error
import urllib.request
from flask import Flask, jsonify, request
from google.cloud import secretmanager

app = Flask(__name__)

PROJECT_ID = os.environ["GCP_PROJECT"]
SECRET_ID = os.environ.get("AGY_SECRET_ID", "agy-oauth-token")
SECRET_NAME = f"projects/{PROJECT_ID}/secrets/{SECRET_ID}"
TOKEN_DIR = "/tmp/.gemini/antigravity"
TOKEN_PATH = f"{TOKEN_DIR}/antigravity-oauth-token-unified"
SESSION_PATH = f"{TOKEN_DIR}/antigravity-oauth-token-unified-session"

_sm = secretmanager.SecretManagerServiceClient()


def _load_secret() -> str:
    resp = _sm.access_secret_version(name=f"{SECRET_NAME}/versions/latest")
    return resp.payload.data.decode("utf-8")


def _save_secret(data: str) -> None:
    _sm.add_secret_version(
        parent=SECRET_NAME,
        payload={"data": data.encode("utf-8")},
    )


def _refresh_token() -> str:
    os.makedirs(TOKEN_DIR, exist_ok=True)
    before = _load_secret()
    with open(TOKEN_PATH, "w", encoding="utf-8") as f:
        f.write(before)
    os.chmod(TOKEN_PATH, 0o600)
    if not os.path.exists(SESSION_PATH):
        open(SESSION_PATH, "a").close()
        os.chmod(SESSION_PATH, 0o600)

    env = os.environ.copy()
    env["HOME"] = "/tmp"
    env["SSH_TTY"] = "1"
    env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "true"
    subprocess.run(
        ["agy", "--app_data_dir=antigravity", "models"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=25,
        check=False,
    )

    with open(TOKEN_PATH, "r", encoding="utf-8") as f:
        after = f.read()

    if after.strip() and after != before:
        _save_secret(after)

    return json.loads(after)["token"]["access_token"]


@app.after_request
def _cors(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return resp


@app.route("/", methods=["GET", "POST", "OPTIONS"])
def wake():
    if request.method == "OPTIONS":
        return ("", 204)
    body = request.get_json(silent=True) or {}
    convo_id = (
        body.get("cascadeId")
        or body.get("conversationId")
        or request.args.get("cascadeId")
        or request.args.get("conversationId")
        or ""
    ).strip()
    if not convo_id:
        return jsonify({"error": "missing cascadeId"}), 400

    try:
        access_token = _refresh_token()
    except Exception as e:
        return jsonify({"error": f"token refresh failed: {type(e).__name__}"}), 500

    req = urllib.request.Request(
        "https://aicode.googleapis.com/v1alpha/remote:ensureEnvironment",
        data=json.dumps({"ace": {"cascadeId": convo_id}}).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "User-Agent": "antigravity/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return jsonify({"status": r.status, "ok": True}), r.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            err = json.loads(raw)
        except Exception:
            err = {"raw": raw[:300]}
        return jsonify({"status": e.code, "ok": False, "detail": err}), e.code
