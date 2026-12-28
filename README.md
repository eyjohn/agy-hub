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

## Optional: Antigravity Remote VM Keep-Alive (Template / Reference)
This section is **Antigravity Remote VM–specific** (unlike the general Cloudflare Tunnel setup above). Each Antigravity Remote conversation runs in its own isolated VM and suspends after ~25 minutes of inactivity—activity in another conversation will **not** keep this VM awake, and Remote conversations do not expose the built-in `/schedule` timer tool (only shell commands).

> **Important (no Cloud Automations wakeup):** On Antigravity Web (Remote Agents), Cloud Automations always start a **fresh, stateless conversation in its own isolated VM**—they cannot resume or wake an existing conversation's VM. If the keep-alive stops, this VM suspends after ~25 minutes of inactivity and stays offline until you send a message in **that same conversation**. Choose either:
> - **24/7 continuous keep-alive** (with 6-hour subagent epoch recycling below), OR
> - **Run until a stop time** (e.g. `23:00 Europe/London` for the remainder of the current session/day, waking this conversation manually next time you need it).

### Why recycle workers: avoiding $O(N^2)$ context growth & Day-4 1M crash
A single "never exit" subagent degrades over multi-day runs: each 4-minute tick appends ~600–800 tokens (~250k tokens/day across 360 ticks), inflating cached token burn quadratically and hitting the 1M-token context limit around Day 4.

### Recommended pattern: 2-tier `flash_lite` Supervisor → 90-tick (~6-hour) Worker
1. **Main conversation → `Keep-Alive Supervisor`:** The main conversation spawns **one** `Keep-Alive Supervisor` (`Model: "flash_lite"`, `Workspace: "inherit"`, `TypeName: "self"`) and immediately stops calling tools—so the heavy main conversation is **never** woken up again.
2. **`Keep-Alive Supervisor` → `Keep-Alive Worker (4m)`:** The supervisor (whose own transcript stays tiny at only 4 rotations/day) spawns a `Keep-Alive Worker (4m)` (`Model: "flash_lite"`, `Workspace: "inherit"`, `TypeName: "self"`).
3. **90-tick (~6-hour) warm-cache epochs (`sleep 240`):** Each worker runs **90 iterations (~6 hours)** of `sleep 240` (`WaitMsBeforeAsync: 500`, `NotificationTimeoutSeconds: 300`, `Cwd: "/home/antigravity"`), replying `"OK"` after each wakeup without calling `ls` or `send_message`. This keeps worker context under ~90k tokens while staying inside the 5-minute prompt cache TTL (~90–95% cached read discount).
4. **Clean epoch rotation:** After 90 ticks, the worker exits cleanly with `"EPOCH_DONE"`, waking only `Keep-Alive Supervisor`, which kills the finished worker (`manage_subagents` `Action: "kill"`) and spawns a fresh zero-context `Keep-Alive Worker (4m)` for the next 6-hour epoch.

### Reference prompts (copy-paste into the conversation hosting `agy-hub`)
Paste one of these into the **same conversation** whose VM hosts `agy-hub`.

**24/7 continuous keep-alive (6-hour worker epoch recycling):**
```text
Spawn one `Keep-Alive Supervisor` subagent (`invoke_subagent` with `Model: "flash_lite"`, `Workspace: "inherit"`, `TypeName: "self"`, `Role: "Keep-Alive Supervisor"`) and immediately stop calling tools (never poll it).

Give `Keep-Alive Supervisor` these exact instructions:
- Never inspect files, never run shell commands, and never call `send_message` to your parent conversation (never wake the main chat).
- Spawn one `Keep-Alive Worker (4m)` (`invoke_subagent` with `Model: "flash_lite"`, `Workspace: "inherit"`, `TypeName: "self"`, `Role: "Keep-Alive Worker (4m)"`) and stop calling tools until it finishes an epoch.
- Whenever a worker finishes (`"EPOCH_DONE"` / idle), kill that finished worker (`manage_subagents` with `Action: "kill"` and its `ConversationIds`), immediately spawn a fresh `Keep-Alive Worker (4m)` with the same worker instructions, and stop calling tools.
- Give every `Keep-Alive Worker (4m)` these exact instructions:
  - Do not inspect files, do not run `ls`, and never call `send_message`.
  - Run exactly 90 iterations (~6 hours) of `sleep 240` (`WaitMsBeforeAsync: 500`, `NotificationTimeoutSeconds: 300`, `Cwd: "/home/antigravity"`), stopping tool calls after launching each sleep and replying with just `"OK"` after each wakeup before starting the next `sleep 240`.
  - After tick 90 completes, output `"EPOCH_DONE"` as your final response and stop calling tools (exiting automatically delivers `"EPOCH_DONE"` to `Keep-Alive Supervisor`).
```

**Run until a stop time (e.g. `23:00 Europe/London` for this session; wake the conversation manually next time):**
```text
Spawn one `Keep-Alive Supervisor` subagent (`invoke_subagent` with `Model: "flash_lite"`, `Workspace: "inherit"`, `TypeName: "self"`, `Role: "Keep-Alive Supervisor"`) and immediately stop calling tools (never poll it).

Give `Keep-Alive Supervisor` these exact instructions:
- Never inspect files, never run shell commands, and never call `send_message` to your parent conversation.
- Spawn one `Keep-Alive Worker (4m)` (`invoke_subagent` with `Model: "flash_lite"`, `Workspace: "inherit"`, `TypeName: "self"`, `Role: "Keep-Alive Worker (4m)"`) and stop calling tools until it finishes.
- If the worker finishes with `"STOP_TIME_REACHED"`, kill the worker (`manage_subagents` with `Action: "kill"` and its `ConversationIds`), output `"STOP_TIME_REACHED"`, and stop calling tools without spawning another worker.
- Otherwise, when a worker finishes its 90-tick epoch (`"EPOCH_DONE"`), kill that finished worker (`manage_subagents` with `Action: "kill"` and its `ConversationIds`), immediately spawn a fresh `Keep-Alive Worker (4m)` with the same worker instructions, and stop calling tools.
- Give every `Keep-Alive Worker (4m)` these exact instructions:
  - Do not inspect files, do not run `ls`, and never call `send_message`.
  - Run up to 90 iterations (~6 hours) on a 4-minute cadence: run `if [ "1$(TZ=Europe/London date +%H%M)" -ge 12300 ]; then echo STOP; else sleep 240; fi` (`WaitMsBeforeAsync: 500`, `NotificationTimeoutSeconds: 300`, `Cwd: "/home/antigravity"`), stopping tool calls while waiting.
  - If the command outputs `STOP`, output `"STOP_TIME_REACHED"` as your final response and stop calling tools.
  - Otherwise reply with just `"OK"` after each wakeup and start the next iteration; after iteration 90 completes, output `"EPOCH_DONE"` as your final response and stop calling tools.
```
