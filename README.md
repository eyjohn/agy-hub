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

## Cutover / Service Control
```bash
cp systemd/agy-hub.service systemd/agy-hub-proxy.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now agy-hub.service agy-hub-proxy.service
systemctl --user status agy-hub.service agy-hub-proxy.service
```

> Note: Keep port `4400` behind WireGuard / reverse proxy SSO (e.g., `<your-domain>`); do not expose it directly to WAN.
