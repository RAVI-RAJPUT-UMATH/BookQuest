"""Work around blackholed IPv6, which otherwise dominates every API call.

Measured on the development machine:

    DNS      : 0.17s  -> 2001:4860:4841:400::   (AAAA record, IPv6)
    TCP      : 80.13s                            <-- the entire problem
    TLS      : 0.15s
    TTFB     : 1.44s

The network advertises IPv6, DNS hands back an AAAA record first, and the
connect to it is silently dropped. The OS eventually gives up and falls back
to IPv4, by which point 18-80 seconds have gone. TLS and the response itself
are fast, so this is purely a connect-phase failure.

Crucially, `requests`' `timeout=` cannot save you here: it bounds individual
socket operations per address, not the total wall-clock of a connect that
walks several addresses. A request with `timeout=2.0` measured 18.04s and
still returned HTTP 200.

The fix is urllib3's documented hook: `allowed_gai_family` decides which
address family name resolution may return. Restricting it to AF_INET skips
the dead AAAA path entirely.

This is deliberately NOT unconditional - IPv6-only networks exist, and
hard-disabling IPv6 there would break the app completely. Default is `auto`:
probe once, and only disable IPv6 if it actually fails.

    BOOKQUEST_IPV6=auto   (default) probe once, disable only if broken
    BOOKQUEST_IPV6=off    always force IPv4
    BOOKQUEST_IPV6=on     never interfere
"""
import os
import socket
import time

PROBE_HOST = "www.googleapis.com"
PROBE_PORT = 443
PROBE_TIMEOUT = 1.5      # generous: a healthy IPv6 connect is <100ms

_state = {"applied": False, "ipv6_ok": None, "probe_seconds": 0.0}


def _force_ipv4():
    """Restrict urllib3's resolver to IPv4 for the life of the process."""
    try:
        import urllib3.util.connection as urllib3_conn
    except ImportError:                      # pragma: no cover
        return False
    urllib3_conn.allowed_gai_family = lambda: socket.AF_INET
    return True


def _ipv6_works():
    """One short TCP connect over IPv6. False if unsupported or blackholed."""
    if not socket.has_ipv6:
        return False
    try:
        infos = socket.getaddrinfo(
            PROBE_HOST, PROBE_PORT, socket.AF_INET6, socket.SOCK_STREAM
        )
    except socket.gaierror:
        return False
    if not infos:
        return False

    family, socktype, proto, _, sockaddr = infos[0]
    sock = socket.socket(family, socktype, proto)
    sock.settimeout(PROBE_TIMEOUT)
    try:
        sock.connect(sockaddr)
        return True
    except (OSError, socket.timeout):
        return False
    finally:
        sock.close()


def configure(mode=None):
    """Call once at startup. Idempotent; returns a short status string."""
    if _state["applied"]:
        return _state

    mode = (mode or os.environ.get("BOOKQUEST_IPV6", "auto")).lower()
    _state["applied"] = True
    _state["mode"] = mode

    if mode == "on":
        _state["action"] = "left alone"
        return _state

    if mode == "off":
        _state["ipv6_ok"] = False
        _state["action"] = "forced IPv4 (configured)" if _force_ipv4() else "failed"
        return _state

    started = time.time()
    ok = _ipv6_works()
    _state["probe_seconds"] = round(time.time() - started, 3)
    _state["ipv6_ok"] = ok

    if ok:
        _state["action"] = "IPv6 healthy, left alone"
    else:
        _state["action"] = (
            "forced IPv4 (IPv6 probe failed)" if _force_ipv4() else "probe failed"
        )
    return _state


def status():
    return dict(_state)
