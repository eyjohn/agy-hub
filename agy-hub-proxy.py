import asyncio
import html
import http.client
import json
import logging
import math
import os
import re
import shutil
import struct
import subprocess
import threading
import zlib
from urllib.parse import urlsplit

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger("agy-hub-proxy")

TARGET_HOST = "127.0.0.1"
TARGET_PORT = int(os.environ.get("TARGET_PORT", "4401"))
LISTEN_PORT = int(os.environ.get("PORT", "4400"))
HUB_SERVICE = os.environ.get("AGY_HUB_SERVICE", "agy-hub.service")
PWA_LABEL = os.environ.get("AGY_PWA_LABEL", "").strip()
PWA_HUE_SHIFT = float(os.environ.get("AGY_PWA_HUE_SHIFT", "0") or "0") % 360.0
_raw_icon_color = os.environ.get("AGY_PWA_ICON_COLOR", "").strip()
PWA_ICON_COLOR = (
    _raw_icon_color.upper()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", _raw_icon_color)
    else ""
)
PWA_FILTER = os.environ.get("AGY_PWA_FILTER", "").strip()
PWA_LOGO_STYLE = os.environ.get("AGY_PWA_LOGO_STYLE", "flat").strip().lower()
if PWA_LOGO_STYLE not in ("flat", "gradient"):
    PWA_LOGO_STYLE = "flat"
APP_NAME = PWA_LABEL or "Antigravity"
APP_DESCRIPTION = (
    f"{PWA_LABEL} Agent Platform" if PWA_LABEL else "Antigravity Agent Platform"
)
CLOUDFLARED_TOKEN = (
    os.environ.get("AGY_CLOUDFLARED_TOKEN") or os.environ.get("TUNNEL_TOKEN") or ""
).strip()
CLOUDFLARED_BIN = os.environ.get("AGY_CLOUDFLARED_BIN", "").strip()
_ver_parts = ["4"]
if PWA_ICON_COLOR:
    _ver_parts.append(f"c{PWA_ICON_COLOR[1:].lower()}")
elif PWA_HUE_SHIFT != 0:
    _ver_parts.append(f"h{PWA_HUE_SHIFT:g}")
if PWA_LOGO_STYLE != "flat":
    _ver_parts.append(PWA_LOGO_STYLE)
_ICON_VERSION = "-".join(_ver_parts)

_csrf_lock = threading.Lock()
_csrf_cache: dict[str, str | None] = {"pid": None, "session_token": None}


def _read_hub_bootstrap_token(pid: str) -> str | None:
    try:
        out = subprocess.check_output(
            [
                "journalctl",
                "--user",
                "-u",
                HUB_SERVICE,
                f"_PID={pid}",
                "-n",
                "30",
                "--no-pager",
                "--output=cat",
            ],
            text=True,
            timeout=2,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Failed to read %s journal for bootstrap token: %s", HUB_SERVICE, exc
        )
        return None

    matches = re.findall(r"#t=([A-Za-z0-9_-]+)", out)
    return matches[-1] if matches else None


def get_hub_session_token() -> str | None:
    """Mint and cache a hub sessionToken per active agy-hub MainPID."""
    try:
        pid = subprocess.check_output(
            ["systemctl", "--user", "show", "-p", "MainPID", "--value", HUB_SERVICE],
            text=True,
            timeout=2,
        ).strip()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to query %s MainPID: %s", HUB_SERVICE, exc)
        return None

    if not pid or pid == "0":
        return None

    with _csrf_lock:
        if _csrf_cache["pid"] == pid and _csrf_cache["session_token"]:
            return _csrf_cache["session_token"]

        bootstrap_token = _read_hub_bootstrap_token(pid)
        if not bootstrap_token:
            return None

        conn = None
        try:
            conn = http.client.HTTPConnection(TARGET_HOST, TARGET_PORT, timeout=5)
            payload = json.dumps({"bootstrapToken": bootstrap_token}).encode("utf-8")
            conn.request(
                "POST",
                "/auth",
                body=payload,
                headers={
                    "Host": "localhost",
                    "Origin": f"http://localhost:{TARGET_PORT}",
                    "Content-Type": "application/json",
                    "Content-Length": str(len(payload)),
                },
            )
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status == 200:
                data = json.loads(raw.decode("utf-8", errors="ignore"))
                session_token = data.get("sessionToken")
                if session_token:
                    _csrf_cache["pid"] = pid
                    _csrf_cache["session_token"] = session_token
                    logger.info(
                        "Minted hub sessionToken for %s (pid=%s)", HUB_SERVICE, pid
                    )
                    return session_token
            logger.warning(
                "Hub /auth failed (pid=%s, status=%d): %s",
                pid,
                resp.status,
                raw.decode("utf-8", errors="ignore")[:200],
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Hub /auth request error (pid=%s): %s", pid, exc)
        finally:
            if conn is not None:
                conn.close()

        return None


REPO_ICONS_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "assets", "icons"
)
CONFIG_ICONS_DIR = os.path.expanduser("~/.config/agy-hub-pwa/icons")

