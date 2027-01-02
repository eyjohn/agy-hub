import asyncio
import base64
import html
import http.client
import json
import logging
import math
import os
import re
import shutil
import signal
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.request
import zlib
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger("agy-hub-proxy")

TARGET_HOST = "127.0.0.1"
TARGET_PORT = int(os.environ.get("TARGET_PORT", "4401"))
LISTEN_PORT = int(os.environ.get("PORT", "4400"))
HEADER_READ_TIMEOUT = float(os.environ.get("AGY_HEADER_TIMEOUT", "15.0"))
HUB_SERVICE = os.environ.get("AGY_HUB_SERVICE", "agy-hub.service")
AGY_APP_DATA_DIR = (
    os.environ.get("AGY_APP_DATA_DIR", "antigravity").strip() or "antigravity"
)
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
_IS_REMOTE_VM = os.environ.get("USER") == "antigravity" and os.path.isdir("/opt/antigravity")
REMOTE_WAKE_URL = os.environ.get("AGY_REMOTE_WAKE_URL", "").strip() or (
    "https://antigravity.google.com/" if _IS_REMOTE_VM else ""
)
REMOTE_WAKE_MODE = os.environ.get("AGY_REMOTE_WAKE_MODE", "manual").strip().lower()
if REMOTE_WAKE_MODE not in ("auto", "manual"):
    REMOTE_WAKE_MODE = "manual"
REMOTE_WAKE_MESSAGE = os.environ.get("AGY_REMOTE_WAKE_MESSAGE", "").strip()
KEEPALIVE_IDLE_MIN = max(
    0.0, float(os.environ.get("AGY_KEEPALIVE_IDLE_MIN", "0") or "0")
)
KEEPALIVE_INTERVAL_SEC = max(
    30.0, float(os.environ.get("AGY_KEEPALIVE_INTERVAL_SEC", "240") or "240")
)
_raw_keepalive_id = os.environ.get("AGY_KEEPALIVE_CASCADE_ID", "").strip()
if not _raw_keepalive_id and REMOTE_WAKE_URL:
    _wake_qs = parse_qs(urlsplit(REMOTE_WAKE_URL).query)
    _raw_keepalive_id = (
        (_wake_qs.get("cascadeId") or _wake_qs.get("conversationId") or [""])[0]
    ).strip()
KEEPALIVE_CASCADE_ID = _raw_keepalive_id
if PWA_LOGO_STYLE not in ("flat", "gradient"):
    PWA_LOGO_STYLE = "flat"
APP_NAME = PWA_LABEL or "Antigravity"
APP_DESCRIPTION = (
    f"{PWA_LABEL} Agent Platform" if PWA_LABEL else "Antigravity Agent Platform"
)
CLOUDFLARED_TOKEN = os.environ.get("AGY_CLOUDFLARED_TOKEN", "").strip()
CLOUDFLARED_BIN = os.environ.get("AGY_CLOUDFLARED_BIN", "").strip()
_raw_bind_host = (
    os.environ.get("AGY_BIND_HOST", "").strip()
    or os.environ.get("BIND_HOST", "").strip()
)
BIND_HOST = _raw_bind_host or ("127.0.0.1" if CLOUDFLARED_TOKEN else "0.0.0.0")


def _normalize_origin(origin: str) -> str:
    s = origin.strip().rstrip("/")
    if not s or s.lower() == "null":
        return s.lower()
    parsed = urlsplit(s)
    if parsed.scheme and parsed.netloc:
        scheme = parsed.scheme.lower()
        netloc = parsed.netloc.lower()
        if (scheme == "http" and netloc.endswith(":80")) or (
            scheme == "https" and netloc.endswith(":443")
        ):
            netloc = netloc.rsplit(":", 1)[0]
        return f"{scheme}://{netloc}"
    return s.lower()


ALLOWED_ORIGINS: frozenset[str] = frozenset(
    _normalize_origin(o)
    for o in os.environ.get("AGY_ALLOWED_ORIGINS", "").split(",")
    if o.strip()
)


def _origin_matches_hosts(norm_origin: str, host_values: list[str]) -> bool:
    if not norm_origin or norm_origin == "null":
        return False
    for h in host_values:
        if norm_origin in (
            _normalize_origin(f"http://{h}"),
            _normalize_origin(f"https://{h}"),
        ):
            return True
    return False


def _is_loopback_origin(norm_origin: str) -> bool:
    parsed = urlsplit(norm_origin)
    return parsed.scheme in ("http", "https") and parsed.hostname in (
        "localhost",
        "127.0.0.1",
    )


def is_cross_origin_allowed(
    sec_fetch_site: str,
    client_origin: str | None,
    host_values: list[str],
    is_navigation: bool = False,
) -> bool:
    # Top-level GET navigations (links, bookmarks, PWA launch) are legitimately
    # cross-site; only block cross-site subresource/fetch/WebSocket/POST requests
    # that carry a foreign Origin header.
    if sec_fetch_site.lower() == "cross-site" and not is_navigation and client_origin is not None:
        return False
    if client_origin is not None and ALLOWED_ORIGINS:
        norm_origin = _normalize_origin(client_origin)
        if not (
            norm_origin in ALLOWED_ORIGINS
            or _origin_matches_hosts(norm_origin, host_values)
            or _is_loopback_origin(norm_origin)
        ):
            return False
    return True


