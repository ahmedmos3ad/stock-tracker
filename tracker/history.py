"""Historical daily closes from EODHD (same API key as the Prices tab).

Uses the end-of-day endpoint: one API call per symbol, returning every daily bar since
``start``. We store the *raw* ``close`` (not ``adjusted_close``) because the ledger holds
raw share counts and bonus issues are modelled explicitly as extra shares.
"""

from __future__ import annotations

import base64
import json
import os
import random
import re
import socket
import ssl
import string
from datetime import datetime, timezone
from typing import Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import urlopen

# Stored under these keys in the daily_closes table.
EGX30_SYMBOL = "EGX30.INDX"
EGX30_CAPPED_SYMBOL = "EGX30CAPPED.INDX"
SETTING_BENCHMARK = "benchmark_symbol"

BENCHMARKS: dict[str, str] = {
    EGX30_CAPPED_SYMBOL: "EGX30 Capped",
    EGX30_SYMBOL: "EGX30",
}


def benchmark_label(symbol: str) -> str:
    return BENCHMARKS.get(symbol, "EGX30")


def eodhd_code(symbol: str) -> str:
    """EGX stocks are '<TICKER>.EGX'; index codes (already '.INDX') are used as-is."""
    if symbol.upper().endswith(".INDX"):
        return symbol.upper()
    return f"{symbol.split('.')[0].upper().strip()}.EGX"


def parse_eod(payload: object) -> list[tuple[str, float]]:
    """EODHD EOD JSON -> [(YYYY-MM-DD, close)], ignoring bars without a positive close."""
    if not isinstance(payload, list):
        return []
    points = []
    for bar in payload:
        try:
            close = float(bar["close"])
            day = str(bar["date"])[:10]
        except (KeyError, TypeError, ValueError):
            continue
        if close > 0:
            points.append((day, close))
    return sorted(points)


def fetch_tradingview_history(
    tv_symbol: str = "EGX:EGX30CAPPED", start_iso: str = "", max_bars: int = 400, timeout: int = 20
) -> tuple[Optional[list[tuple[str, float]]], Optional[str]]:
    """Fetch daily closes from TradingView's public chart socket (used for EGX30 Capped)."""
    def _ws_send(sock: ssl.SSLSocket, text: str) -> None:
        msg = f"~m~{len(text)}~m~{text}".encode("utf-8")
        mask = os.urandom(4)
        n = len(msg)
        hdr = bytearray([0x81])
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126)
            hdr.extend(n.to_bytes(2, "big"))
        else:
            hdr.append(0x80 | 127)
            hdr.extend(n.to_bytes(8, "big"))
        hdr.extend(mask)
        sock.sendall(bytes(hdr) + bytes(b ^ mask[i % 4] for i, b in enumerate(msg)))

    def _recv_exact(sock: ssl.SSLSocket, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise EOFError("socket closed")
            buf += chunk
        return buf

    def _ws_recv(sock: ssl.SSLSocket) -> tuple[int, bytes]:
        b1, b2 = _recv_exact(sock, 2)
        op, masked, n = b1 & 0x0F, bool(b2 & 0x80), b2 & 0x7F
        if n == 126:
            n = int.from_bytes(_recv_exact(sock, 2), "big")
        elif n == 127:
            n = int.from_bytes(_recv_exact(sock, 8), "big")
        mask = _recv_exact(sock, 4) if masked else None
        data = _recv_exact(sock, n)
        if mask:
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        return op, data

    host = "data.tradingview.com"
    sock = None
    try:
        raw = socket.create_connection((host, 443), timeout=timeout)
        sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        ws_key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall(
            (
                f"GET /socket.io/websocket?from=chart%2F HTTP/1.1\r\nHost: {host}\r\n"
                f"Upgrade: websocket\r\nConnection: Upgrade\r\nOrigin: https://www.tradingview.com\r\n"
                f"Sec-WebSocket-Key: {ws_key}\r\nSec-WebSocket-Version: 13\r\nUser-Agent: Mozilla/5.0\r\n\r\n"
            ).encode()
        )
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = sock.recv(1024)
            if not chunk:
                return None, "handshake failed"
            resp += chunk
        _ws_recv(sock)
        cs = "cs_" + "".join(random.choices(string.ascii_lowercase + string.digits, k=12))
        for m, p in [
            ("set_auth_token", ["unauthorized_user_token"]),
            ("chart_create_session", [cs, ""]),
            ("resolve_symbol", [cs, "sds_sym_1", f'={{"adjustment":"splits","symbol":{json.dumps(tv_symbol)}}}']),
            ("create_series", [cs, "sds_1", "s1", "sds_sym_1", "1D", max_bars, ""]),
        ]:
            _ws_send(sock, json.dumps({"m": m, "p": p}, separators=(",", ":")))
        bars: list[tuple[str, float]] = []
        for _ in range(45):
            op, payload_bytes = _ws_recv(sock)
            if op == 0x8:
                break
            txt = payload_bytes.decode("utf-8", errors="replace")
            for part in re.split(r"~m~\d+~m~", txt):
                if not part:
                    continue
                if part.startswith("~h~"):
                    _ws_send(sock, part)
                    continue
                try:
                    obj = json.loads(part)
                except ValueError:
                    continue
                if obj.get("m") == "timescale_update":
                    items = (((obj.get("p") or [None, {}])[1]).get("sds_1") or {}).get("s") or []
                    for item in items:
                        v = item.get("v") or []
                        if len(v) >= 5 and float(v[4]) > 0:
                            dt = datetime.fromtimestamp(v[0], tz=timezone.utc).strftime("%Y-%m-%d")
                            if not start_iso or dt >= start_iso:
                                bars.append((dt, round(float(v[4]), 2)))
            if bars and "series_completed" in txt:
                break
        pts = sorted(set(bars))
        return (pts, None) if pts else (None, "no data returned")
    except (OSError, TimeoutError, EOFError) as e:
        return None, f"network error ({e})"
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def fetch_history(
    symbol: str, start_iso: str, api_key: str, timeout: int = 30
) -> tuple[Optional[list[tuple[str, float]]], Optional[str]]:
    """Daily closes for ``symbol`` since ``start_iso``.

    Returns ``(points, None)`` on success or ``(None, reason)`` on failure, so the UI can
    say *why* (bad key, daily quota exhausted, symbol not on the plan, ...).
    """
    if symbol.upper() == EGX30_CAPPED_SYMBOL:
        return fetch_tradingview_history("EGX:EGX30CAPPED", start_iso=start_iso, timeout=timeout)
    api_key = (api_key or "").strip()
    if not api_key:
        return None, "no API key"
    url = (
        f"https://eodhd.com/api/eod/{quote(eodhd_code(symbol))}"
        f"?api_token={quote(api_key)}&fmt=json&period=d&from={quote(start_iso)}"
    )
    try:
        with urlopen(url, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as e:
        reasons = {401: "invalid API key", 402: "daily limit reached", 403: "not included in your plan",
                   404: "symbol not found", 429: "too many requests / daily limit"}
        return None, reasons.get(e.code, f"HTTP {e.code}")
    except (URLError, TimeoutError):
        return None, "network error"
    except (ValueError, OSError):
        return None, "bad response"
    points = parse_eod(payload)
    return (points, None) if points else (None, "no data returned")
