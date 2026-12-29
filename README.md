# agy-hub

Minimal Antigravity (`agy` v1.6.2+) Web Hub + PWA Adapter setup for this headless Linux VM.

## Quick Start (Copy-Paste Prompt)
On a fresh host (or an unbound remote session starting in `~`), paste this prompt into your agent:

```text
Clone https://github.com/eyjohn/agy-hub.git to ~/agy-hub (if not already present), read AGENTS.md, and walk me through setting up agy-hub on this host.
```

## Architecture
- `agy-hub.service` — `agy --hub --hub-port 4401 --app_data_dir=antigravity` (`~/.gemini/antigravity/`).
  - Uses `SSH_TTY=1` and `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=true` for file-backed OAuth tokens (no desktop keyring dependency).
  - Uses `TERM=unknown` for non-PTY daemon mode.
  - Waits briefly for `daily-cloudcode-pa.googleapis.com` DNS before starting.
- `agy-hub-proxy.service` — Pure-stdlib Python PWA adapter (`agy-hub-proxy.py`) on `127.0.0.1:4400` (automatically when `AGY_CLOUDFLARED_TOKEN` is set) or `0.0.0.0:4400` otherwise (overridable via `AGY_BIND_HOST`) → `127.0.0.1:4401`.
  - Injects PWA manifest, service worker, and icons (`assets/icons/` / `~/.config/agy-hub-pwa/icons/`).
  - Supports per-host customization via `~/.config/agy-hub-pwa/config.env` (or env vars): `AGY_PWA_LABEL` (manifest `name`/`short_name`/`description`, `<title>`, Apple/app meta tags), `AGY_PWA_ICON_COLOR` (exact `#RRGGBB` override for flat icons/favicon), `AGY_PWA_HUE_SHIFT` (degrees `0`–`360`, fallback hue rotation for icons), `AGY_PWA_FILTER` (CSS filter override for in-app gradient logo, e.g. `hue-rotate(270deg) saturate(0.8) brightness(1.2)`), and `AGY_PWA_LOGO_STYLE` (`flat` default or `gradient` for in-app header logo).
  - Reads `csrfToken` directly from `~/.gemini/antigravity/daemon/hub_4401.json` (falling back to `#t=<token>` `/auth` minting from `journalctl --user -u agy-hub.service`) to mint `sessionToken` and inject it into HTML.
  - Supports optional `AGY_ALLOWED_ORIGINS` enforcement plus automatic `Sec-Fetch-Site: cross-site` request blocking, and rewrites `Host: localhost` and `Origin: http://localhost:4401` for reverse proxies / WebSockets.

## Headless Auth Flow
```bash
# 1. Authenticate via CLI
SSH_TTY=1 AGY_CLI_FORCE_FILE_TOKEN_STORAGE=true agy --app_data_dir=antigravity login --no-browser

# 2. Copy (do NOT move) the token files to the path agy --hub reads
cp -p ~/.gemini/antigravity/antigravity-oauth-token-unified ~/.gemini/jetski-standalone-oauth-token-unified
cp -p ~/.gemini/antigravity/antigravity-oauth-token-unified-session ~/.gemini/jetski-standalone-oauth-token-unified-session
chmod 600 ~/.gemini/jetski-standalone-oauth-token-unified*

# 3. Restart hub and verify both CLI and hub status
systemctl --user restart agy-hub.service
SSH_TTY=1 AGY_CLI_FORCE_FILE_TOKEN_STORAGE=true agy --app_data_dir=antigravity login --status
grep -E 'has_token|get_auth_status' ~/.gemini/antigravity/cli.log | tail -n 5

# Clear saved credentials
SSH_TTY=1 AGY_CLI_FORCE_FILE_TOKEN_STORAGE=true agy --app_data_dir=antigravity logout
```

> **Note (`agy` v1.6.4):**
> - Always pass `--app_data_dir=antigravity` so CLI auth matches `agy-hub.service` (`~/.gemini/antigravity/` instead of `~/.gemini/antigravity-cli/`).
> - CLI login writes `~/.gemini/antigravity/antigravity-oauth-token-unified` (and the 0-byte `-session` file), whereas `agy --hub --app_data_dir=antigravity` reads `~/.gemini/jetski-standalone-oauth-token-unified` (and `-session`) directly under **`~/.gemini/`**—not `~/.gemini/antigravity/`.
> - **Copy, do not move**, the token files so `agy login --status` continues to report signed-in status. Once copied and `agy-hub.service` is restarted, the hub reports `has_token=true` and `valid=true` without needing `~/.config/antigravity/credential-user-scope` or a separate web UI sign-in.
> - **Fallback:** If a future `agy` version still reports `has_token=false`, complete the one-time web UI sign-in by curling the `http://localhost:...` OAuth callback URL locally on the host.

