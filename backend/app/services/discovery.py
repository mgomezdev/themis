"""Printer discovery: sweep one or more IP ranges (so printers on another VLAN are reachable — multicast never
crosses routers), asking every vendor client class to recognise its own printer at each address via its documented
signature (`AbstractPrinterClient.discover_host`), plus passively merging SSDP announcements heard on this subnet."""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Callable
from typing import Any
from dataclasses import dataclass, field

from .abstract_printer_client import DiscoveredPrinter
from .discovery_net import Network

MAX_HOSTS = 65536             # a /16, including the default 192.168.x.x
DEFAULT_DEADLINE_S = 45.0
BROAD_DEADLINE_S = 900.0
_CONCURRENCY = 128


class ScanRangeError(ValueError):
    """The requested range is malformed, too large, or not a private network."""


@dataclass
class ScanResult:
    found: list[DiscoveredPrinter] = field(default_factory=list)
    scanned: int = 0
    truncated: bool = False          # the deadline hit before every address was probed


_ALLOWED = [ipaddress.IPv4Network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10")]   # RFC1918, link-local, CGNAT


def parse_range(text: str) -> ipaddress.IPv4Network:
    """`192.168.7.0/24`, `192.168.7.20` (one host) or `192.168.7.0/255.255.255.0`. Only RFC 1918, link-local and CGNAT
    space (an explicit allowlist — NOT Python's `is_private`, which also admits loopback, 0.0.0.0/8, TEST-NETs and
    reserved space): this endpoint must not be usable to probe the server itself or arbitrary hosts."""
    text = text.strip()
    if "x" in text.lower() or "*" in text:
        parts = text.lower().replace("*", "x").split(".")
        first = next((i for i, p in enumerate(parts) if p == "x"), -1)
        if len(parts) != 4 or first < 0 or any(p != "x" for p in parts[first:]):
            raise ScanRangeError("Use trailing wildcard octets, e.g. 192.168.x.x or 192.168.7.x")
        text = ".".join(parts[:first] + ["0"] * (4 - first)) + f"/{first * 8}"
    try:
        net = ipaddress.ip_network(text.strip(), strict=False)
    except ValueError as e:
        raise ScanRangeError(f"{text!r} is not an IP range ({e})") from e
    if not isinstance(net, ipaddress.IPv4Network):
        raise ScanRangeError("Only IPv4 ranges are supported")
    if not any(net.subnet_of(a) for a in _ALLOWED):
        raise ScanRangeError(f"{net} is not a private LAN network (allowed: 10/8, 172.16/12, 192.168/16, 169.254/16, 100.64/10)")
    if net.num_addresses > MAX_HOSTS:
        raise ScanRangeError(f"{net} has {net.num_addresses} addresses; the limit is a /16 ({MAX_HOSTS})")
    return net  # type: ignore[return-value]


def local_ranges() -> list[str]:
    """Best-effort /24 of this host's outbound interface (no packet is sent). Inside Docker's default bridge network
    this is the container's own 172.x network, not the LAN — callers should pass the printers' range explicitly."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 9))
            ip = s.getsockname()[0]
        return [str(ipaddress.ip_network(f"{ip}/24", strict=False))]
    except OSError:
        return []


def _richer(a: DiscoveredPrinter, b: DiscoveredPrinter) -> DiscoveredPrinter:
    score = lambda d: sum(bool(x) for x in (d.serial, d.model, d.name))      # noqa: E731
    return a if score(a) >= score(b) else b


async def scan(
    net: Network, ranges: list[str], registry: dict[str, type], *, deadline_s: float | None = None,
    listen_s: float = 3.0,
) -> ScanResult:
    networks = [parse_range(r) for r in ranges]
    hosts: list[str] = []
    for n in networks:
        hosts.extend(str(h) for h in (n.hosts() if n.num_addresses > 2 else n))
    hosts = list(dict.fromkeys(hosts))
    if len(hosts) > MAX_HOSTS:
        raise ScanRangeError(f"{len(hosts)} addresses across all ranges; the limit is {MAX_HOSTS} per scan")
    if deadline_s is None:
        deadline_s = BROAD_DEADLINE_S if len(hosts) > 4096 else DEFAULT_DEADLINE_S

    classes = [c for c in registry.values() if c.discover_host.__func__ is not _base_discover()]      # type: ignore[attr-defined]
    result = ScanResult(scanned=0)
    found: dict[tuple[str, str], DiscoveredPrinter] = {}
    sem = asyncio.Semaphore(_CONCURRENCY)

    def keep(d: DiscoveredPrinter) -> None:
        key = (d.printer_type, d.ip)
        found[key] = _richer(found[key], d) if key in found else d

    async def probe(ip: str) -> None:
        async with sem:
            outs = await asyncio.gather(*(c.discover_host(net, ip) for c in classes), return_exceptions=True)
        for o in outs:
            if isinstance(o, DiscoveredPrinter):
                keep(o)
        result.scanned += 1

    async def listen() -> None:
        ports = sorted({p for c in registry.values() for p in getattr(c, "SSDP_PORTS", ())})
        if not ports:
            return
        try:
            heard = await net.ssdp_listen(tuple(ports), listen_s)
        except Exception:
            return                                  # multicast unavailable (Docker bridge, no permissions): sweep only
        for ip, dgram in heard:
            try:                                    # one hostile/garbled datagram must not drop the rest
                if not any(ipaddress.ip_address(ip) in n for n in networks):
                    continue
                for c in registry.values():
                    d = c.parse_announcement(ip, dgram)
                    if d is not None:
                        keep(d)
            except Exception:
                continue

    # A /16 must not create 65,000 waiting tasks. Workers share a synchronous iterator;
    # next() runs without yielding, so each address is claimed exactly once.
    remaining = iter(hosts)

    async def worker() -> None:
        for ip in remaining:
            await probe(ip)

    tasks = [asyncio.create_task(worker()) for _ in range(min(_CONCURRENCY, len(hosts)))]
    tasks.append(asyncio.create_task(listen()))
    try:
        await asyncio.wait(tasks, timeout=deadline_s)
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    result.truncated = result.scanned < len(hosts)
    result.found = sorted(found.values(), key=lambda d: (ipaddress.ip_address(d.ip), d.printer_type))
    return result


def _base_discover() -> Callable[..., Any]:
    from .abstract_printer_client import AbstractPrinterClient
    return AbstractPrinterClient.discover_host.__func__            # type: ignore[attr-defined]
