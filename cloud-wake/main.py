import base64
import fcntl
import hmac
import json
import os
import pty
import re
import select
import struct
import subprocess
import tempfile
import termios
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from flask import Flask, jsonify, request

app = Flask(__name__)

PROJECT_ID = os.environ.get("GCP_PROJECT", "").strip()
SECRET_ID = os.environ.get("AGY_SECRET_ID", "agy-oauth-token").strip()
SECRET_NAME = (
    f"projects/{PROJECT_ID}/secrets/{SECRET_ID}" if PROJECT_ID and SECRET_ID else ""
)
SEND_TOKEN = os.environ.get("AGY_SEND_TOKEN", "").strip()
DEFAULT_CASCADE_ID = os.environ.get("AGY_DEFAULT_CASCADE_ID", "").strip()
TOKEN_DIR = "/tmp/.gemini/antigravity"
TOKEN_PATH = f"{TOKEN_DIR}/antigravity-oauth-token-unified"
SESSION_PATH = f"{TOKEN_DIR}/antigravity-oauth-token-unified-session"

_sm = None
if SECRET_NAME:
    try:
        from google.cloud import secretmanager

        _sm = secretmanager.SecretManagerServiceClient()
    except Exception:
        _sm = None

_dispatch_lock = threading.Lock()
_token_lock = threading.Lock()
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\x1b[>=][^ ]?")
_NOISE_RE = re.compile(r"^[⣾⣽⣻⢿⡿⣟⣯⣷·.\s]*(Generating.*|Working.*)?$")


def _parse_rfc3339(value: object) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    m = re.match(r"^(.+\.\d{6})\d+([+-]\d\d:\d\d)$", s)
    if m:
        s = m.group(1) + m.group(2)
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _decode_token_b64(raw: object) -> str | None:
    if isinstance(raw, dict) and isinstance(raw.get("token"), dict):
        return json.dumps(raw, separators=(",", ":"))
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    try:
        if s.startswith("{"):
            data = json.loads(s)
        else:
            padded = s + "=" * (-len(s) % 4)
            decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
            data = json.loads(decoded)
    except Exception:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("token"), dict):
        return None
    tok = data["token"]
    if not (tok.get("refresh_token") or tok.get("access_token")):
        return None
    return json.dumps(data, separators=(",", ":"))


def _extract_inline_token() -> str | None:
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return _decode_token_b64(auth[7:].strip())
    return None


def _encode_token_b64(raw_json: str) -> str:
    return base64.urlsafe_b64encode(raw_json.encode("utf-8")).decode("ascii").rstrip("=")


def _load_secret() -> str:
    if not (_sm and SECRET_NAME):
        raise RuntimeError("no inline token and Secret Manager not configured")
    resp = _sm.access_secret_version(name=f"{SECRET_NAME}/versions/latest")
    return resp.payload.data.decode("utf-8")


def _save_secret(data: str) -> None:
    if not (_sm and SECRET_NAME):
        return
    new_ver = _sm.add_secret_version(
        parent=SECRET_NAME,
        payload={"data": data.encode("utf-8")},
    )
    try:
        for ver in _sm.list_secret_versions(
            request={"parent": SECRET_NAME, "filter": "state:ENABLED"}
        ):
            if ver.name != new_ver.name:
                _sm.destroy_secret_version(name=ver.name)
    except Exception:
        pass


def _prepare_token(
    inline_raw: str | None, home_dir: str, force_refresh: bool = False
) -> tuple[str, str | None, bool]:
    """Write token into isolated home_dir, refresh via `agy models` if needed.

    Returns (access_token, updated_b64_if_refreshed, used_inline).
    """
    token_dir = os.path.join(home_dir, ".gemini", "antigravity")
    token_path = os.path.join(token_dir, "antigravity-oauth-token-unified")
    session_path = os.path.join(token_dir, "antigravity-oauth-token-unified-session")
    os.makedirs(token_dir, exist_ok=True)
    os.chmod(token_dir, 0o700)
    used_inline = inline_raw is not None
    before = inline_raw if used_inline else _load_secret()
    with open(token_path, "w", encoding="utf-8") as f:
        f.write(before)
    os.chmod(token_path, 0o600)
    open(session_path, "a").close()
    os.chmod(session_path, 0o600)

    parsed = json.loads(before)
    tok = parsed.get("token", {})
    access = tok.get("access_token") or ""
    expiry_ts = _parse_rfc3339(tok.get("expiry"))
    needs_refresh = (
        force_refresh
        or not access
        or expiry_ts is None
        or expiry_ts < time.time() + 300
    )

    if not needs_refresh:
        return access, None, used_inline

    env = os.environ.copy()
    env["HOME"] = home_dir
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

    with open(token_path, "r", encoding="utf-8") as f:
        after = f.read()

    updated_b64 = None
    if after.strip() and after != before:
        updated_b64 = _encode_token_b64(after)
        if not used_inline:
            _save_secret(after)

    return json.loads(after)["token"]["access_token"], updated_b64, used_inline


