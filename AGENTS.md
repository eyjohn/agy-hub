# AGENTS.md — `agy-hub` Setup Guide

Instructions for agents helping a user bootstrap `agy-hub` on a Linux host.

## 1. Install `agy` and Core Hub Service
1. Check if `agy` is installed (`command -v agy` / `~/.local/bin/agy`). If missing, install it and ensure `~/.local/bin` is on `PATH`:
   ```bash
   curl -fsSL https://antigravity.google/cli/install.sh | bash
   ```
2. Ensure user `systemd` lingering is enabled for headless/boot auto-start:
   ```bash
   loginctl enable-linger "$USER"
   ```
3. Install and start `systemd/agy-hub.service` under `~/.config/systemd/user/` (keeps `--app_data_dir=antigravity` → `~/.gemini/antigravity/` and sets `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=true`).
4. **Offer to assist the user directly with headless CLI auth (`--no-browser`)**:
   - Offer to run `SSH_TTY=1 AGY_CLI_FORCE_FILE_TOKEN_STORAGE=true ~/.local/bin/agy --app_data_dir=antigravity login --no-browser` on the host for them, paste the printed Google sign-in URL into chat, and feed the authorization code they return back into the waiting process's `stdin` (or let them run the command directly in their own terminal if they prefer).
   - **Copy (do NOT move)** the generated token files from `~/.gemini/antigravity/` to `~/.gemini/` so `agy --hub` picks them up while `agy login --status` keeps working:
     ```bash
     cp -p ~/.gemini/antigravity/antigravity-oauth-token-unified ~/.gemini/jetski-standalone-oauth-token-unified
     cp -p ~/.gemini/antigravity/antigravity-oauth-token-unified-session ~/.gemini/jetski-standalone-oauth-token-unified-session
     chmod 600 ~/.gemini/jetski-standalone-oauth-token-unified*
     ```
     (Check the actual suffix if a future `agy` version changes it; `jetski-standalone-oauth-token<suffix>` must live directly in `~/.gemini/`, not `~/.gemini/antigravity/`.)
   - Restart `agy-hub.service`, verify CLI status with `SSH_TTY=1 AGY_CLI_FORCE_FILE_TOKEN_STORAGE=true ~/.local/bin/agy --app_data_dir=antigravity login --status`, and verify hub status in `~/.gemini/antigravity/cli.log` (`has_token=true`, `valid=true`).
   - **Fallback:** Only if `agy-hub` still reports `has_token=false` after copying the files and restarting, offer to finish the one-time web UI sign-in by having them paste the `http://localhost:...` OAuth redirect URL so you can `curl` it locally on the host.

## 2. Optional: Install PWA Adapter Proxy (`agy-hub-proxy.service`)
Ask the user if they want the optional Python PWA adapter (`127.0.0.1:4400` when using bundled `cloudflared`, or `0.0.0.0:4400` for LAN/WireGuard, configurable via `AGY_BIND_HOST` → `127.0.0.1:4401`). If yes:
1. Copy `systemd/agy-hub-proxy.service` to `~/.config/systemd/user/` and update `ExecStart` if this repo is not cloned at `~/agy-hub` (leave the repo file generic).
2. **Ask the user about per-host customizations** before creating `~/.config/agy-hub-pwa/config.env` (template: `systemd/config.env.example`):
   - **Label / name** (`AGY_PWA_LABEL`) — overrides manifest name, `<title>`, and app meta tags
   - **Icon color** (`AGY_PWA_ICON_COLOR`) — `#RRGGBB` override for flat icons/favicon
   - **Hue shift** (`AGY_PWA_HUE_SHIFT`) — fallback rotation `0`–`360` if no hex color is set
   - **Logo style** (`AGY_PWA_LOGO_STYLE`) — `flat` (default) or `gradient`
   - **Gradient filter** (`AGY_PWA_FILTER`) — CSS filter for the in-app gradient logo (e.g. `grayscale(1) brightness(1.25) contrast(1.1)`)
   - **Wake URL & Mode** (`AGY_REMOTE_WAKE_URL`, `AGY_REMOTE_WAKE_MODE`, `AGY_REMOTE_WAKE_MESSAGE`) — prompt the user for offline auto-wake or infer from context:
     - `AGY_REMOTE_WAKE_URL`: wake endpoint/URL (auto-defaults to `https://antigravity.google.com/` on Antigravity Remote VMs; `""` elsewhere)
     - `AGY_REMOTE_WAKE_MODE`: `manual` (default; shows **Wake VM** link + **Retry**) or `auto` (SW fires `fetch(WAKE_URL, {mode:'no-cors'})` and polls `/` every 2.5s to reload; use `auto` when a non-interactive wake endpoint like `agent-wake` or Cloud Run `remote-agy-wake` is configured)
     - `AGY_REMOTE_WAKE_MESSAGE`: optional offline card text override