def build_cors_headers(
    client_origin: str | None, host_values: list[str], sec_fetch_site: str = ""
) -> bytes:
    if not client_origin:
        return b""
    clean_origin = client_origin.strip()
    if not clean_origin or "\r" in clean_origin or "\n" in clean_origin:
        return b""
    norm_origin = _normalize_origin(clean_origin)
    if (
        sec_fetch_site == "same-origin"
        or norm_origin in ALLOWED_ORIGINS
        or _origin_matches_hosts(norm_origin, host_values)
    ):
        return (
            b"Access-Control-Allow-Origin: "
            + clean_origin.encode("latin1", errors="ignore")
            + b"\r\n"
            b"Access-Control-Allow-Credentials: true\r\n"
            b"Vary: Origin\r\n"
        )
    return b""


_ver_parts = ["4"]
if PWA_ICON_COLOR:
    _ver_parts.append(f"c{PWA_ICON_COLOR[1:].lower()}")
elif PWA_HUE_SHIFT != 0:
    _ver_parts.append(f"h{PWA_HUE_SHIFT:g}")
if PWA_LOGO_STYLE != "flat":
    _ver_parts.append(PWA_LOGO_STYLE)
_ICON_VERSION = "-".join(_ver_parts)

_csrf_lock = threading.Lock()
_csrf_cache: dict[str, object] = {
    "pid": None,
    "session_token": None,
    "daemon_key": None,
    "daemon_pid": None,
    "daemon_token": None,
}


