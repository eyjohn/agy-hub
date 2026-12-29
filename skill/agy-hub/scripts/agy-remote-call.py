#!/usr/bin/env python3
"""Call the hosted secretless remote-agy-call endpoint (wake / send) using local agy OAuth token."""

import argparse
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlsplit

DEFAULT_ENDPOINT = "https://remote-agy-call-411484177170.us-central1.run.app"


def _is_remote_vm() -> bool:
    return os.environ.get("USER") == "antigravity" and os.path.isdir("/opt/antigravity")


def _find_newest_token() -> tuple[str, dict]:
    gemini_dir = os.path.expanduser("~/.gemini")
    app_dir = os.environ.get("AGY_APP_DATA_DIR", "antigravity").strip() or "antigravity"
    candidates = [
        os.path.join(gemini_dir, app_dir, "antigravity-oauth-token-unified"),
        os.path.join(gemini_dir, "jetski-standalone-oauth-token-unified"),
        os.path.join(gemini_dir, "jetski", "antigravity-oauth-token-unified"),
    ]
    best_path = ""
    best_mtime = -1
    for p in candidates:
        try:
            st = os.stat(p)
        except OSError:
            continue
        if st.st_size > 0 and st.st_mtime_ns > best_mtime:
            best_path = p
            best_mtime = st.st_mtime_ns
    if not best_path:
        raise FileNotFoundError(
            "No OAuth token found under ~/.gemini/ (checked antigravity/jetski unified token files)"
        )
    with open(best_path, "r", encoding="utf-8") as f:
        return best_path, json.load(f)


def _encode_token(data: dict) -> str:
    compact = json.dumps(data, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(compact).decode("ascii").rstrip("=")


def _read_config_env() -> dict[str, str]:
    cfg_path = os.path.expanduser("~/.config/agy-hub-pwa/config.env")
    out: dict[str, str] = {}
    if not os.path.isfile(cfg_path):
        return out
    with open(cfg_path, "r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _resolve_cascade_id(explicit: str | None) -> str:
    if explicit:
        m = re.search(
            r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
            explicit,
            re.I,
        )
        return m.group(1) if m else explicit.strip()
    env_cid = os.environ.get("AGY_KEEPALIVE_CASCADE_ID", "").strip()
    if env_cid:
        return env_cid
    cfg = _read_config_env()
    if cfg.get("AGY_KEEPALIVE_CASCADE_ID"):
        return cfg["AGY_KEEPALIVE_CASCADE_ID"]
    wake_url = os.environ.get("AGY_REMOTE_WAKE_URL", "") or cfg.get("AGY_REMOTE_WAKE_URL", "")
    if wake_url:
        qs = parse_qs(urlsplit(wake_url).query)
        cid = (qs.get("cascadeId") or qs.get("conversationId") or [""])[0].strip()
        if cid:
            return cid
    return ""


def _resolve_endpoint(explicit: str | None) -> str:
    if explicit:
        return explicit.rstrip("/")
    env_ep = os.environ.get("AGY_REMOTE_CALL_URL", "").strip()
    if env_ep:
        return env_ep.rstrip("/")
    return DEFAULT_ENDPOINT


def _post_json(url: str, payload: dict, token_b64: str, timeout: int) -> tuple[int, dict]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token_b64}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"error": raw[:300]}


def cmd_env(_args: argparse.Namespace) -> int:
    cfg = _read_config_env()
    tok_path = ""
    tok_email = ""
    tok_expiry = ""
    try:
        tok_path, tok_data = _find_newest_token()
        tok_email = str(tok_data.get("id_token_email") or "")
        tok_expiry = str((tok_data.get("token") or {}).get("expiry") or "")
    except Exception as e:
        tok_path = f"(error: {e})"
    info = {
        "is_remote_vm": _is_remote_vm(),
        "endpoint": _resolve_endpoint(None),
        "token_file": tok_path,
        "account_email": tok_email,
        "token_expiry": tok_expiry,
        "pwa_label": cfg.get("AGY_PWA_LABEL", ""),
        "wake_url": cfg.get("AGY_REMOTE_WAKE_URL", ""),
        "wake_mode": cfg.get("AGY_REMOTE_WAKE_MODE", ""),
        "keepalive_idle_min": cfg.get("AGY_KEEPALIVE_IDLE_MIN", "0"),
        "keepalive_cascade_id": _resolve_cascade_id(None),
    }
    print(json.dumps(info, indent=2))
    return 0


def cmd_wake(args: argparse.Namespace) -> int:
    cid = _resolve_cascade_id(args.cascade_id)
    if not cid:
        print("error: missing --cascade-id (and none found in env/config.env)", file=sys.stderr)
        return 2
    _, tok_data = _find_newest_token()
    ep = _resolve_endpoint(args.endpoint)
    status, resp = _post_json(f"{ep}/wake", {"cascadeId": cid}, _encode_token(tok_data), args.timeout)
    if "token" in resp:
        resp["token"] = f"<refreshed {len(resp['token'])} chars>"
    print(json.dumps({"httpStatus": status, **resp}, indent=2))
    return 0 if 200 <= status < 300 else 1


def cmd_send(args: argparse.Namespace) -> int:
    cid = _resolve_cascade_id(args.cascade_id)
    if not cid:
        print("error: missing --cascade-id (and none found in env/config.env)", file=sys.stderr)
        return 2
    _, tok_data = _find_newest_token()
    ep = _resolve_endpoint(args.endpoint)
    payload = {"cascadeId": cid, "message": args.message, "timeoutSec": args.remote_timeout}
    status, resp = _post_json(f"{ep}/send", payload, _encode_token(tok_data), args.timeout)
    if "token" in resp:
        resp["token"] = f"<refreshed {len(resp['token'])} chars>"
    print(json.dumps({"httpStatus": status, **resp}, indent=2))
    return 0 if 200 <= status < 300 else 1


def main() -> int:
    p = argparse.ArgumentParser(description="Call hosted secretless remote-agy-call service")
    p.add_argument("--endpoint", help=f"Override endpoint (default: {DEFAULT_ENDPOINT})")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_env = sub.add_parser("env", help="Report local vs Remote VM env, token metadata, and agy-hub config")
    sp_env.set_defaults(func=cmd_env)

    sp_wake = sub.add_parser("wake", help="Wake/keep-alive a Remote VM via /wake")
    sp_wake.add_argument("cascade_id", nargs="?", help="Backend Conversation ID UUID or full v1/... path")
    sp_wake.add_argument("--timeout", type=int, default=45)
    sp_wake.set_defaults(func=cmd_wake)

    sp_send = sub.add_parser("send", help="Send a prompt to a Remote VM conversation via /send")
    sp_send.add_argument("message", help="Prompt text to send")
    sp_send.add_argument("--cascade-id", help="Backend Conversation ID UUID or full v1/... path")
    sp_send.add_argument("--remote-timeout", type=int, default=55)
    sp_send.add_argument("--timeout", type=int, default=95)
    sp_send.set_defaults(func=cmd_send)

    args = p.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
