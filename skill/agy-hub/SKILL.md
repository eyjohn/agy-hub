---
name: agy-hub
description: Inspect the local agy-hub environment (local host vs Antigravity Remote VM) and wake or dispatch messages to Remote VMs via the hosted secretless remote-agy-call endpoint using scripts/agy-remote-call.py.
---

# agy-hub

Use this skill when running inside an `agy-hub` host or Antigravity Remote VM to check environment context or invoke the hosted secretless `remote-agy-call` service (`https://remote-agy-call-411484177170.us-central1.run.app`).

## Check Environment

```bash
python3 ~/.gemini/config/skills/agy-hub/scripts/agy-remote-call.py env
```

Reports `is_remote_vm`, `endpoint`, active OAuth token file/email/expiry (never prints secret values), and `~/.config/agy-hub-pwa/config.env` wake/keep-alive settings.

## Wake / Keep-Alive a Remote VM

Uses `POST /wake` with `Authorization: Bearer <b64-token-json>` (bypasses Remote VM `403 Detected location: ZZ` egress blocks):

```bash
# Uses cascadeId from env/config.env if omitted
python3 ~/.gemini/config/skills/agy-hub/scripts/agy-remote-call.py wake

# Explicit backend UUID or full v1/default/jetski_remote_agents_3p_devbox/<UUID>
python3 ~/.gemini/config/skills/agy-hub/scripts/agy-remote-call.py wake <BACKEND_UUID>
```

> **Important:** Always pass the **backend** UUID (`Conversation ID: v1/default/jetski_remote_agents_3p_devbox/<UUID>` or browser `/remote/<UUID>` URL) — not the web UI's copied conversation ID (which returns `404`).

## Send a Message to a Remote VM

Uses `POST /send` with `Authorization: Bearer <b64-token-json>`:

```bash
python3 ~/.gemini/config/skills/agy-hub/scripts/agy-remote-call.py send "<prompt>" --cascade-id <BACKEND_UUID>
```

## Service Notes
- Hosted endpoint (`remote-agy-call`) is **stateless and secretless** (multi-user; per-request temp dir).
- `agy-hub-proxy.py` shares the single `AGY_REMOTE_WAKE_URL` for both PWA SW offline auto-wake and LS activity-gated keep-alive pings.
- Override endpoint via `--endpoint <url>` or `AGY_REMOTE_CALL_URL`.