MIME_TYPES = {
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".svg": "image/svg+xml",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def find_icon_file(filename: str):
    for dir_path in (REPO_ICONS_DIR, CONFIG_ICONS_DIR):
        candidate = os.path.join(dir_path, filename)
        if os.path.isfile(candidate):
            return candidate
    return None


def _hue_matrix(deg: float) -> tuple[tuple[float, ...], ...]:
    rad = math.radians(deg)
    c = math.cos(rad)
    s = math.sin(rad)
    return (
        (
            0.213 + c * 0.787 - s * 0.213,
            0.715 - c * 0.715 - s * 0.715,
            0.072 - c * 0.072 + s * 0.928,
        ),
        (
            0.213 - c * 0.213 + s * 0.143,
            0.715 + c * 0.285 + s * 0.140,
            0.072 - c * 0.072 - s * 0.283,
        ),
        (
            0.213 - c * 0.213 - s * 0.787,
            0.715 - c * 0.715 + s * 0.715,
            0.072 + c * 0.928 + s * 0.072,
        ),
    )


def _rotate_rgb(r: int, g: int, b: int, m: tuple[tuple[float, ...], ...]) -> tuple[int, int, int]:
    nr = round(r * m[0][0] + g * m[0][1] + b * m[0][2])
    ng = round(r * m[1][0] + g * m[1][1] + b * m[1][2])
    nb = round(r * m[2][0] + g * m[2][1] + b * m[2][2])
    return (
        0 if nr < 0 else min(nr, 255),
        0 if ng < 0 else min(ng, 255),
        0 if nb < 0 else min(nb, 255),
    )


def shift_svg_hue(svg_text: str, deg: float) -> str:
    if deg % 360.0 == 0:
        return svg_text
    m = _hue_matrix(deg)

    def _repl(match: re.Match[str]) -> str:
        hx = match.group(1)
        r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
        nr, ng, nb = _rotate_rgb(r, g, b, m)
        return f"#{nr:02X}{ng:02X}{nb:02X}"

    return re.sub(r"#([0-9a-fA-F]{6})", _repl, svg_text)


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def shift_png_hue(data: bytes, deg: float) -> bytes:
    """Hue-shift an 8-bit RGB/RGBA non-interlaced PNG using pure stdlib."""
    if deg % 360.0 == 0 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data

    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    idat_parts: list[bytes] = []
    chunks_before: list[tuple[bytes, bytes]] = []
    chunks_after: list[tuple[bytes, bytes]] = []
    seen_idat = False

    while pos < len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        cdata = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(
                ">IIBBBBB", cdata
            )
            if bit_depth != 8 or color_type not in (2, 6) or interlace != 0:
                return data
            chunks_before.append((ctype, cdata))
        elif ctype == b"IDAT":
            seen_idat = True
            idat_parts.append(cdata)
        elif ctype == b"IEND":
            break
        elif not seen_idat:
            chunks_before.append((ctype, cdata))
        else:
            chunks_after.append((ctype, cdata))

    if not idat_parts:
        return data

    bpp = 4 if color_type == 6 else 3
    stride = width * bpp
    raw = zlib.decompress(b"".join(idat_parts))
    rows = bytearray(height * stride)
    src_pos = 0
    for y in range(height):
        flt = raw[src_pos]
        src_pos += 1
        row_start = y * stride
        prev_start = row_start - stride
        for x in range(stride):
            v = raw[src_pos + x]
            a = rows[row_start + x - bpp] if x >= bpp else 0
            b = rows[prev_start + x] if y > 0 else 0
            c = rows[prev_start + x - bpp] if (y > 0 and x >= bpp) else 0
            if flt == 0:
                rows[row_start + x] = v
            elif flt == 1:
                rows[row_start + x] = (v + a) & 0xFF
            elif flt == 2:
                rows[row_start + x] = (v + b) & 0xFF
            elif flt == 3:
                rows[row_start + x] = (v + ((a + b) >> 1)) & 0xFF
            elif flt == 4:
                rows[row_start + x] = (v + _paeth(a, b, c)) & 0xFF
            else:
                return data
        src_pos += stride

    m = _hue_matrix(deg)
    m00, m01, m02 = m[0]
    m10, m11, m12 = m[1]
    m20, m21, m22 = m[2]
    for i in range(0, len(rows), bpp):
        r, g, b = rows[i], rows[i + 1], rows[i + 2]
        if r == g == b:
            continue
        nr = int(r * m00 + g * m01 + b * m02 + 0.5)
        ng = int(r * m10 + g * m11 + b * m12 + 0.5)
        nb = int(r * m20 + g * m21 + b * m22 + 0.5)
        rows[i] = 0 if nr < 0 else min(nr, 255)
        rows[i + 1] = 0 if ng < 0 else min(ng, 255)
        rows[i + 2] = 0 if nb < 0 else min(nb, 255)

    filtered = bytearray()
    for y in range(height):
        filtered.append(0)
        start = y * stride
        filtered.extend(rows[start : start + stride])

    def _pack_chunk(ctype: bytes, cdata: bytes) -> bytes:
        crc = zlib.crc32(ctype + cdata) & 0xFFFFFFFF
        return struct.pack(">I", len(cdata)) + ctype + cdata + struct.pack(">I", crc)

    out = bytearray(b"\x89PNG\r\n\x1a\n")
    for ctype, cdata in chunks_before:
        out.extend(_pack_chunk(ctype, cdata))
    out.extend(_pack_chunk(b"IDAT", zlib.compress(bytes(filtered), 6)))
    for ctype, cdata in chunks_after:
        out.extend(_pack_chunk(ctype, cdata))
    out.extend(_pack_chunk(b"IEND", b""))
    return bytes(out)


def shift_ico_hue(data: bytes, deg: float) -> bytes:
    """Hue-shift PNG-encoded images inside an ICO container."""
    if deg % 360.0 == 0 or len(data) < 6:
        return data
    reserved, typ, count = struct.unpack("<HHH", data[:6])
    if reserved != 0 or typ != 1 or count == 0:
        return data
    header_end = 6 + count * 16
    if len(data) < header_end:
        return data
    entries: list[bytes] = []
    payloads: list[bytes] = []
    offset = header_end
    for i in range(count):
        e = data[6 + i * 16 : 6 + (i + 1) * 16]
        size, old_off = struct.unpack("<II", e[8:16])
        img = data[old_off : old_off + size]
        if img.startswith(b"\x89PNG\r\n\x1a\n"):
            img = shift_png_hue(img, deg)
        entries.append(e[:8] + struct.pack("<II", len(img), offset))
        payloads.append(img)
        offset += len(img)
    return data[:6] + b"".join(entries) + b"".join(payloads)


_icon_cache: dict[str, bytes] = {}
_icon_cache_lock = threading.Lock()


def _parse_hex_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def recolor_png(data: bytes, hex_color: str) -> bytes:
    """Recolor a flat-color 8-bit RGB/RGBA non-interlaced PNG to hex_color."""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data
    tr, tg, tb = _parse_hex_rgb(hex_color)
    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    idat_parts: list[bytes] = []
    chunks_before: list[tuple[bytes, bytes]] = []
    chunks_after: list[tuple[bytes, bytes]] = []
    seen_idat = False
    while pos < len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        cdata = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(
                ">IIBBBBB", cdata
            )
            if bit_depth != 8 or color_type not in (2, 6) or interlace != 0:
                return data
            chunks_before.append((ctype, cdata))
        elif ctype == b"IDAT":
            seen_idat = True
            idat_parts.append(cdata)
        elif ctype == b"IEND":
            break
        elif not seen_idat:
            chunks_before.append((ctype, cdata))
        else:
            chunks_after.append((ctype, cdata))
    if not idat_parts:
        return data

    bpp = 4 if color_type == 6 else 3
    stride = width * bpp
    raw = zlib.decompress(b"".join(idat_parts))
    rows = bytearray(height * stride)
    src_pos = 0
    for y in range(height):
        flt = raw[src_pos]
        src_pos += 1
        row_start = y * stride
        prev_start = row_start - stride
        for x in range(stride):
            v = raw[src_pos + x]
            a = rows[row_start + x - bpp] if x >= bpp else 0
            b = rows[prev_start + x] if y > 0 else 0
            c = rows[prev_start + x - bpp] if (y > 0 and x >= bpp) else 0
            if flt == 0:
                rows[row_start + x] = v
            elif flt == 1:
                rows[row_start + x] = (v + a) & 0xFF
            elif flt == 2:
                rows[row_start + x] = (v + b) & 0xFF
            elif flt == 3:
                rows[row_start + x] = (v + ((a + b) >> 1)) & 0xFF
            elif flt == 4:
                rows[row_start + x] = (v + _paeth(a, b, c)) & 0xFF
            else:
                return data
        src_pos += stride

    for i in range(0, len(rows), bpp):
        r, g, b = rows[i], rows[i + 1], rows[i + 2]
        if bpp == 4 and rows[i + 3] == 0:
            continue
        hi = max(r, g, b)
        lo = min(r, g, b)
        chroma = hi - lo
        if chroma <= 6:
            continue
        # Preserve smooth anti-aliased edge blending against dark bg
        if bpp == 4 and rows[i + 3] < 255:
            rows[i], rows[i + 1], rows[i + 2] = tr, tg, tb
        else:
            t = min(1.0, chroma / 178.0)
            br, bg, bb = 14, 14, 17
            rows[i] = min(255, round(br + (tr - br) * t))
            rows[i + 1] = min(255, round(bg + (tg - bg) * t))
            rows[i + 2] = min(255, round(bb + (tb - bb) * t))

    filtered = bytearray()
    for y in range(height):
        filtered.append(0)
        start = y * stride
        filtered.extend(rows[start : start + stride])

    def _pack_chunk(ctype: bytes, cdata: bytes) -> bytes:
        crc = zlib.crc32(ctype + cdata) & 0xFFFFFFFF
        return struct.pack(">I", len(cdata)) + ctype + cdata + struct.pack(">I", crc)

    out = bytearray(b"\x89PNG\r\n\x1a\n")
    for ctype, cdata in chunks_before:
        out.extend(_pack_chunk(ctype, cdata))
    out.extend(_pack_chunk(b"IDAT", zlib.compress(bytes(filtered), 6)))
    for ctype, cdata in chunks_after:
        out.extend(_pack_chunk(ctype, cdata))
    out.extend(_pack_chunk(b"IEND", b""))
    return bytes(out)


def recolor_ico(data: bytes, hex_color: str) -> bytes:
    if len(data) < 6:
        return data
    reserved, typ, count = struct.unpack("<HHH", data[:6])
    if reserved != 0 or typ != 1 or count == 0:
        return data
    header_end = 6 + count * 16
    if len(data) < header_end:
        return data
    entries: list[bytes] = []
    payloads: list[bytes] = []
    offset = header_end
    for i in range(count):
        e = data[6 + i * 16 : 6 + (i + 1) * 16]
        size, old_off = struct.unpack("<II", e[8:16])
        img = data[old_off : old_off + size]
        if img.startswith(b"\x89PNG\r\n\x1a\n"):
            img = recolor_png(img, hex_color)
        entries.append(e[:8] + struct.pack("<II", len(img), offset))
        payloads.append(img)
        offset += len(img)
    return data[:6] + b"".join(entries) + b"".join(payloads)


def load_icon_bytes(file_path: str, ext: str) -> bytes:
    is_gradient_logo = os.path.basename(file_path) == "logo.png"
    use_hex = bool(PWA_ICON_COLOR) and not is_gradient_logo
    use_hue = (PWA_HUE_SHIFT != 0) and not use_hex
    if (not use_hex and not use_hue) or ext not in (".svg", ".png", ".ico"):
        with open(file_path, "rb") as f:
            return f.read()
    with _icon_cache_lock:
        cached = _icon_cache.get(file_path)
        if cached is not None:
            return cached
    with open(file_path, "rb") as f:
        raw = f.read()
    if ext == ".svg":
        text = raw.decode("utf-8", errors="ignore")
        if use_hex:
            out = re.sub(r"#[0-9a-fA-F]{6}", PWA_ICON_COLOR, text).encode("utf-8")
        else:
            out = shift_svg_hue(text, PWA_HUE_SHIFT).encode("utf-8")
    elif ext == ".png":
        out = recolor_png(raw, PWA_ICON_COLOR) if use_hex else shift_png_hue(raw, PWA_HUE_SHIFT)
    elif ext == ".ico":
        out = recolor_ico(raw, PWA_ICON_COLOR) if use_hex else shift_ico_hue(raw, PWA_HUE_SHIFT)
    else:
        out = raw
    with _icon_cache_lock:
        _icon_cache[file_path] = out
    return out


MANIFEST_DATA = {
    "name": APP_NAME,
    "short_name": APP_NAME,
    "description": APP_DESCRIPTION,
    "id": "/",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "display_override": ["window-controls-overlay", "standalone"],
    "orientation": "any",
    "background_color": "#09090b",
    "theme_color": "#09090b",
    "prefer_related_applications": False,
    "icons": [
        {
            "src": f"/icon-192x192.png?v={_ICON_VERSION}",
            "sizes": "192x192",
            "type": "image/png",
            "purpose": "any",
        },
        {
            "src": f"/icon-maskable-192x192.png?v={_ICON_VERSION}",
            "sizes": "192x192",
            "type": "image/png",
            "purpose": "maskable",
        },
        {
            "src": f"/icon-512x512.png?v={_ICON_VERSION}",
            "sizes": "512x512",
            "type": "image/png",
            "purpose": "any",
        },
        {
            "src": f"/icon-maskable-512x512.png?v={_ICON_VERSION}",
            "sizes": "512x512",
            "type": "image/png",
            "purpose": "maskable",
        },
        {
            "src": f"/apple-touch-icon.png?v={_ICON_VERSION}",
            "sizes": "180x180",
            "type": "image/png",
            "purpose": "any",
        },
        {
            "src": f"/logo.png?v={_ICON_VERSION}",
            "sizes": "540x540",
            "type": "image/png",
            "purpose": "any",
        },
        {
            "src": f"/logo.svg?v={_ICON_VERSION}",
            "sizes": "any",
            "type": "image/svg+xml",
            "purpose": "any",
        },
    ],
}


async def close_writer(writer):
    try:
        writer.close()
        await writer.wait_closed()
    except Exception:  # noqa: BLE001, S110
        pass


SW_SCRIPT = """
self.addEventListener('install', (event) => {
  self.skipWaiting();
});
self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim());
});
self.addEventListener('fetch', (event) => {
  // Pass-through
});
"""

_FAVICON_FILL = (
    PWA_ICON_COLOR
    if PWA_ICON_COLOR
    else (shift_svg_hue("#4285F4", PWA_HUE_SHIFT) if PWA_HUE_SHIFT != 0 else "#4285F4")
)
_FAVICON_FILL_ENC = _FAVICON_FILL.replace("#", "%23")
SVG_DATA_URI = (
    "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' "
    f"viewBox='0 0 113 113'%3E%3Cpath fill='{_FAVICON_FILL_ENC}' "
    "d='M89.6992 93.695C94.3659 97.195 101.366 94.8617 94.9492 88.445C75.6992 69.7783 79.7825 18.445 55.8659 18.445C31.9492 18.445 36.0325 69.7783 16.7825 88.445C9.78251 95.445 17.3658 97.195 22.0325 93.695C40.1159 81.445 38.9492 59.8617 55.8659 59.8617C72.7825 59.8617 71.6159 81.445 89.6992 93.695Z'/%3E%3C/svg%3E"
)
_ESCAPED_APP_NAME = html.escape(APP_NAME, quote=True)

_ACTIVE_FILTER = PWA_FILTER or (
    f"hue-rotate({PWA_HUE_SHIFT:g}deg)" if PWA_HUE_SHIFT != 0 else ""
)
if PWA_LOGO_STYLE == "flat":
    _HUE_STYLE = f"""  svg:has([id$="clip0_6153_71"]) g[mask*="mask0_6153_71"] {{
    display: none;
  }}
  svg:has([id$="clip0_6153_71"]) > g > path {{
    fill: {_FAVICON_FILL};
  }}
"""
else:
    _HUE_STYLE = (
        f"""  svg:has([id$="clip0_6153_71"]) {{
    filter: {_ACTIVE_FILTER};
  }}
"""
        if _ACTIVE_FILTER
        else ""
    )

if PWA_ICON_COLOR or PWA_HUE_SHIFT != 0:
    _HUE_STYLE += f"""  [data-testid="app-icon-new-conversation-button"] svg {{
    color: {_FAVICON_FILL};
  }}
"""

HEAD_INJECTION = f"""<meta name="pwa-adapter" content="agy-hub-proxy" />
<meta name="application-name" content="{_ESCAPED_APP_NAME}" />
<meta name="apple-mobile-web-app-title" content="{_ESCAPED_APP_NAME}" />
<link rel="manifest" href="/manifest.json?v={_ICON_VERSION}" crossorigin="use-credentials" />
<meta name="theme-color" content="#09090b" />
<meta name="mobile-web-app-capable" content="yes" />
<meta name="apple-mobile-web-app-capable" content="yes" />
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
<link rel="apple-touch-icon" href="/apple-touch-icon.png?v={_ICON_VERSION}" />
<link rel="icon" type="image/svg+xml" href="{SVG_DATA_URI}" />
<link rel="icon" type="image/png" sizes="192x192" href="/icon-192x192.png?v={_ICON_VERSION}" />
<link rel="icon" type="image/png" sizes="512x512" href="/icon-512x512.png?v={_ICON_VERSION}" />
<link rel="shortcut icon" href="/favicon.ico?v={_ICON_VERSION}" />
<style>
  @media (display-mode: window-controls-overlay) {{
    body {{ padding-top: env(titlebar-area-height, 33px); }}
  }}
{_HUE_STYLE}</style>
"""

BODY_INJECTION = """<script>
  if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => {
      navigator.serviceWorker.register('/sw.js').catch(err => console.error('SW registration failed:', err));
    });
  }
</script>
"""


async def pipe(reader, writer):
    try:
        while not reader.at_eof():
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except Exception:  # noqa: BLE001, S110
        pass
    finally:
        await close_writer(writer)


async def handle_client(client_reader, client_writer):
    try:
        header_data = b""
        while b"\r\n\r\n" not in header_data:
            chunk = await client_reader.read(4096)
            if not chunk:
                break
            header_data += chunk
            if len(header_data) > 65536:
                break

        if not header_data:
            await close_writer(client_writer)
            return

        header_bytes, _, rest = header_data.partition(b"\r\n\r\n")
        header_lines = header_bytes.split(b"\r\n")
        req_line = header_lines[0].decode("utf-8", errors="ignore")
        parts = req_line.split(" ")
        method = parts[0] if len(parts) > 0 else ""
        raw_path = parts[1] if len(parts) > 1 else ""
        clean_path = urlsplit(raw_path).path
        peer = client_writer.get_extra_info("peername")
        logger.info("%s %s (from %s)", method, raw_path, peer)

        # Extract Origin if present for CORS response headers
        client_origin = None
        for line in header_lines[1:]:
            if line.lower().startswith(b"origin:"):
                client_origin = line.split(b":", 1)[1].strip()
                break

        if client_origin:
            cors_headers = (
                b"Access-Control-Allow-Origin: " + client_origin + b"\r\n"
                b"Access-Control-Allow-Credentials: true\r\n"
                b"Vary: Origin\r\n"
            )
        else:
            cors_headers = b"Access-Control-Allow-Origin: *\r\n"

        if method == "OPTIONS":
            resp = (
                b"HTTP/1.1 204 No Content\r\n"
                b"X-Agy-Hub-Proxy: active\r\n"
                + cors_headers
                + b"Access-Control-Allow-Methods: GET, HEAD, OPTIONS\r\n"
                b"Access-Control-Allow-Headers: *\r\n"
                b"Content-Length: 0\r\n"
                b"Connection: close\r\n\r\n"
            )
            client_writer.write(resp)
            await client_writer.drain()
            await close_writer(client_writer)
            return

        # 1. PWA Manifest
        if clean_path in ("/manifest.json", "/manifest.webmanifest"):
            body = json.dumps(MANIFEST_DATA).encode("utf-8")
            head = (
                b"HTTP/1.1 200 OK\r\n"
                b"X-Agy-Hub-Proxy: active\r\n"
                b"Content-Type: application/manifest+json\r\n"
                + cors_headers
                + b"Cache-Control: no-cache, must-revalidate\r\n"
                b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n"
                b"Connection: close\r\n\r\n"
            )
            client_writer.write(head if method == "HEAD" else head + body)
            await client_writer.drain()
            await close_writer(client_writer)
            return

        # 2. Service Worker
        if clean_path == "/sw.js":
            body = SW_SCRIPT.strip().encode("utf-8")
            head = (
                b"HTTP/1.1 200 OK\r\n"
                b"X-Agy-Hub-Proxy: active\r\n"
                b"Content-Type: application/javascript\r\n"
                + cors_headers
                + b"Cache-Control: no-cache\r\n"
                b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n"
                b"Connection: close\r\n\r\n"
            )
            client_writer.write(head if method == "HEAD" else head + body)
            await client_writer.drain()
            await close_writer(client_writer)
            return

        # 3. Static Icons / Favicon (root-level PWA icons only)
        ext = os.path.splitext(clean_path)[1].lower()
        if clean_path == "/favicon.ico" or (
            os.path.dirname(clean_path) == "/"
            and ext in MIME_TYPES
            and any(
                tag in clean_path for tag in ("icon", "apple-touch", "logo", "favicon")
            )
        ):
            filename = os.path.basename(clean_path)
            file_path = find_icon_file(filename)
            if file_path:
                mime = MIME_TYPES.get(ext, "image/png")
                body = await asyncio.to_thread(load_icon_bytes, file_path, ext)
                head = (
                    b"HTTP/1.1 200 OK\r\n"
                    b"X-Agy-Hub-Proxy: active\r\n"
                    b"Content-Type: "
                    + mime.encode("ascii")
                    + b"\r\n"
                    + cors_headers
                    + b"Cache-Control: no-cache, must-revalidate\r\n"
                    b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n"
                    b"Connection: close\r\n\r\n"
                )
                client_writer.write(head if method == "HEAD" else head + body)
                await client_writer.drain()
                await close_writer(client_writer)
                return

        # 4. HTML Requests (Inject manifest, icons & PWA loader)
        is_upgrade = any(l.lower().startswith(b"upgrade:") for l in header_lines)
        is_html_request = (
            (not is_upgrade)
            and method in ("GET", "HEAD")
            and (
                clean_path in ("/", "/index.html")
                or "." not in os.path.basename(clean_path)
            )
        )

        if is_html_request:

            def fetch_and_inject():
                conn = http.client.HTTPConnection(TARGET_HOST, TARGET_PORT, timeout=10)
                req_headers = {"Host": "localhost", "Accept-Encoding": "identity"}
                for line in header_lines[1:]:
                    if b":" in line:
                        k, v = line.split(b":", 1)
                        k_str = k.decode("latin1", errors="ignore").strip()
                        if k_str.lower() not in (
                            "host",
                            "accept-encoding",
                            "content-length",
                            "connection",
                        ):
                            req_headers[k_str] = v.decode(
                                "latin1", errors="ignore"
                            ).strip()

                conn.request("GET", raw_path, headers=req_headers)
                resp = conn.getresponse()
                raw_body = resp.read()
                conn.close()

                logger.info(
                    "HTML fetch upstream: status=%d, raw_len=%d, path=%s",
                    resp.status,
                    len(raw_body),
                    raw_path,
                )

                content_type = (resp.getheader("Content-Type") or "").lower()
                if "text/html" in content_type:
                    body_text = raw_body.decode("utf-8", errors="ignore")

                    has_csrf = False
                    if '"csrfToken":""' in body_text:
                        session_token = get_hub_session_token()
                        if session_token:
                            body_text = body_text.replace(
                                '"csrfToken":""',
                                f'"csrfToken":{json.dumps(session_token)}',
                                1,
                            )
                            has_csrf = True

                    # Remove upstream placeholder gift box emoji favicon
                    body_text = re.sub(
                        r'<link\s+rel="icon".*?/>',
                        "",
                        body_text,
                        flags=re.DOTALL,
                    )

                    if PWA_LABEL:
                        body_text = re.sub(
                            r"<title>.*?</title>",
                            f"<title>{_ESCAPED_APP_NAME}</title>",
                            body_text,
                            count=1,
                            flags=re.DOTALL | re.IGNORECASE,
                        )

                    if "<head>" in body_text:
                        body_text = body_text.replace(
                            "<head>",
                            "<head>\n    <!-- AGY-HUB-PROXY ACTIVE -->\n    "
                            + HEAD_INJECTION,
                            1,
                        )
                    elif "</head>" in body_text:
                        body_text = body_text.replace(
                            "</head>", HEAD_INJECTION + "</head>", 1
                        )
                    if "</body>" in body_text:
                        body_text = body_text.replace(
                            "</body>", BODY_INJECTION + "</body>", 1
                        )

                    body_bytes = body_text.encode("utf-8")
                    logger.info(
                        "HTML injected: out_len=%d, has_meta=%s, has_csrf=%s",
                        len(body_bytes),
                        "pwa-adapter" in body_text,
                        has_csrf,
                    )
                else:
                    body_bytes = raw_body

                out_headers = [f"HTTP/1.1 {resp.status} {resp.reason}"]
                out_headers.append("X-Agy-Hub-Proxy: active")
                out_headers.append(
                    "Cache-Control: no-store, no-cache, must-revalidate, max-age=0"
                )
                out_headers.append("Pragma: no-cache")
                out_headers.append("Expires: 0")
                for k, v in resp.getheaders():
                    if k.lower() in (
                        "transfer-encoding",
                        "content-length",
                        "content-encoding",
                        "connection",
                        "cache-control",
                    ):
                        continue
                    out_headers.append(f"{k}: {v}")
                out_headers.append(f"Content-Length: {len(body_bytes)}")
                out_headers.append("Connection: close")

                if method == "HEAD":
                    return "\r\n".join(out_headers).encode("utf-8") + b"\r\n\r\n"

                return (
                    "\r\n".join(out_headers).encode("utf-8") + b"\r\n\r\n" + body_bytes
                )

            resp_bytes = await asyncio.to_thread(fetch_and_inject)
            client_writer.write(resp_bytes)
            await client_writer.drain()
            await close_writer(client_writer)
            return

        # 5. Passthrough (RPC, static assets, websockets)
        modified_headers = []
        for line in header_lines:
            lower = line.lower()
            if lower.startswith(b"host:"):
                modified_headers.append(b"Host: localhost")
            elif lower.startswith(b"origin:"):
                # Rewrite Origin so upstream agy accepts WebSocket upgrades from proxy/tunnels
                modified_headers.append(b"Origin: http://localhost:4401")
            elif lower.startswith(b"connection:") and not is_upgrade:
                continue
            else:
                modified_headers.append(line)

        if not is_upgrade:
            modified_headers.append(b"Connection: close")

        forward_header = b"\r\n".join(modified_headers) + b"\r\n\r\n" + rest

        server_reader, server_writer = await asyncio.open_connection(
            TARGET_HOST, TARGET_PORT
        )
        server_writer.write(forward_header)
        await server_writer.drain()

        await asyncio.gather(
            pipe(client_reader, server_writer),
            pipe(server_reader, client_writer),
            return_exceptions=True,
        )

    except Exception:  # noqa: BLE001
        await close_writer(client_writer)


def _resolve_cloudflared_bin() -> str | None:
    if CLOUDFLARED_BIN:
        return CLOUDFLARED_BIN if os.path.isfile(CLOUDFLARED_BIN) and os.access(CLOUDFLARED_BIN, os.X_OK) else None
    found = shutil.which("cloudflared")
    if found:
        return found
    local_bin = os.path.expanduser("~/.local/bin/cloudflared")
    if os.path.isfile(local_bin) and os.access(local_bin, os.X_OK):
        return local_bin
    return None


async def supervise_cloudflared():
    bin_path = _resolve_cloudflared_bin()
    if not bin_path:
        logger.warning(
            "AGY_CLOUDFLARED_TOKEN/TUNNEL_TOKEN is set, but cloudflared binary was not found (checked AGY_CLOUDFLARED_BIN, PATH, ~/.local/bin/cloudflared)."
        )
        return

    env = os.environ.copy()
    env["TUNNEL_TOKEN"] = CLOUDFLARED_TOKEN
    # Keep token off child argv; cloudflared reads TUNNEL_TOKEN from env.
    while True:
        logger.info("Starting bundled cloudflared tunnel (bin=%s)", bin_path)
        proc = await asyncio.create_subprocess_exec(bin_path, "tunnel", "run", env=env)
        try:
            rc = await proc.wait()
            logger.warning("Bundled cloudflared exited with code %s; restarting in 5s", rc)
        except asyncio.CancelledError:
            if proc.returncode is None:
                logger.info("Stopping bundled cloudflared tunnel")
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=5)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
            raise
        await asyncio.sleep(5)


async def main():
    server = await asyncio.start_server(handle_client, "0.0.0.0", LISTEN_PORT)
    logger.info(
        "Antigravity Hub PWA Adapter listening on 0.0.0.0:%d (label=%r, hue_shift=%.1f, cloudflared=%s)",
        LISTEN_PORT,
        APP_NAME,
        PWA_HUE_SHIFT,
        bool(CLOUDFLARED_TOKEN),
    )
    cf_task = asyncio.create_task(supervise_cloudflared()) if CLOUDFLARED_TOKEN else None
    try:
        async with server:
            await server.serve_forever()
    finally:
        if cf_task:
            cf_task.cancel()
            await asyncio.gather(cf_task, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
