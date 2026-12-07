"""Resolve host names over HTTPS inside the process.

Some networks (and VPN DNS servers) refuse to resolve YouTube names while the
traffic itself is fine. Lookups are sent as DNS-over-HTTPS to Cloudflare and,
if that fails, to Google. Anything that cannot be answered falls back to the
system resolver, so a blocked DoH endpoint never breaks the app.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request

log = logging.getLogger(__name__)

# (endpoint, accept header)
PROVIDERS = (
    ("https://cloudflare-dns.com/dns-query", "application/dns-json"),
    ("https://dns.google/resolve", "application/dns-json"),
)

TTL_MIN = 60.0
TTL_MAX = 600.0
FAILURE_TTL = 30.0
CACHE_LIMIT = 512
TIMEOUT = 5.0
USER_AGENT = "GiveMeContent/2.0"

_orig = socket.getaddrinfo
_local = threading.local()
_cache: dict[tuple[str, int], tuple[float, list[str]]] = {}
_lock = threading.Lock()
_warned = False


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _query(name: str, qtype: str) -> tuple[list[str], float]:
    """Ask the DoH providers in order: (addresses, TTL)."""
    # The DoH request itself needs a lookup for its own host name; that one
    # must go through the system resolver, not back into this function.
    if getattr(_local, "busy", False):
        return [], 0.0

    wanted = 1 if qtype == "A" else 28
    _local.busy = True
    try:
        for base, accept in PROVIDERS:
            url = f"{base}?name={urllib.parse.quote(name, safe='')}&type={qtype}"
            request = urllib.request.Request(
                url,
                headers={"accept": accept, "user-agent": USER_AGENT},
            )
            try:
                with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                    payload = json.loads(response.read().decode("utf-8", "replace"))
            except Exception as exc:  # noqa: BLE001 - try the next provider
                log.warning("DoH %s failed for %s: %s", base, name, exc)
                continue

            if payload.get("Status", 0) != 0:
                log.warning(
                    "DoH %s answered status %s for %s", base, payload.get("Status"), name,
                )
                continue

            answers = [
                str(item.get("data"))
                for item in payload.get("Answer") or []
                if item.get("type") == wanted and item.get("data")
            ]
            if not answers:
                log.warning("DoH %s returned no %s address for %s", base, qtype, name)
                continue
            log.info("DoH %s %s -> %s", name, qtype, ", ".join(answers))

            ttls = [
                float(item.get("TTL") or 300)
                for item in payload.get("Answer") or []
                if item.get("type") == wanted
            ]
            ttl = max(TTL_MIN, min(TTL_MAX, min(ttls) if ttls else 300.0))
            return answers, ttl
    finally:
        _local.busy = False

    return [], 0.0


def _lookup(name: str, family: int) -> list[str]:
    key = (name.casefold(), family)
    now = time.monotonic()
    with _lock:
        cached = _cache.get(key)
        if cached and now < cached[0]:
            return cached[1]

    qtype = "AAAA" if family == socket.AF_INET6 else "A"
    addrs, ttl = _query(name, qtype)
    if not addrs and family == socket.AF_UNSPEC:
        addrs, ttl = _query(name, "AAAA")

    expires = time.monotonic() + (ttl if addrs else FAILURE_TTL)
    with _lock:
        if len(_cache) >= CACHE_LIMIT:
            _cache.clear()
        _cache[key] = (expires, addrs)
    return addrs


def _sockaddr(ip: str, port: int) -> tuple[int, tuple]:
    if ":" in ip:
        return socket.AF_INET6, (ip, port, 0, 0)
    return socket.AF_INET, (ip, port)


def _patched(host, port, family=0, type=0, proto=0, flags=0):
    """socket.getaddrinfo replacement that tries DoH first."""
    if (
        not host
        or getattr(_local, "busy", False)
        or flags & socket.AI_NUMERICHOST
        or family not in (socket.AF_UNSPEC, socket.AF_INET, socket.AF_INET6)
    ):
        return _orig(host, port, family, type, proto, flags)

    if isinstance(host, bytes):
        try:
            host = host.decode("idna")
        except UnicodeError:
            return _orig(host, port, family, type, proto, flags)

    if host == "localhost" or host.casefold().endswith(".local") or _is_ip(host):
        return _orig(host, port, family, type, proto, flags)

    addrs = _lookup(host, family)
    if not addrs:
        global _warned
        if not _warned:
            _warned = True
            print(
                "DNS over HTTPS is unavailable, using the system resolver.",
                file=sys.stderr,
            )
        return _orig(host, port, family, type, proto, flags)

    results = []
    for ip in addrs:
        ip_family, sockaddr = _sockaddr(ip, port)
        if family and ip_family != family:
            continue
        kinds = (type,) if type else (socket.SOCK_STREAM, socket.SOCK_DGRAM)
        for kind in kinds:
            protocol = proto or (
                socket.IPPROTO_TCP if kind == socket.SOCK_STREAM else socket.IPPROTO_UDP
            )
            results.append((ip_family, kind, protocol, "", sockaddr))

    return results or _orig(host, port, family, type, proto, flags)


def install() -> None:
    """Route name lookups through DoH for the lifetime of the process."""
    if getattr(socket.getaddrinfo, "_gmc_doh", False):
        return
    _patched._gmc_doh = True  # type: ignore[attr-defined]
    socket.getaddrinfo = _patched
    log.info("DoH enabled: %s", ", ".join(base for base, _ in PROVIDERS))