@app.after_request
def _cors(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
    return resp


def _authorized_send(inline_raw: str | None) -> bool:
    if inline_raw is not None:
        return True
    if not SEND_TOKEN:
        return False
    auth = request.headers.get("Authorization", "")
    supplied = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not supplied:
        supplied = (request.args.get("token") or "").strip()
    return bool(supplied) and hmac.compare_digest(supplied, SEND_TOKEN)


def _dispatch_remote_message(
    convo_id: str, message: str, timeout_sec: float, inline_raw: str | None
) -> dict:
    with tempfile.TemporaryDirectory(prefix="agy-call-") as home_dir:
        _, updated_b64, _ = _prepare_token(inline_raw, home_dir)
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        env = os.environ.copy()
        env["HOME"] = home_dir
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
            cwd=home_dir,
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
    out = {
        "ok": seen_working,
        "sent": True,
        "seenWorking": seen_working,
        "onboardingStep": step,
        "exitCode": proc.returncode,
        "tail": "\n".join(lines[-30:])[-3000:],
    }
    if updated_b64:
        out["refreshed"] = True
        out["token"] = updated_b64
    return out


@app.route("/send", methods=["POST", "OPTIONS"])
def send():
    if request.method == "OPTIONS":
        return ("", 204)
    body = request.get_json(silent=True) or {}
    inline_raw = _extract_inline_token()
    if not _authorized_send(inline_raw):
        return jsonify({"error": "unauthorized"}), 401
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
        result = _dispatch_remote_message(convo_id, message, timeout_sec, inline_raw)
        return jsonify(result), (200 if result["ok"] else 502)
    except Exception as e:
        return jsonify({"error": f"dispatch failed: {type(e).__name__}"}), 500
    finally:
        _dispatch_lock.release()


@app.route("/", methods=["GET", "POST", "OPTIONS"])
@app.route("/wake", methods=["GET", "POST", "OPTIONS"])
def wake():
    if request.method == "OPTIONS":
        return ("", 204)
    body = request.get_json(silent=True) or {}
    inline_raw = _extract_inline_token()
    convo_id = (
        body.get("cascadeId")
        or body.get("conversationId")
        or request.args.get("cascadeId")
        or request.args.get("conversationId")
        or DEFAULT_CASCADE_ID
        or ""
    ).strip()
    if not convo_id:
        return jsonify({"error": "missing cascadeId"}), 400

    updated_b64 = None
    with tempfile.TemporaryDirectory(prefix="agy-wake-") as home_dir:
        for attempt in range(2):
            try:
                if inline_raw is None:
                    with _token_lock:
                        access_token, refreshed_b64, _ = _prepare_token(
                            inline_raw, home_dir, force_refresh=(attempt == 1)
                        )
                else:
                    access_token, refreshed_b64, _ = _prepare_token(
                        inline_raw, home_dir, force_refresh=(attempt == 1)
                    )
                if refreshed_b64:
                    updated_b64 = refreshed_b64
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
                    resp = {"status": r.status, "ok": True}
                    if updated_b64:
                        resp["refreshed"] = True
                        if inline_raw is not None:
                            resp["token"] = updated_b64
                    return jsonify(resp), r.status
            except urllib.error.HTTPError as e:
                if e.code == 401 and attempt == 0:
                    continue
                raw = e.read().decode("utf-8", "replace")
                try:
                    err = json.loads(raw)
                except Exception:
                    err = {"raw": raw[:300]}
                resp = {"status": e.code, "ok": False, "detail": err}
                if updated_b64:
                    resp["refreshed"] = True
                    if inline_raw is not None:
                        resp["token"] = updated_b64
                return jsonify(resp), e.code
