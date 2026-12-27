# agy-hub

Minimal Antigravity (`agy` v1.6.2+) Web Hub + PWA Adapter setup for this headless Linux VM.

## Architecture
- `agy-hub.service` — `agy --hub --hub-port 4401 --app_data_dir=antigravity` (`~/.gemini/antigravity/`).
  - Uses `SSH_TTY=1` for file-backed OAuth tokens (no desktop keyring dependency).
  - Uses `TERM=unknown` for non-PTY daemon mode.
  - Waits briefly for `daily-cloudcode-pa.googleapis.com` DNS before starting.
- `agy-hub-proxy.service` — Pure-stdlib Python PWA adapter (`agy-hub-proxy.py`) on `0.0.0.0:4400` → `127.0.0.1:4401`.
  - Injects PWA manifest, service worker, and icons (`assets/icons/` / `~/.config/agy-hub-pwa/icons/`).
  - Supports per-host customization via `~/.config/agy-hub-pwa/config.env` (or env vars): `AGY_PWA_LABEL` (manifest `name`/`short_name`/`description`, `<title>`, Apple/app meta tags), `AGY_PWA_ICON_COLOR` (exact `#RRGGBB` override for flat icons/favicon), `AGY_PWA_HUE_SHIFT` (degrees `0`–`360`, fallback hue rotation for icons), `AGY_PWA_FILTER` (CSS filter override for in-app gradient logo, e.g. `hue-rotate(270deg) saturate(0.8) brightness(1.2)`), and `AGY_PWA_LOGO_STYLE` (`flat` default or `gradient` for in-app header logo).
  - Mints `sessionToken` from `#t=<token>` in `journalctl --user -u agy-hub.service` and injects it into HTML.
  - Rewrites `Host: localhost` and `Origin: http://localhost:4401` for reverse proxies / WebSockets.

## Headless Auth Flow
```bash
agy login --no-browser   # print Google sign-in URL and paste auth code
agy login --status       # verify auth status
agy logout               # clear saved credentials
```

> **Note (`agy` v1.6.4):**
> - Plain `agy login` writes to `~/.gemini/antigravity-cli/`, whereas `agy-hub.service` uses `--app_data_dir=antigravity` (`~/.gemini/antigravity/`). Pass `--app_data_dir=antigravity` to `agy login` if keeping them separated.
> - Under `SSH_TTY=1` (file-based token storage), `agy --hub` currently does not auto-run `ChainedAuth` on startup to load `antigravity-oauth-token-unified` (unlike `agy login --status` / `agy models`). If the web UI shows signed out, sign in via the web app and `curl` the `http://localhost:...` OAuth callback URL on the host to complete the headless flow.

## Cutover / Service Control
```bash
cp systemd/agy-hub.service systemd/agy-hub-proxy.service ~/.config/systemd/user/
# Optional: customize per-host branding
mkdir -p ~/.config/agy-hub-pwa
cp systemd/config.env.example ~/.config/agy-hub-pwa/config.env
# Enable user lingering so services auto-start without an active login session
sudo loginctl enable-linger "$USER"
systemctl --user daemon-reload
systemctl --user enable --now agy-hub.service agy-hub-proxy.service
systemctl --user status agy-hub.service agy-hub-proxy.service
```

> Update `ExecStart` in `~/.config/systemd/user/agy-hub-proxy.service` if this repo is cloned somewhere other than `~/git/agy-hub`.

## Remote Deployment (Cloudflare Tunnel + Auto-start)
For headless/remote hosts exposed through Cloudflare Tunnel (never commit `TUNNEL_TOKEN`):
```bash
# 1. Install cloudflared (linux/amd64)
mkdir -p ~/.local/bin
curl -fsSL -o ~/.local/bin/cloudflared \
  https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64
chmod +x ~/.local/bin/cloudflared

# 2. Save tunnel token securely (read via env, not CLI args)
mkdir -p ~/.config/cloudflared
umask 077
printf 'TUNNEL_TOKEN=%s\n' '<your-cloudflare-tunnel-token>' > ~/.config/cloudflared/tunnel.env
chmod 600 ~/.config/cloudflared/tunnel.env

# 3. Install and enable the auto-starting user service
cp systemd/cloudflared-agy-hub.service.example ~/.config/systemd/user/cloudflared-agy-hub.service
systemctl --user daemon-reload
systemctl --user enable --now cloudflared-agy-hub.service
systemctl --user status cloudflared-agy-hub.service
```

> Note: Keep port `4400` behind WireGuard / Cloudflare Access SSO (e.g., `<your-domain>`); do not expose it directly to WAN.