## Fresh Host Install (`agy-hub.service`)
```bash
# 1. Install agy CLI
curl -fsSL https://antigravity.google/cli/install.sh | bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc && source ~/.bashrc

# 2. Clone this repo (default systemd path assumes ~/agy-hub)
git clone https://github.com/eyjohn/agy-hub.git ~/agy-hub
cd ~/agy-hub

# 3. Install and enable the core Web Hub service (with user lingering for boot/headless auto-start)
mkdir -p ~/.config/systemd/user
cp systemd/agy-hub.service ~/.config/systemd/user/
loginctl enable-linger "$USER"   # prefix with sudo if required on your host
systemctl --user daemon-reload
systemctl --user enable --now agy-hub.service
systemctl --user status agy-hub.service
```

## Recommended: Install `agent-ctl`
[`agent-ctl`](https://github.com/eyjohn/agent-ctl) is a zero-dependency Go CLI for managing Antigravity conversations across workspaces and running one-shot model calls against the local hub. It auto-discovers the hub via `~/.gemini/*/daemon/hub_*.json` (override with `--hub-config`). Requires Go.
```bash
git clone https://github.com/eyjohn/agent-ctl.git ~/git/agent-ctl
cd ~/git/agent-ctl
make install   # builds and installs to ~/.local/bin/agent-ctl
ln -sfn "$(pwd)/skill" ~/.gemini/config/skills/agent-ctl   # optional: agent skill
agent-ctl --help
```
Update with `git pull && make install`.

## Optional: PWA Adapter Proxy (`agy-hub-proxy.service`)
Once `agy-hub.service` is running, you can optionally add the Python PWA adapter on port `4400` → `127.0.0.1:4401` (for PWA manifest/icons, per-host branding, and automatic `sessionToken` injection behind a reverse proxy):
```bash
# 1. Install the proxy unit
cp systemd/agy-hub-proxy.service ~/.config/systemd/user/
# Update ExecStart if the repo is cloned somewhere other than ~/agy-hub

# 2. Optional: customize per-host label and icon theme
mkdir -p ~/.config/agy-hub-pwa
cp systemd/config.env.example ~/.config/agy-hub-pwa/config.env

# 3. Enable and start
systemctl --user daemon-reload
systemctl --user enable --now agy-hub-proxy.service
systemctl --user status agy-hub-proxy.service
```

## Optional: Remote Access (Cloudflare Tunnel)
`agy-hub-proxy.py` can optionally run and supervise `cloudflared tunnel run` if `cloudflared` is installed (on `PATH`, at `~/.local/bin/cloudflared`, or via `AGY_CLOUDFLARED_BIN`) and a tunnel token is provided via `AGY_CLOUDFLARED_TOKEN` in `~/.config/agy-hub-pwa/config.env` (`chmod 600`)—or via `systemctl --user import-environment AGY_CLOUDFLARED_TOKEN` before restarting `agy-hub-proxy.service`.

`AGY_CLOUDFLARED_TOKEN` is the only secret env var needed (`agy` stores Google OAuth credentials on disk under `~/.gemini/` and `~/.gemini/antigravity/`). For a separate unit instead of bundling, see `systemd/cloudflared-agy-hub.service.example`.

> Note: Keep port `4400` behind WireGuard / Cloudflare Access SSO (e.g., `<your-domain>`); do not expose it directly to WAN.

## Optional: Remote VM Wake & Activity-Gated Keep-Alive
- **Wake when down (`cloud-wake/`):** Cloud Run launcher loads the OAuth token from Secret Manager, refreshes it via `agy --app_data_dir=antigravity models`, saves back if changed, and calls `POST https://aicode.googleapis.com/v1alpha/remote:ensureEnvironment` (`{"ace": {"cascadeId": "<UUID>"}}`). Use the **backend** UUID from the Remote VM's `Conversation ID` (`v1/default/jetski_remote_agents_3p_devbox/<UUID>`) or the browser `/remote/<UUID>` URL — **not** the web UI's copied conversation ID (which returns `404 NOT_FOUND`). Configure `AGY_REMOTE_WAKE_URL` and `AGY_REMOTE_WAKE_MODE=auto` so the PWA offline splash auto-triggers wake and reloads once up.
- **Keep alive when working (`agy-hub-proxy.py`):** Opt-in, zero-LLM-token background loop that polls the local Language Server (`GetAllCascadeTrajectories`) every 30s and pings `remote:ensureEnvironment` every `AGY_KEEPALIVE_INTERVAL_SEC` (default `240`s) while any trajectory is `CASCADE_RUN_STATUS_RUNNING` or updated within `AGY_KEEPALIVE_IDLE_MIN` minutes (default `0` = disabled). Refreshes the local OAuth token via `agy models` only when expiry is within 5 minutes (or on `401`). `AGY_KEEPALIVE_CASCADE_ID` defaults to `?cascadeId=` parsed from `AGY_REMOTE_WAKE_URL`.
