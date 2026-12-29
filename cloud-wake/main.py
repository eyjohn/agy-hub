import fcntl
import hmac
import json
import os
import pty
import re
import select
import struct
import subprocess
import termios
import threading
import time
import urllib.error
import urllib.request
from flask import Flask, jsonify, request
from google.cloud import secretmanager

app = Flask(__name__)

PROJECT_ID = os.environ["GCP_PROJECT"]
SECRET_ID = os.environ.get("AGY_SECRET_ID", "agy-oauth-token")
SECRET_NAME = f"projects/{PROJECT_ID}/secrets/{SECRET_ID}"
SEND_TOKEN = os.environ.get("AGY_SEND_TOKEN", "").strip()
DEFAULT_CASCADE_ID = os.environ.get("AGY_DEFAULT_CASCADE_ID", "").strip()
TOKEN_DIR = "/tmp/.gemini/antigravity"
TOKEN_PATH = f"{TOKEN_DIR}/antigravity-oauth-token-unified"
SESSION_PATH = f"{TOKEN_DIR}/antigravity-oauth-token-unified-session"

_sm = secretmanager.SecretManagerServiceClient()
_dispatch_lock = threading.Lock()
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\x1b[>=][^ ]?")
_NOISE_RE = re.compile(r"^[⣾⣽⣻⢿⡿⣟⣯⣷·.\s]*(Generating.*|Working.*)?$")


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
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
    return resp


def _authorized_send() -> bool:
    if not SEND_TOKEN:
        return False
    auth = request.headers.get("Authorization", "")
    supplied = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not supplied:
        supplied = (request.args.get("token") or "").strip()
    return bool(supplied) and hmac.compare_digest(supplied, SEND_TOKEN)


def _dispatch_remote_message(convo_id: str, message: str, timeout_sec: float) -> dict:
    _refresh_token()
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
    env = os.environ.copy()
    env["HOME"] = "/tmp"
    env["SSH_TTY"] = "1"
    env["TERM"] = "xterm-256color"
    env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "true"

    proc = subprocess.Popen(
        [
            "agy",
            "--app_data_dir=antigravity",
            "--no-server",
            "--remote-agent",
            "--conversation",
            convo_id,
            "-i",
            message,
        ],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=env,
        cwd="/tmp",
        close_fds=True,
    )
    os.close(slave)

    buf = bytearray()
    step = 0
    seen_working = False
    idle_since = None
    end = time.time() + timeout_sec
    try:
        while time.time() < end:
            r, _, _ = select.select([master], [], [], 0.5)
            if r:
                try:
                    chunk = os.read(master, 8192)
                    if not chunk:
                        break
                    buf.extend(chunk)
                except OSError:
                    break
                tail = buf[-6000:].decode("utf-8", "replace")
                if step == 0 and "[Next]" in tail:
                    os.write(master, b"\r")
                    step = 1
                    time.sleep(0.6)
                elif step == 1 and "[Done]" in tail:
                    # Navigate to [Done] without toggling optional telemetry box
                    os.write(master, b"\x1b[B\x1b[C\r")
                    step = 2
                    time.sleep(0.6)
                elif step < 3 and "Yes, I trust this folder" in tail:
                    os.write(master, b"\r")
                    step = 3
                    time.sleep(0.8)
                if "Working..." in tail or "Generating" in tail or "Running" in tail:
                    seen_working = True
                    idle_since = None
                if seen_working and "? for shortcuts" in tail:
                    if idle_since is None:
                        idle_since = time.time()
                    elif time.time() - idle_since > 2.5:
                        break
            elif seen_working and idle_since and (time.time() - idle_since > 2.5):
                break
            if proc.poll() is not None:
                break
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        os.close(master)

    text = _ANSI_RE.sub("", buf.decode("utf-8", "replace"))
    text = re.sub(r"\r+", "\n", text)
    lines = [
        l.strip()
        for l in text.splitlines()
        if l.strip() and not _NOISE_RE.fullmatch(l.strip())
    ]
    return {
        "ok": seen_working,
        "sent": True,
        "seenWorking": seen_working,
        "onboardingStep": step,
        "exitCode": proc.returncode,
        "tail": "\n".join(lines[-30:])[-3000:],
    }


@app.route("/send", methods=["POST", "OPTIONS"])
@app.route("/forward", methods=["POST", "OPTIONS"])
def send():
    if request.method == "OPTIONS":
        return ("", 204)
    if not _authorized_send():
        return jsonify({"error": "unauthorized"}), 401
    body = request.get_json(silent=True) or {}
    convo_id = (
        body.get("cascadeId")
        or body.get("conversationId")
        or request.args.get("cascadeId")
        or DEFAULT_CASCADE_ID
        or ""
    ).strip()
    message = (body.get("message") or "").strip()
    if not convo_id:
        return jsonify({"error": "missing cascadeId"}), 400
    if not message:
        return jsonify({"error": "missing message"}), 400
    timeout_sec = max(15.0, min(90.0, float(body.get("timeoutSec", 55))))

    if not _dispatch_lock.acquire(timeout=10):
        return jsonify({"error": "busy"}), 429
    try:
        result = _dispatch_remote_message(convo_id, message, timeout_sec)
        return jsonify(result), (200 if result["ok"] else 502)
    except Exception as e:
        return jsonify({"error": f"dispatch failed: {type(e).__name__}"}), 500
    finally:
        _dispatch_lock.release()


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