3. Enable and start `agy-hub-proxy.service` via `systemctl --user daemon-reload && systemctl --user enable --now agy-hub-proxy.service`.

## 3. Optional: Remote Exposure via Cloudflare Tunnel (`cloudflared`)
Ask the user if they want to expose `agy-hub-proxy` remotely via Cloudflare Tunnel:
- If they don't have a tunnel set up yet, **offer to walk them through setting it up on Cloudflare (free tier)** step by step if needed.
- Once they have a tunnel token and `cloudflared` installed (on `PATH`, at `~/.local/bin/cloudflared`, or via `AGY_CLOUDFLARED_BIN`):
  - `agy-hub-proxy.py` can optionally run and supervise `cloudflared tunnel run` automatically when `AGY_CLOUDFLARED_TOKEN` is set.
  - `AGY_CLOUDFLARED_TOKEN` is the **only** secret env var required (`agy` itself stores Google OAuth credentials on disk).
  - Store it in `~/.config/agy-hub-pwa/config.env` (`chmod 600`)—or run `systemctl --user import-environment AGY_CLOUDFLARED_TOKEN` before restarting `agy-hub-proxy.service` (since `systemd --user` doesn't inherit later shell env vars).
  - Never commit tokens or real `.env` files to git.
  - Keep port `4400` behind WireGuard / Cloudflare Access SSO; do not expose it directly to WAN.

## 4. Recommended: Install `agent-ctl`
Offer to install `agent-ctl` (https://github.com/eyjohn/agent-ctl) if `command -v agent-ctl` fails: clone to `~/git/agent-ctl`, run `make install` (needs Go; installs to `~/.local/bin`), and optionally `ln -sfn ~/git/agent-ctl/skill ~/.gemini/config/skills/agent-ctl`. See `README.md`.

## 5. Antigravity Remote VM Check & Optional Keep-Alive Follow-Up
Check whether this host is running inside an Antigravity Remote VM:
```bash
[ "$(whoami)" = "antigravity" ] && [ -d /opt/antigravity ]
```
If detected, mention the optional **VM keep-alive** pattern from `README.md`:
- Remote conversations each run in their own isolated VM, suspend after ~25 minutes of inactivity, and do not expose the built-in `/schedule` tool. Cloud Automations always start a **fresh, stateless conversation in its own isolated VM** and cannot resume or wake an existing conversation's VM—once a keep-alive stops, this VM suspends after ~25 minutes and stays offline until the user sends a message in **this same conversation**.
- Offer the **2-tier `flash_lite` Supervisor → 90-tick (~6-hour) Worker** pattern in `README.md`: the main chat spawns one `Keep-Alive Supervisor`, which rotates fresh `Keep-Alive Worker (4m)` subagents every 90 `sleep 240` ticks so context stays under ~90k tokens (avoiding quadratic token growth and Day-4 1M-token context exhaustion) without ever waking the main chat.
- Tell the user they can choose either **24/7 continuous keep-alive** (with 6-hour worker recycling) or **run until a stop time** (e.g. `23:00 Europe/London` for the rest of the current session/day, waking this conversation manually next time they need it).
- Do **not** start a keep-alive loop automatically unless the user asks.

## 6. Repo Hygiene
- Keep `systemd/*.service` templates host-agnostic.
- Never print, log, or commit `AGY_CLOUDFLARED_TOKEN` or OAuth token files.
