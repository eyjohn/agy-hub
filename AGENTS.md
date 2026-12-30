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
     - `AGY_REMOTE_WAKE_URL`: wake endpoint/URL (auto-defaults to `https://antigravity.google.com/` on Antigravity Remote VMs; `""` elsewhere). For Cloud Run `remote-agy-call`, set `https://remote-agy-call-411484177170.us-central1.run.app/wake?cascadeId=<UUID>` using the **backend** UUID from the Remote VM's `Conversation ID` (`v1/default/jetski_remote_agents_3p_devbox/<UUID>`) or the browser `/remote/<UUID>` URL — **not** the web UI's copied conversation ID (which returns `404 NOT_FOUND` on `remote:ensureEnvironment`).
     - `AGY_REMOTE_WAKE_MODE`: `manual` (default; shows **Wake VM** link + **Retry**) or `auto` (SW fires `POST` with `Authorization: Bearer <b64>` and polls `/` every 2.5s to reload; use `auto` when a non-interactive wake endpoint like `agent-wake` or Cloud Run `remote-agy-call` is configured)
     - `AGY_REMOTE_WAKE_MESSAGE`: optional offline card text override
   - **Keep-alive (optional, Remote VMs)** (`AGY_KEEPALIVE_IDLE_MIN`, `AGY_KEEPALIVE_INTERVAL_SEC`, `AGY_KEEPALIVE_CASCADE_ID`): set `AGY_KEEPALIVE_IDLE_MIN=30` (default `0` = disabled) and `AGY_KEEPALIVE_INTERVAL_SEC=240` to ping `remote:ensureEnvironment` while local LS reports active/recent trajectories. `AGY_KEEPALIVE_CASCADE_ID` defaults to `?cascadeId=` parsed from `AGY_REMOTE_WAKE_URL`.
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

## 4. Install `agy-hub` Skill & Optional `agent-ctl`
1. Install the bundled `agy-hub` skill (for Remote VM env awareness + `agy-remote-call.py` helper):
   ```bash
   mkdir -p ~/.gemini/config/skills
   ln -sfn "$(pwd)/skill/agy-hub" ~/.gemini/config/skills/agy-hub
   chmod +x "$(pwd)/skill/agy-hub/scripts/agy-remote-call.py"
   ```
2. Offer to install `agent-ctl` (https://github.com/eyjohn/agent-ctl) if `command -v agent-ctl` fails: clone to `~/git/agent-ctl`, run `make install` (needs Go; installs to `~/.local/bin`), and optionally `ln -sfn ~/git/agent-ctl/skill ~/.gemini/config/skills/agent-ctl`. See `README.md`.

## 5. Repo Hygiene
- Keep `systemd/*.service` templates host-agnostic.
- Never commit `AGY_CLOUDFLARED_TOKEN` or OAuth token files.