def _is_pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read_daemon_hub_token() -> str | None:
    gemini_root = os.path.expanduser("~/.gemini")
    candidate_dirs = list(
        dict.fromkeys([AGY_APP_DATA_DIR, "antigravity", "antigravity-cli"])
    )
    for app_dir in candidate_dirs:
        hub_path = os.path.join(
            gemini_root, app_dir, "daemon", f"hub_{TARGET_PORT}.json"
        )
        try:
            with open(hub_path, "rb") as f:
                raw_bytes = f.read(65536)
        except OSError:
            continue

        file_key = (hub_path, raw_bytes)
        with _csrf_lock:
            cached_pid = _csrf_cache["daemon_pid"]
            cached_token = _csrf_cache["daemon_token"]
            if (
                _csrf_cache["daemon_key"] == file_key
                and isinstance(cached_pid, int)
                and isinstance(cached_token, str)
                and cached_token
                and _is_pid_alive(cached_pid)
            ):
                return cached_token

        try:
            data = json.loads(raw_bytes.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to parse %s: %s", hub_path, exc)
            continue

        if not isinstance(data, dict):
            continue
        http_port = data.get("httpPort")
        if http_port is not None and http_port != TARGET_PORT:
            continue
        pid = data.get("pid")
        if not _is_pid_alive(pid):
            continue
        csrf_token = data.get("csrfToken")
        if not isinstance(csrf_token, str) or not csrf_token.strip():
            continue

        with _csrf_lock:
            prev_pid = _csrf_cache["daemon_pid"]
            prev_token = _csrf_cache["daemon_token"]
            _csrf_cache["daemon_key"] = file_key
            _csrf_cache["daemon_pid"] = pid
            _csrf_cache["daemon_token"] = csrf_token
            if prev_pid != pid or prev_token != csrf_token:
                logger.info(
                    "Loaded hub csrfToken from %s (pid=%d)", hub_path, pid
                )
        return csrf_token

    return None


def _read_hub_bootstrap_token(pid: str) -> str | None:
    try:
        out = subprocess.check_output(
            [
                "journalctl",
                "--user",
                "-u",
                HUB_SERVICE,
                f"_PID={pid}",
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
    """Discover hub csrfToken via daemon/hub_<port>.json or fallback to journalctl + /auth."""
    daemon_token = _read_daemon_hub_token()
    if daemon_token:
        return daemon_token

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
        if _csrf_cache["pid"] == pid and isinstance(
            _csrf_cache["session_token"], str
        ) and _csrf_cache["session_token"]:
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


_WAKE_URL_JS = json.dumps(REMOTE_WAKE_URL)
_WAKE_MODE_JS = json.dumps(REMOTE_WAKE_MODE)
_WAKE_MSG_JS = json.dumps(
    REMOTE_WAKE_MESSAGE
    or (
        "Waking and waiting…"
        if REMOTE_WAKE_MODE == "auto" and REMOTE_WAKE_URL
        else "The host VM appears asleep or unreachable."
    )
)
_APP_NAME_JS = json.dumps(APP_NAME)
_LOGO_URI_JS = json.dumps(
    "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 113 113'%3E%3Cpath fill='"
    + (PWA_ICON_COLOR or "#4285F4").replace("#", "%23")
    + "' d='M89.6992 93.695C94.3659 97.195 101.366 94.8617 94.9492 88.445C75.6992 69.7783 79.7825 18.445 55.8659 18.445C31.9492 18.445 36.0325 69.7783 16.7825 88.445C9.78251 95.445 17.3658 97.195 22.0325 93.695C40.1159 81.445 38.9492 59.8617 55.8659 59.8617C72.7825 59.8617 71.6159 81.445 89.6992 93.695Z'/%3E%3C/svg%3E"
)

_token_b64_lock = threading.Lock()
_token_b64_cache: dict[str, object] = {"sig": None, "b64": ""}


def _get_token_b64() -> str:
    candidates = [
        os.path.expanduser(
            f"~/.gemini/{AGY_APP_DATA_DIR}/antigravity-oauth-token-unified"
        ),
        os.path.expanduser("~/.gemini/jetski-standalone-oauth-token-unified"),
    ]
    best_path = ""
    best_mtime = -1
    best_size = -1
    for p in candidates:
        try:
            st = os.stat(p)
        except OSError:
            continue
        if st.st_size > 0 and st.st_mtime_ns > best_mtime:
            best_path = p
            best_mtime = st.st_mtime_ns
            best_size = st.st_size
    if not best_path:
        return ""
    sig = (best_path, best_mtime, best_size)
    with _token_b64_lock:
        if _token_b64_cache["sig"] == sig:
            return str(_token_b64_cache["b64"])
    try:
        with open(best_path, "rb") as f:
            raw = f.read()
        data = json.loads(raw.decode("utf-8"))
        compact = json.dumps(data, separators=(",", ":")).encode("utf-8")
        b64 = base64.urlsafe_b64encode(compact).decode("ascii").rstrip("=")
    except Exception:  # noqa: BLE001
        return ""
    with _token_b64_lock:
        _token_b64_cache["sig"] = sig
        _token_b64_cache["b64"] = b64
    return b64


_SW_TEMPLATE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "sw.template.js"
)
with open(_SW_TEMPLATE_PATH, "r", encoding="utf-8") as _swf:
    _SW_SCRIPT_TEMPLATE = _swf.read()


def _render_sw_script() -> str:
    wake_token_js = json.dumps(
        _get_token_b64() if ".run.app" in REMOTE_WAKE_URL else ""
    )
    return (
        _SW_SCRIPT_TEMPLATE.replace('"__AGY_WAKE_URL__"', _WAKE_URL_JS)
        .replace('"__AGY_WAKE_MODE__"', _WAKE_MODE_JS)
        .replace('"__AGY_WAKE_MSG__"', _WAKE_MSG_JS)
        .replace('"__AGY_WAKE_TOKEN__"', wake_token_js)
        .replace('"__AGY_APP_NAME__"', _APP_NAME_JS)
        .replace('"__AGY_LOGO_URI__"', _LOGO_URI_JS)
    )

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

_APPLE_ICON_PATH = find_icon_file("apple-touch-icon.png")
if _APPLE_ICON_PATH:
    _APPLE_ICON_HREF = "data:image/png;base64," + base64.b64encode(
        load_icon_bytes(_APPLE_ICON_PATH, ".png")
    ).decode("ascii")
else:
    _APPLE_ICON_HREF = f"/apple-touch-icon.png?v={_ICON_VERSION}"

HEAD_INJECTION = f"""<meta name="pwa-adapter" content="agy-hub-proxy" />
<meta name="application-name" content="{_ESCAPED_APP_NAME}" />
<meta name="apple-mobile-web-app-title" content="{_ESCAPED_APP_NAME}" />
<link rel="manifest" href="/manifest.json?v={_ICON_VERSION}" crossorigin="use-credentials" />
<meta name="theme-color" content="#09090b" />
<meta name="mobile-web-app-capable" content="yes" />
<meta name="apple-mobile-web-app-capable" content="yes" />
<meta name="apple-mobile-web-app-status-bar-style" content="black" />
<link rel="apple-touch-icon" href="{_APPLE_ICON_HREF}" />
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

_TOKEN_SEED_JS = (
    """
      fetch('/_proxy/token', { cache: 'no-store' })
        .then(r => r.ok ? r.json() : null)
        .then(d => { if (d && d.token) try { localStorage.setItem('agy_wake_token', d.token); } catch (_) {} })
        .catch(() => {});"""
    if ".run.app" in REMOTE_WAKE_URL
    else ""
)

_RESUME_WAKE_JS = (
    f"""<script>
(() => {{
  if (new URLSearchParams(location.search).has('no-sw')) return;
  const WAKE_URL = {_WAKE_URL_JS};
  const APP_NAME = {_APP_NAME_JS};
  const LOGO_URI = {_LOGO_URI_JS};
  const MAX_POLLS = 36;
  let probing = false;
  let waking = false;
  let pollTimer = null;

  function isAuthRedirect(r) {{
    return r.type === 'opaqueredirect' || r.status === 401 || r.status === 403 || !!r.headers.get('cf-access-aud');
  }}

  function isHealthy(r) {{
    return r.ok && r.headers.get('X-Agy-Hub-Proxy') === 'active';
  }}

  async function probe() {{
    return fetch('/', {{
      method: 'HEAD',
      cache: 'no-store',
      credentials: 'same-origin',
      redirect: 'manual',
      signal: AbortSignal.timeout ? AbortSignal.timeout(4000) : undefined,
    }});
  }}

  function showWakeOverlay() {{
    if (document.getElementById('agy-resume-overlay')) return document.getElementById('agy-resume-msg');
    const ov = document.createElement('div');
    ov.id = 'agy-resume-overlay';
    ov.style.cssText = 'position:fixed;inset:0;z-index:2147483647;display:grid;place-items:center;background:#0a0a0a;color:#fafafa;font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;padding:20px;text-align:center';
    ov.innerHTML = `<div style="max-width:400px;width:100%;padding:24px;text-align:center;box-sizing:border-box"><div style="display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px;margin-bottom:14px"><img src="${{LOGO_URI}}" alt="" style="display:block;width:56px;height:56px;margin:0 auto" /><span style="font-size:16px;font-weight:600;letter-spacing:-.01em">${{APP_NAME}}</span></div><p id="agy-resume-msg" style="margin:0 0 18px;color:#a1a1aa">Waking VM…</p><div id="agy-resume-actions" style="display:flex;gap:8px;flex-wrap:wrap;justify-content:center"><button id="agy-resume-retry" style="display:none;appearance:none;border:0;border-radius:8px;padding:9px 14px;font:500 13px/1 inherit;cursor:pointer;background:#fafafa;color:#0a0a0a">Retry</button><button id="agy-resume-bypass" style="appearance:none;border:0;border-radius:8px;padding:9px 14px;font:500 13px/1 inherit;cursor:pointer;background:#262626;color:#fafafa">Open anyway</button></div></div>`;
    document.body.appendChild(ov);
    const retryBtn = document.getElementById('agy-resume-retry');
    retryBtn.addEventListener('click', () => {{
      retryBtn.style.display = 'none';
      const msgEl = document.getElementById('agy-resume-msg');
      if (msgEl) msgEl.textContent = 'Waking VM…';
      startWake();
    }});
    const btn = document.getElementById('agy-resume-bypass');
    btn.addEventListener('click', () => {{
      if (pollTimer) {{ clearInterval(pollTimer); pollTimer = null; }}
      waking = false;
      btn.disabled = true;
      btn.textContent = 'Opening…';
      const u = new URL(location.href);
      u.searchParams.set('no-sw', '1');
      setTimeout(() => {{ btn.disabled = false; btn.textContent = 'Open anyway'; }}, 5000);
      location.replace(u.toString());
    }});
    return document.getElementById('agy-resume-msg');
  }}

  function startWake() {{
    if (waking || document.visibilityState !== 'visible') return;
    waking = true;
    const msgEl = showWakeOverlay();
    const retryBtn = document.getElementById('agy-resume-retry');
    if (retryBtn) retryBtn.style.display = 'none';
    if (msgEl) msgEl.textContent = 'Waking VM…';
    let tok = '';
    try {{ tok = localStorage.getItem('agy_wake_token') || ''; }} catch (_) {{}}
    const wakeReq = tok
      ? fetch(WAKE_URL, {{ method: 'POST', cache: 'no-store', headers: {{ 'Authorization': 'Bearer ' + tok }} }})
          .then(r => r.json().catch(() => null))
          .then(d => {{ if (d && d.token) try {{ localStorage.setItem('agy_wake_token', d.token); }} catch (_) {{}} }})
      : fetch(WAKE_URL, {{ mode: 'no-cors', cache: 'no-store' }});
    wakeReq.catch(() => {{}}).finally(() => {{ if (msgEl && waking) msgEl.textContent = 'Waiting for host…'; }});
    let checking = false;
    let polls = 0;
    pollTimer = setInterval(() => {{
      if (document.visibilityState !== 'visible' || checking) return;
      if (polls >= MAX_POLLS) {{
        clearInterval(pollTimer);
        pollTimer = null;
        waking = false;
        if (msgEl) msgEl.textContent = 'Host did not respond.';
        if (retryBtn) retryBtn.style.display = 'inline-flex';
        return;
      }}
      checking = true;
      polls += 1;
      if (msgEl && msgEl.textContent.startsWith('Waiting')) msgEl.textContent = 'Waiting for host… (' + polls + ')';
      probe().then(r => {{
        if (isAuthRedirect(r) || isHealthy(r)) location.reload();
        else checking = false;
      }}).catch(() => {{ checking = false; }});
    }}, 2500);
  }}

  function checkNow() {{
    if (document.visibilityState !== 'visible' || probing || waking) return;
    probing = true;
    probe().then(r => {{
      if (isAuthRedirect(r)) location.reload();
      else if (!isHealthy(r)) startWake();
    }}).catch(() => startWake()).finally(() => {{ probing = false; }});
  }}

  document.addEventListener('visibilitychange', () => {{
    if (document.visibilityState === 'visible') checkNow();
  }});
  window.addEventListener('pageshow', (e) => {{
    if (e.persisted && document.visibilityState === 'visible') checkNow();
  }});
  window.addEventListener('online', () => {{
    if (document.visibilityState === 'visible') checkNow();
  }});
}})();
</script>
"""
    if REMOTE_WAKE_URL and REMOTE_WAKE_MODE == "auto"
    else ""
)

BODY_INJECTION = f"""<script>
  if ('serviceWorker' in navigator) {{
    window.addEventListener('load', () => {{
      navigator.serviceWorker.register('/sw.js', {{ updateViaCache: 'none' }}).catch(err => console.error('SW registration failed:', err));{_TOKEN_SEED_JS}
    }});
  }}
</script>
{_RESUME_WAKE_JS}"""


async def pipe(reader, writer, *, propagate_eof: bool = True):
    try:
        while not reader.at_eof():
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
        if propagate_eof and writer.can_write_eof():
            try:
                writer.write_eof()
            except Exception:  # noqa: BLE001, S110
                pass
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001, S110
        pass


async def send_bad_gateway(client_writer, method: str = "GET") -> None:
    body = b"502 Bad Gateway: upstream agy-hub is unreachable.\n"
    head = (
        b"HTTP/1.1 502 Bad Gateway\r\n"
        b"X-Agy-Hub-Proxy: active\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n"
        b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n"
        b"Connection: close\r\n\r\n"
    )
    try:
        client_writer.write(head if method == "HEAD" else head + body)
        await client_writer.drain()
    except Exception:  # noqa: BLE001, S110
        pass
    await close_writer(client_writer)


async def handle_client(client_reader, client_writer):
    try:
        raw_buf = bytearray()

        async def _read_header_bytes() -> None:
            while b"\r\n\r\n" not in raw_buf:
                chunk = await client_reader.read(4096)
                if not chunk:
                    break
                raw_buf.extend(chunk)
                if len(raw_buf) > 65536:
                    break

        try:
            await asyncio.wait_for(_read_header_bytes(), timeout=HEADER_READ_TIMEOUT)
        except TimeoutError:
            if raw_buf:
                try:
                    client_writer.write(
                        b"HTTP/1.1 408 Request Timeout\r\n"
                        b"X-Agy-Hub-Proxy: active\r\n"
                        b"Content-Length: 0\r\n"
                        b"Connection: close\r\n\r\n"
                    )
                    await client_writer.drain()
                except Exception:  # noqa: BLE001, S110
                    pass
            await close_writer(client_writer)
            return

        if not raw_buf:
            await close_writer(client_writer)
            return

        if b"\r\n\r\n" not in raw_buf:
            if len(raw_buf) > 65536:
                try:
                    client_writer.write(
                        b"HTTP/1.1 431 Request Header Fields Too Large\r\n"
                        b"X-Agy-Hub-Proxy: active\r\n"
                        b"Content-Length: 0\r\n"
                        b"Connection: close\r\n\r\n"
                    )
                    await client_writer.drain()
                except Exception:  # noqa: BLE001, S110
                    pass
            await close_writer(client_writer)
            return

        header_data = bytes(raw_buf)
        header_bytes, _, rest = header_data.partition(b"\r\n\r\n")
        header_lines = header_bytes.split(b"\r\n")
        req_line = header_lines[0].decode("utf-8", errors="ignore")
        parts = req_line.split(" ")
        method = parts[0] if len(parts) > 0 else ""
        raw_path = parts[1] if len(parts) > 1 else ""
        parsed_url = urlsplit(raw_path)
        clean_path = parsed_url.path
        raw_query = parsed_url.query
        peer = client_writer.get_extra_info("peername")
        logger.info("%s %s (from %s)", method, raw_path, peer)

        sec_fetch_site = ""
        sec_fetch_dest = ""
        accept_parts: list[str] = []
        client_origin: str | None = None
        host_values: list[str] = []
        ac_req_headers = ""
        is_upgrade = False
        sec_fetch_mode = ""

        for line in header_lines[1:]:
            if b":" not in line:
                continue
            k_bytes, v_bytes = line.split(b":", 1)
            k_low = k_bytes.strip().lower()
            v_str = v_bytes.decode("latin1", errors="ignore").strip()
            if k_low == b"sec-fetch-site":
                sec_fetch_site = v_str.lower()
            elif k_low == b"sec-fetch-dest":
                sec_fetch_dest = v_str.lower()
            elif k_low == b"sec-fetch-mode":
                sec_fetch_mode = v_str.lower()
            elif k_low == b"accept":
                accept_parts.append(v_str.lower())
            elif k_low == b"origin":
                if client_origin is None:
                    client_origin = v_str
            elif k_low in (b"host", b"x-forwarded-host"):
                for h in v_str.split(","):
                    h_clean = h.strip()
                    if h_clean:
                        host_values.append(h_clean)
            elif k_low == b"access-control-request-headers":
                ac_req_headers = v_str
            elif k_low == b"upgrade" and v_str:
                is_upgrade = True

        accept_val = ", ".join(accept_parts)

        is_navigation = (
            method in ("GET", "HEAD")
            and not is_upgrade
            and sec_fetch_mode == "navigate"
            and sec_fetch_dest == "document"
        )
        if not is_cross_origin_allowed(
            sec_fetch_site, client_origin, host_values, is_navigation
        ):
            logger.warning(
                "Blocked cross-origin request: %s %s (origin=%r, sec_fetch_site=%r, hosts=%r)",
                method,
                raw_path,
                client_origin,
                sec_fetch_site,
                host_values,
            )
            client_writer.write(
                b"HTTP/1.1 403 Forbidden\r\n"
                b"X-Agy-Hub-Proxy: active\r\n"
                b"Content-Length: 0\r\n"
                b"Connection: close\r\n\r\n"
            )
            await client_writer.drain()
            await close_writer(client_writer)
            return

        cors_headers = build_cors_headers(
            client_origin, host_values, sec_fetch_site
        )

        if method == "OPTIONS":
            allow_headers = (
                ac_req_headers
                if (
                    cors_headers
                    and ac_req_headers
                    and "\r" not in ac_req_headers
                    and "\n" not in ac_req_headers
                )
                else "*"
            )
            resp = (
                b"HTTP/1.1 204 No Content\r\n"
                b"X-Agy-Hub-Proxy: active\r\n"
                + cors_headers
                + b"Access-Control-Allow-Methods: GET, HEAD, POST, OPTIONS\r\n"
                + f"Access-Control-Allow-Headers: {allow_headers}\r\n".encode(
                    "latin1", errors="ignore"
                )
                + b"Content-Length: 0\r\n"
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

        # 2. Service Worker & Cached Wake Token
        if clean_path == "/_proxy/token":
            body = json.dumps({"token": _get_token_b64()}).encode("utf-8")
            head = (
                b"HTTP/1.1 200 OK\r\n"
                b"X-Agy-Hub-Proxy: active\r\n"
                b"Content-Type: application/json\r\n"
                + cors_headers
                + b"Cache-Control: no-store\r\n"
                b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n"
                b"Connection: close\r\n\r\n"
            )
            client_writer.write(head if method == "HEAD" else head + body)
            await client_writer.drain()
            await close_writer(client_writer)
            return

        if clean_path == "/sw.js":
            body = _render_sw_script().strip().encode("utf-8")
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
                icon_cache_control = (
                    b"Cache-Control: public, max-age=86400\r\n"
                    if "v=" in raw_query
                    else b"Cache-Control: no-cache, must-revalidate\r\n"
                )
                head = (
                    b"HTTP/1.1 200 OK\r\n"
                    b"X-Agy-Hub-Proxy: active\r\n"
                    b"Content-Type: "
                    + mime.encode("ascii")
                    + b"\r\n"
                    + cors_headers
                    + icon_cache_control
                    + b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n"
                    b"Connection: close\r\n\r\n"
                )
                client_writer.write(head if method == "HEAD" else head + body)
                await client_writer.drain()
                await close_writer(client_writer)
                return

        # 4. HTML Requests (Inject manifest, icons & PWA loader)
        is_html_request = (
            (not is_upgrade)
            and method in ("GET", "HEAD")
            and (
                clean_path in ("/", "/index.html")
                or clean_path.startswith(("/c/", "/remote/"))
                or (
                    "." not in os.path.basename(clean_path.rstrip("/"))
                    and (
                        "text/html" in accept_val
                        or sec_fetch_dest == "document"
                        or sec_fetch_mode == "navigate"
                    )
                )
            )
        )

        if is_html_request:

            def fetch_and_inject():
                conn = http.client.HTTPConnection(TARGET_HOST, TARGET_PORT, timeout=10)
                try:
                    req_headers = {"Host": "localhost", "Accept-Encoding": "identity"}
                    for line in header_lines[1:]:
                        if b":" in line:
                            k, v = line.split(b":", 1)
                            k_str = k.decode("latin1", errors="ignore").strip()
                            k_low = k_str.lower()
                            if k_low in (
                                "host",
                                "accept-encoding",
                                "content-length",
                                "connection",
                            ):
                                continue
                            if k_low == "origin":
                                req_headers["Origin"] = (
                                    f"http://localhost:{TARGET_PORT}"
                                )
                            else:
                                req_headers[k_str] = v.decode(
                                    "latin1", errors="ignore"
                                ).strip()

                    conn.request("GET", raw_path, headers=req_headers)
                    resp = conn.getresponse()
                    raw_body = resp.read()
                    resp_status = resp.status
                    resp_reason = resp.reason
                    resp_headers = resp.getheaders()
                    content_type = (resp.getheader("Content-Type") or "").lower()
                finally:
                    conn.close()

                logger.info(
                    "HTML fetch upstream: status=%d, raw_len=%d, path=%s",
                    resp_status,
                    len(raw_body),
                    raw_path,
                )

                is_html_resp = "text/html" in content_type
                if is_html_resp:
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

                    # Ensure viewport-fit=cover for iOS standalone PWA safe-area sizing
                    if "viewport-fit=cover" not in body_text:
                        body_text = re.sub(
                            r'(<meta\s+name="viewport"\s+content="[^"]*)"',
                            r'\1, viewport-fit=cover"',
                            body_text,
                            count=1,
                            flags=re.IGNORECASE,
                        )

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

                out_headers = [f"HTTP/1.1 {resp_status} {resp_reason}"]
                out_headers.append("X-Agy-Hub-Proxy: active")
                skip_headers = {
                    "transfer-encoding",
                    "content-length",
                    "content-encoding",
                    "connection",
                }
                if is_html_resp:
                    out_headers.append(
                        "Cache-Control: no-store, no-cache, must-revalidate, max-age=0"
                    )
                    out_headers.append("Pragma: no-cache")
                    out_headers.append("Expires: 0")
                    skip_headers.update({"cache-control", "pragma", "expires"})
                for k, v in resp_headers:
                    if k.lower() in skip_headers:
                        continue
                    out_headers.append(f"{k}: {v}")
                out_headers.append(f"Content-Length: {len(body_bytes)}")
                out_headers.append("Connection: close")

                if method == "HEAD":
                    return "\r\n".join(out_headers).encode("utf-8") + b"\r\n\r\n"

                return (
                    "\r\n".join(out_headers).encode("utf-8") + b"\r\n\r\n" + body_bytes
                )

            try:
                resp_bytes = await asyncio.to_thread(fetch_and_inject)
            except (OSError, TimeoutError, http.client.HTTPException) as exc:
                logger.warning(
                    "Upstream error during HTML fetch (%s %s): %s",
                    method,
                    raw_path,
                    exc,
                )
                await send_bad_gateway(client_writer, method=method)
                return

            client_writer.write(resp_bytes)
            await client_writer.drain()
            await close_writer(client_writer)
            return

        # 5. Passthrough (RPC, static assets, websockets)
        upstream_origin_hdr = (
            f"Origin: http://localhost:{TARGET_PORT}".encode("ascii")
        )
        modified_headers = []
        for line in header_lines:
            lower = line.lower()
            if lower.startswith(b"host:"):
                modified_headers.append(b"Host: localhost")
            elif lower.startswith(b"origin:"):
                # Rewrite Origin so upstream agy accepts WebSocket upgrades from proxy/tunnels
                modified_headers.append(upstream_origin_hdr)
            elif lower.startswith(b"connection:") and not is_upgrade:
                continue
            else:
                modified_headers.append(line)

        if not is_upgrade:
            modified_headers.append(b"Connection: close")

        forward_header = b"\r\n".join(modified_headers) + b"\r\n\r\n" + rest

        try:
            server_reader, server_writer = await asyncio.open_connection(
                TARGET_HOST, TARGET_PORT
            )
            server_writer.write(forward_header)
            await server_writer.drain()
        except (OSError, TimeoutError) as exc:
            logger.warning(
                "Upstream connection failed (%s %s): %s", method, raw_path, exc
            )
            await send_bad_gateway(client_writer, method=method)
            return

        c2s_task = asyncio.create_task(
            pipe(client_reader, server_writer, propagate_eof=True)
        )
        s2c_task = asyncio.create_task(
            pipe(server_reader, client_writer, propagate_eof=is_upgrade)
        )
        try:
            done, _ = await asyncio.wait(
                {c2s_task, s2c_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if s2c_task in done:
                if not is_upgrade:
                    try:
                        await client_writer.drain()
                    except Exception:  # noqa: BLE001, S110
                        pass
                    await close_writer(client_writer)
                    if not c2s_task.done():
                        c2s_task.cancel()
                        await asyncio.gather(c2s_task, return_exceptions=True)
                else:
                    if not c2s_task.done():
                        try:
                            await asyncio.wait_for(c2s_task, timeout=2.0)
                        except (TimeoutError, Exception):  # noqa: BLE001
                            if not c2s_task.done():
                                c2s_task.cancel()
                                await asyncio.gather(
                                    c2s_task, return_exceptions=True
                                )
            else:
                if not is_upgrade:
                    await s2c_task
                else:
                    if not s2c_task.done():
                        try:
                            await asyncio.wait_for(s2c_task, timeout=2.0)
                        except (TimeoutError, Exception):  # noqa: BLE001
                            if not s2c_task.done():
                                s2c_task.cancel()
                                await asyncio.gather(
                                    s2c_task, return_exceptions=True
                                )
        finally:
            for t in (c2s_task, s2c_task):
                if not t.done():
                    t.cancel()
            await asyncio.gather(c2s_task, s2c_task, return_exceptions=True)
            await close_writer(server_writer)
            await close_writer(client_writer)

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
            "AGY_CLOUDFLARED_TOKEN is set, but cloudflared binary was not found (checked AGY_CLOUDFLARED_BIN, PATH, ~/.local/bin/cloudflared)."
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


def _parse_rfc3339(value: object) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    m = re.match(r"^(.+\.\d{6})\d+([+-]\d\d:\d\d)$", s)
    if m:
        s = m.group(1) + m.group(2)
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _check_ls_activity(idle_sec: float) -> tuple[bool, str]:
    csrf_token = _read_daemon_hub_token()
    if not csrf_token:
        return False, "no-csrf"
    req = urllib.request.Request(
        f"http://{TARGET_HOST}:{TARGET_PORT}/exa.language_server_pb.LanguageServerService/GetAllCascadeTrajectories",
        data=b"{}",
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-codeium-csrf-token": csrf_token,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        logger.debug("Keep-alive LS check failed: %s", exc)
        return False, "ls-error"

    summaries = data.get("trajectorySummaries")
    if not isinstance(summaries, dict) or not summaries:
        return False, "no-trajectories"

    now = time.time()
    latest_ts: float | None = None
    for summary in summaries.values():
        if not isinstance(summary, dict):
            continue
        if summary.get("status") == "CASCADE_RUN_STATUS_RUNNING":
            return True, "running"
        for field in ("lastModifiedTime", "lastUserInputTime"):
            ts = _parse_rfc3339(summary.get(field))
            if ts is not None and (latest_ts is None or ts > latest_ts):
                latest_ts = ts

    if latest_ts is not None and (now - latest_ts) < idle_sec:
        return True, f"updated {int(max(0.0, now - latest_ts))}s ago"
    return False, "idle"


def _resolve_agy_bin() -> str:
    found = shutil.which("agy")
    if found:
        return found
    local_bin = os.path.expanduser("~/.local/bin/agy")
    return local_bin if os.path.isfile(local_bin) else "agy"


def _refresh_oauth_token(token_path: str) -> str | None:
    env = os.environ.copy()
    env["SSH_TTY"] = "1"
    env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "true"
    try:
        subprocess.run(
            [_resolve_agy_bin(), f"--app_data_dir={AGY_APP_DATA_DIR}", "models"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=25,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Keep-alive token refresh failed: %s", exc)
        return None
    return _read_oauth_access_token(token_path, refresh_if_needed=False)


def _read_oauth_access_token(token_path: str, refresh_if_needed: bool = True) -> str | None:
    try:
        with open(token_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except OSError:
        return _refresh_oauth_token(token_path) if refresh_if_needed else None
    except ValueError:
        return _refresh_oauth_token(token_path) if refresh_if_needed else None

    tok = data.get("token") if isinstance(data, dict) else None
    if not isinstance(tok, dict):
        return _refresh_oauth_token(token_path) if refresh_if_needed else None

    access_token = tok.get("access_token")
    expiry_ts = _parse_rfc3339(tok.get("expiry"))
    if (
        refresh_if_needed
        and (
            not isinstance(access_token, str)
            or not access_token
            or expiry_ts is None
            or expiry_ts < time.time() + 300
        )
    ):
        return _refresh_oauth_token(token_path)
    return access_token if isinstance(access_token, str) and access_token else None


def _send_keepalive_ping(cascade_id: str) -> None:
    if REMOTE_WAKE_URL and ".run.app" in REMOTE_WAKE_URL:
        tok_b64 = _get_token_b64()
        headers = {"Content-Type": "application/json"}
        if tok_b64:
            headers["Authorization"] = f"Bearer {tok_b64}"
        req = urllib.request.Request(
            REMOTE_WAKE_URL,
            data=json.dumps({"cascadeId": cascade_id}).encode("utf-8"),
            method="POST",
            headers=headers,
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                logger.info("Keep-alive cloud-wake ok (status=%d)", resp.status)
        except urllib.error.HTTPError as exc:
            logger.warning("Keep-alive cloud-wake failed (status=%d)", exc.code)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Keep-alive cloud-wake error: %s", exc)
        return

    token_path = os.path.expanduser(
        f"~/.gemini/{AGY_APP_DATA_DIR}/antigravity-oauth-token-unified"
    )
    access_token = _read_oauth_access_token(token_path, refresh_if_needed=True)
    if not access_token:
        logger.warning("Keep-alive skipped: no valid OAuth access token at %s", token_path)
        return

    body = json.dumps({"ace": {"cascadeId": cascade_id}}).encode("utf-8")
    for attempt in range(2):
        req = urllib.request.Request(
            "https://aicode.googleapis.com/v1alpha/remote:ensureEnvironment",
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
                "User-Agent": "antigravity/1.0",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                logger.info("Keep-alive ensureEnvironment ok (status=%d)", resp.status)
                return
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and attempt == 0:
                access_token = _refresh_oauth_token(token_path)
                if access_token:
                    continue
            logger.warning("Keep-alive ensureEnvironment failed (status=%d)", exc.code)
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("Keep-alive ensureEnvironment error: %s", exc)
            return


async def supervise_keepalive():
    idle_sec = KEEPALIVE_IDLE_MIN * 60.0
    poll_sec = min(30.0, KEEPALIVE_INTERVAL_SEC)
    resume_jump_sec = max(poll_sec * 3.0, 90.0)
    prev_wall = time.time()
    grace_until = prev_wall + idle_sec
    last_ping = 0.0
    logger.info(
        "Keep-alive enabled (cascade_id=%s, idle_min=%.1f, interval_sec=%.0f)",
        KEEPALIVE_CASCADE_ID,
        KEEPALIVE_IDLE_MIN,
        KEEPALIVE_INTERVAL_SEC,
    )
    while True:
        try:
            now_wall = time.time()
            if now_wall - prev_wall > resume_jump_sec:
                logger.info(
                    "Keep-alive detected VM resume (wall jump %.0fs); resetting grace window (%.1fm)",
                    now_wall - prev_wall,
                    KEEPALIVE_IDLE_MIN,
                )
                grace_until = now_wall + idle_sec
                last_ping = 0.0
            elif now_wall < last_ping:
                last_ping = 0.0
            prev_wall = now_wall

            active, reason = await asyncio.to_thread(_check_ls_activity, idle_sec)
            if not active and now_wall < grace_until:
                active = True
                reason = f"boot/resume-grace {int(grace_until - now_wall)}s left"
            if active and (last_ping == 0.0 or (now_wall - last_ping) >= KEEPALIVE_INTERVAL_SEC):
                logger.info("Keep-alive active (%s); pinging ensureEnvironment", reason)
                await asyncio.to_thread(_send_keepalive_ping, KEEPALIVE_CASCADE_ID)
                last_ping = time.time()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("Keep-alive loop error: %s", exc)
        await asyncio.sleep(poll_sec)


async def main():
    server = await asyncio.start_server(handle_client, BIND_HOST, LISTEN_PORT)
    logger.info(
        "Antigravity Hub PWA Adapter listening on %s:%d (label=%r, hue_shift=%.1f, cloudflared=%s)",
        BIND_HOST,
        LISTEN_PORT,
        APP_NAME,
        PWA_HUE_SHIFT,
        bool(CLOUDFLARED_TOKEN),
    )
    cf_task = asyncio.create_task(supervise_cloudflared()) if CLOUDFLARED_TOKEN else None
    keepalive_task = (
        asyncio.create_task(supervise_keepalive())
        if KEEPALIVE_IDLE_MIN > 0 and KEEPALIVE_CASCADE_ID
        else None
    )
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _on_signal(sig: signal.Signals) -> None:
        logger.info("Received %s; shutting down", sig.name)
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _on_signal, sig)
        except NotImplementedError:
            pass

    serve_task = asyncio.create_task(server.serve_forever())
    stop_task = asyncio.create_task(stop_event.wait())
    try:
        _, pending = await asyncio.wait(
            {serve_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    finally:
        server.close()
        if hasattr(server, "close_clients"):
            server.close_clients()
        try:
            await asyncio.wait_for(server.wait_closed(), timeout=3.0)
        except TimeoutError:
            if hasattr(server, "abort_clients"):
                server.abort_clients()
        if cf_task:
            cf_task.cancel()
            await asyncio.gather(cf_task, return_exceptions=True)
        if keepalive_task:
            keepalive_task.cancel()
            await asyncio.gather(keepalive_task, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
