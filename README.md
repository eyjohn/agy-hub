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
SSH_TTY=1 agy --app_data_dir=antigravity login --no-browser   # print Google sign-in URL and paste auth code
SSH_TTY=1 agy --app_data_dir=antigravity login --status       # verify auth status
SSH_TTY=1 agy --app_data_dir=antigravity logout               # clear saved credentials
```

> **Note (`agy` v1.6.4):**
> - Always pass `--app_data_dir=antigravity` so CLI auth matches `agy-hub.service` (`~/.gemini/antigravity/` instead of `~/.gemini/antigravity-cli/`).
> - On a fresh host with `SSH_TTY=1`, `agy --hub` may still report `has_token=false` after CLI login if `~/.config/antigravity/credential-user-scope` does not exist yet. Completing the web UI login once (using `curl` on the `http://localhost:...` callback URL on headless hosts) creates `~/.config/antigravity/credential-user-scope`, after which `agy --hub --app_data_dir=antigravity` picks up the saved token automatically on restart (`has_token=true`, `valid=true`).

## Fresh Host Install (`agy-hub.service`)
```bash
# 1. Install agy CLI
curl -fsSL https://antigravity.google/cli/install.sh | bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc && source ~/.bashrc

# 2. Clone this repo (default systemd path assumes ~/git/agy-hub)
mkdir -p ~/git && git clone https://github.com/eyjohn/agy-hub.git ~/git/agy-hub
cd ~/git/agy-hub

# 3. Install and enable the core Web Hub service (with user lingering for boot/headless auto-start)
mkdir -p ~/.config/systemd/user
cp systemd/agy-hub.service ~/.config/systemd/user/
sudo loginctl enable-linger "$USER"
systemctl --user daemon-reload
systemctl --user enable --now agy-hub.service
systemctl --user status agy-hub.service
```

## Optional: PWA Adapter Proxy (`agy-hub-proxy.service`)
Once `agy-hub.service` is running, you can optionally add the Python PWA adapter on port `4400` → `127.0.0.1:4401` (for PWA manifest/icons, per-host branding, and automatic `sessionToken` injection behind a reverse proxy):
```bash
# 1. Install the proxy unit
cp systemd/agy-hub-proxy.service ~/.config/systemd/user/
# Update ExecStart if the repo is cloned somewhere other than ~/git/agy-hub

# 2. Optional: customize per-host label and icon theme
mkdir -p ~/.config/agy-hub-pwa
cp systemd/config.env.example ~/.config/agy-hub-pwa/config.env

# 3. Enable and start
systemctl --user daemon-reload
systemctl --user enable --now agy-hub-proxy.service
systemctl --user status agy-hub-proxy.service
```

## Optional: Remote Deployment (Cloudflare Tunnel + Auto-start)
`agy-hub-proxy.py` can optionally run and supervise `cloudflared tunnel run` directly whenever `AGY_CLOUDFLARED_TOKEN` (or `TUNNEL_TOKEN`) is set in `~/.config/agy-hub-pwa/config.env` (never commit the token):
```bash
# 1. Install cloudflared (linux/amd64)
mkdir -p ~/.local/bin
curl -fsSL -o ~/.local/bin/cloudflared \
  https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64
chmod +x ~/.local/bin/cloudflared

# 2. Add the token to ~/.config/agy-hub-pwa/config.env and restrict permissions
#    (Optional: set AGY_CLOUDFLARED_BIN if cloudflared is not in PATH or ~/.local/bin/cloudflared)
printf 'AGY_CLOUDFLARED_TOKEN=%s\n' '<your-cloudflare-tunnel-token>' >> ~/.config/agy-hub-pwa/config.env
chmod 600 ~/.config/agy-hub-pwa/config.env

# 3. Restart the proxy service so it spawns and supervises cloudflared
systemctl --user restart agy-hub-proxy.service
systemctl --user status agy-hub-proxy.service
```

> `AGY_CLOUDFLARED_TOKEN` (or `TUNNEL_TOKEN`) is the only secret env var required (`agy` itself stores Google OAuth credentials on disk under `~/.gemini/antigravity/` and `~/.config/antigravity/`). Because `systemd --user` does not automatically inherit shell env vars set later, prefer keeping the token in `~/.config/agy-hub-pwa/config.env` (`chmod 600`)—or run `systemctl --user import-environment AGY_CLOUDFLARED_TOKEN` before restarting if supplying it from your environment.

If you prefer a separate unit instead of bundling, `systemd/cloudflared-agy-hub.service.example` is also provided (with `TUNNEL_TOKEN` in `~/.config/cloudflared/tunnel.env`).

> Note: Keep port `4400` behind WireGuard / Cloudflare Access SSO (e.g., `<your-domain>`); do not expose it directly to WAN.

