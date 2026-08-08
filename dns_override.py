"""DNS override for polymarket.com domains.

El DNS del ISP redirige *.polymarket.com a la página de bloqueo de la DGOJ
(juegoilegal.es) desde el bloqueo cautelar de mayo 2026. El bloqueo es solo
DNS: las IPs reales de Cloudflare responden con normalidad.

Este módulo parchea socket.getaddrinfo para resolver los dominios de
Polymarket vía DNS-over-HTTPS de Cloudflare (https://1.1.1.1/dns-query),
que el ISP no puede interceptar. El resto de dominios sigue usando el
resolver del sistema. Sin dependencias externas.
"""

import json
import socket
import threading
import time
import urllib.request

OVERRIDE_SUFFIXES = ("polymarket.com",)
DOH_URL = "https://1.1.1.1/dns-query?name={host}&type=A"
MIN_TTL = 300
# Último recurso si DoH falla y no hay caché (anycast Cloudflare, estables)
SEED_IPS = ["172.64.153.51", "104.18.34.205"]

_orig_getaddrinfo = socket.getaddrinfo
_cache = {}  # host -> (ips, expiry)
_lock = threading.Lock()
_installed = False


def _needs_override(host) -> bool:
    if not isinstance(host, str):
        return False
    host = host.rstrip(".").lower()
    return any(host == s or host.endswith("." + s) for s in OVERRIDE_SUFFIXES)


def _doh_resolve(host: str):
    req = urllib.request.Request(
        DOH_URL.format(host=host),
        headers={"Accept": "application/dns-json"},
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        data = json.loads(resp.read().decode())
    ips, ttl = [], MIN_TTL
    for ans in data.get("Answer", []):
        if ans.get("type") == 1:  # registro A
            ips.append(ans["data"])
            ttl = max(MIN_TTL, ans.get("TTL", MIN_TTL))
    return ips, ttl


def _resolve(host: str):
    now = time.time()
    with _lock:
        cached = _cache.get(host)
        if cached and cached[1] > now:
            return cached[0]
    try:
        ips, ttl = _doh_resolve(host)
    except Exception as e:
        ips = []
        print(f"[dns_override] DoH falló para {host}: {e}")
    if not ips:
        # Sirve caché caducada o IPs semilla antes que el DNS envenenado del ISP
        ips = (cached[0] if cached else None) or SEED_IPS
        ttl = 60
    with _lock:
        _cache[host] = (ips, now + ttl)
    return ips


def _patched_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    if not _needs_override(host):
        return _orig_getaddrinfo(host, port, family, type, proto, flags)
    results = []
    for ip in _resolve(host):
        # Resolver la IP literal formatea las tuplas sin tocar la red
        try:
            results.extend(_orig_getaddrinfo(ip, port, family, type, proto, flags))
        except socket.gaierror:
            continue
    if not results:
        raise socket.gaierror(socket.EAI_NONAME, f"dns_override: sin IPs para {host}")
    return results


def install():
    global _installed
    if _installed:
        return
    socket.getaddrinfo = _patched_getaddrinfo
    _installed = True
    print(f"[dns_override] activo para {OVERRIDE_SUFFIXES} vía DoH 1.1.1.1")


if __name__ == "__main__":
    install()
    for h in ("gamma-api.polymarket.com", "clob.polymarket.com",
              "ws-subscriptions-clob.polymarket.com"):
        print(h, "->", sorted({r[4][0] for r in socket.getaddrinfo(h, 443)}))
    with urllib.request.urlopen(
        "https://gamma-api.polymarket.com/markets?limit=1", timeout=10
    ) as r:
        print("gamma-api HTTP", r.status)
    with urllib.request.urlopen("https://clob.polymarket.com/time", timeout=10) as r:
        print("clob /time:", r.read().decode()[:20])
