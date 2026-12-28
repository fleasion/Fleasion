"""Resolve Roblox hosts to their real servers, past the hosts file, and flush DNS.

The hosts file points Roblox hosts at the proxy, so the proxy cannot use the
system resolver for its own upstream connections. It queries public DNS
servers directly instead.
"""

from __future__ import annotations

import contextlib
import ipaddress
import socket
import struct
import subprocess

from fleasion.proxy.transport.upstream import UpstreamEndpoint
from fleasion.utils import log_buffer

from . import host_os

#
# Public DNS
#


_SHARED_ADDRESS_SPACE = ipaddress.ip_network('100.64.0.0/10')
"""Carrier-grade NAT and VPN adapters, which ``is_private`` does not cover."""


def _is_routable_public_ip(ip: str) -> bool:
    """Return True only if *ip* is a publicly routable IP address.

    Rejects everything that cannot legitimately be a Roblox CDN address:
      - Loopback          127.0.0.0/8
      - Private (RFC1918) 10/8, 172.16/12, 192.168/16
      - Link-local        169.254.0.0/16
      - CGNAT / WARP vNIC 100.64.0.0/10  (includes WARP's 100.96.x.x range)
      - Multicast         224.0.0.0/4
      - Reserved / bogon  0.0.0.0/8, 240.0.0.0/4, 255.255.255.255, etc.
    """
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return not (
        addr.is_loopback
        or addr.is_private
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or addr in _SHARED_ADDRESS_SPACE
    )


def _dns_query_udp(
    hostname: str, server: str, port: int = 53, timeout: float = 3.0, qtype: int = 1
) -> list[str]:
    """Send a raw DNS A/AAAA-record query over UDP to *server*, bypassing the OS
    resolver stack entirely.

    This sidesteps both the Windows DNS Client service cache AND VPN client
    caches (e.g. Cloudflare WARP's WFP-level resolver) that may still be
    serving stale 127.0.0.1 entries from a previous Fleasion crash, even after
    we have already removed the hosts file entries and called
    DnsFlushResolverCache().

    Returns a list of IPv4 address strings, or [] on any failure.

    DNS wire-format references: RFC 1035 §4.1
    """
    # --- Build a minimal DNS query packet ---
    # Transaction ID: arbitrary 16-bit value
    txid = 0x4649  # 'FI' — easy to spot in Wireshark
    # Flags: standard query, recursion desired
    flags = 0x0100
    # 1 question, 0 answer/authority/additional RRs
    header = struct.pack('!HHHHHH', txid, flags, 1, 0, 0, 0)

    # Encode hostname as a sequence of length-prefixed labels
    labels = b''
    for part in hostname.encode('ascii').split(b'.'):
        labels += struct.pack('B', len(part)) + part
    labels += b'\x00'  # root label

    # QTYPE=A (1) or AAAA (28), QCLASS=IN (1)
    question = labels + struct.pack('!HH', qtype, 1)
    packet = header + question

    # --- Send and receive ---
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(packet, (server, port))
        response, _ = sock.recvfrom(4096)
    except OSError:
        return []
    finally:
        sock.close()

    if len(response) < 12:
        return []

    # Parse response header
    r_txid, _r_flags, r_qdcount, r_ancount, _, _ = struct.unpack('!HHHHHH', response[:12])
    if r_txid != txid or r_ancount == 0:
        return []

    # Skip the question section (mirror of what we sent; just skip over it)
    pos = 12
    for _ in range(r_qdcount):
        while pos < len(response):
            length = response[pos]
            pos += 1
            if length == 0:
                break
            if length & 0xC0 == 0xC0:  # pointer
                pos += 1
                break
            pos += length
        pos += 4  # QTYPE + QCLASS

    # Parse answer RRs — collect all A/AAAA records
    ips: list[str] = []
    for _ in range(r_ancount):
        if pos >= len(response):
            break
        # Name field (may be a pointer)
        if response[pos] & 0xC0 == 0xC0:
            pos += 2
        else:
            while pos < len(response) and response[pos] != 0:
                pos += response[pos] + 1
            pos += 1
        if pos + 10 > len(response):
            break
        rtype, _, _, rdlength = struct.unpack('!HHIH', response[pos : pos + 10])
        pos += 10
        if rtype == 1 and rdlength == 4:  # A record
            ip = '.'.join(str(b) for b in response[pos : pos + 4])
            if _is_routable_public_ip(ip):
                ips.append(ip)
        elif rtype == 28 and rdlength == 16:  # AAAA record
            try:
                ip = socket.inet_ntop(socket.AF_INET6, response[pos : pos + 16])
            except OSError:
                ip = ''
            if ip and _is_routable_public_ip(ip):
                ips.append(ip)
        pos += rdlength

    return ips


_DNS_FALLBACK_SERVERS = ['8.8.8.8', '1.1.1.1', '1.0.0.1']


#
# Endpoint resolution
#


def _prefer_ipv4_endpoints(endpoints: list[UpstreamEndpoint]) -> list[UpstreamEndpoint]:
    """Return endpoints ordered like v2.0.1's stable IPv4-first upstream path."""
    return sorted(
        endpoints,
        key=lambda ep: (
            0 if ep.family == socket.AF_INET else 1 if ep.family == socket.AF_INET6 else 2,
            ep.ip or ep.host,
        ),
    )


def _resolve_os_endpoints(
    host: str, seen: set[tuple[socket.AddressFamily, str]]
) -> list[UpstreamEndpoint]:
    try:
        results = socket.getaddrinfo(host, 443, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except OSError as exc:
        log_buffer.log('Proxy', f'DNS resolve failed for {host} (OS resolver): {exc}')
        return []
    endpoints: list[UpstreamEndpoint] = []
    for family, _socktype, _proto, _canonname, sockaddr in results:
        if family not in {socket.AF_INET, socket.AF_INET6}:
            continue
        ip = sockaddr[0]
        if not isinstance(ip, str):
            continue
        key = (family, ip)
        if key in seen or not _is_routable_public_ip(ip):
            continue
        seen.add(key)
        endpoints.append(UpstreamEndpoint(host=host, ip=ip, family=family))
    return endpoints


def _resolve_public_dns_endpoint_set(
    host: str,
    dns_server: str,
    seen: set[tuple[socket.AddressFamily, str]],
    timeout: float,
) -> list[UpstreamEndpoint]:
    fallback: list[UpstreamEndpoint] = []
    for family, qtype in ((socket.AF_INET, 1), (socket.AF_INET6, 28)):
        for ip in _dns_query_udp(host, dns_server, timeout=timeout, qtype=qtype):
            key = (family, ip)
            if key in seen:
                continue
            seen.add(key)
            fallback.append(UpstreamEndpoint(host=host, ip=ip, family=family))
    return fallback


def resolve_real_endpoints(
    hosts: set[str],
    *,
    collect_all_public_fallbacks: bool = False,
    public_dns_timeout: float = 3.0,
) -> dict[str, list[UpstreamEndpoint]]:
    """Resolve real upstream endpoints before hosts entries point at localhost.

    We MUST do this first - once hosts file points them to 127.0.0.1, any
    subsequent socket.getaddrinfo() call would return 127.0.0.1, causing our
    upstream connections to loop back to ourselves.

    Primary strategy: socket.getaddrinfo() (uses OS resolver — fast, respects
    system network config). IPv4 endpoints are preferred because v2.0.1 was
    IPv4-only and some user networks expose broken or very slow Roblox IPv6
    routes that produce upstream TLS failures or HTTP 524 responses.

    Fallback strategy: raw UDP DNS query to well-known public resolvers, only
    when the OS resolver produced no routable endpoints. Public DNS can select
    a CDN edge that is wrong for VPN routing, so it is never preferred over the
    OS/VPN resolver.
    """
    real_endpoints: dict[str, list[UpstreamEndpoint]] = {}
    for host in sorted(hosts):
        seen: set[tuple[socket.AddressFamily, str]] = set()

        # --- Primary: OS resolver ---
        endpoints = _resolve_os_endpoints(host, seen)

        if endpoints:
            endpoints = _prefer_ipv4_endpoints(endpoints)
            real_endpoints[host] = endpoints
            log_buffer.log('Proxy', f'Resolved {host} -> {endpoints[0].ip} (OS resolver)')
            continue

        # --- Fallback: raw UDP DNS, last resort only ---
        log_buffer.log(
            'Proxy',
            f'OS resolver returned no routable endpoints for {host}; trying public DNS as a last resort.',
        )
        fallback_endpoints: list[UpstreamEndpoint] = []
        fallback_servers: list[str] = []
        for dns_server in _DNS_FALLBACK_SERVERS:
            try:
                fallback = _resolve_public_dns_endpoint_set(
                    host, dns_server, seen, public_dns_timeout
                )
            except (OSError, UnicodeError, ValueError, struct.error) as exc:
                log_buffer.log('Proxy', f'Direct UDP DNS to {dns_server} failed for {host}: {exc}')
                continue
            if fallback:
                fallback_endpoints.extend(fallback)
                fallback_servers.append(dns_server)
                if not collect_all_public_fallbacks:
                    break
        if fallback_endpoints:
            real_endpoints[host] = _prefer_ipv4_endpoints(fallback_endpoints)
            resolver_note = (
                f' via {", ".join(fallback_servers)}' if len(fallback_servers) > 1 else ''
            )
            log_buffer.log(
                'Proxy',
                f'Public DNS fallback used for {host}{resolver_note}. '
                'This may be incompatible with VPN routing.',
            )
        else:
            log_buffer.log(
                'Proxy',
                f'Warning: could not resolve real IPs for {host} via any method. '
                'If you are using a VPN or firewall that blocks outbound UDP port 53, '
                'try temporarily disabling it before starting Fleasion.',
            )

    return real_endpoints


#
# DNS cache
#


def flush_dns() -> None:
    """Flush the OS DNS cache so hosts-file changes take effect immediately.

    Calls ``DnsFlushResolverCache`` in *dnsapi.dll* directly via ctypes first.
    This is an in-process call — no subprocess is spawned — so security software
    that blocks child-process creation (e.g. Webroot SecureAnywhere / WRSVC)
    cannot interfere with it.  Falls back to ``ipconfig /flushdns`` only if the
    DLL call itself raises an exception (e.g. on a non-Windows build environment).
    """
    if host_os.IS_MACOS:
        if not host_os.is_admin():
            # The privileged macOS helper flushes DNS as part of every hosts
            # apply/clear operation. Avoid a failing killall attempt here.
            return
        flushed = False
        for cmd in (
            ['dscacheutil', '-flushcache'],
            ['killall', '-HUP', 'mDNSResponder'],
        ):
            try:
                host_os.run_binary_command(cmd, timeout=5)
                flushed = True
            except (OSError, subprocess.SubprocessError) as exc:
                log_buffer.log('Hosts', f'DNS flush command failed ({cmd[0]}): {exc}')
        if flushed:
            log_buffer.log('Hosts', 'DNS cache flushed')
        return

    if host_os.IS_LINUX:
        flushed = False
        for cmd in (
            ['resolvectl', 'flush-caches'],
            ['systemd-resolve', '--flush-caches'],
            ['service', 'nscd', 'restart'],
        ):
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                result = host_os.run_binary_command(cmd, timeout=5)
                if result.returncode == 0:
                    flushed = True
                    break
        if flushed:
            log_buffer.log('Hosts', 'DNS cache flushed')
        else:
            log_buffer.log(
                'Hosts',
                'DNS cache flush skipped: no supported Linux flush command succeeded',
            )
        return

    # Primary: in-process DLL call — fast, no subprocess, immune to AV process blocks.
    try:
        host_os.windows_ctypes.windll.LoadLibrary('dnsapi.dll').DnsFlushResolverCache()
    except (AttributeError, OSError, TypeError, ValueError) as exc:
        log_buffer.log('Hosts', f'DnsFlushResolverCache failed, falling back to ipconfig: {exc}')
    else:
        log_buffer.log('Hosts', 'DNS cache flushed')
        return

    # Fallback: subprocess (may be blocked or slow under security software).
    try:
        host_os.run_binary_command(
            ['ipconfig', '/flushdns'],
            creationflags=host_os.windows_subprocess.CREATE_NO_WINDOW,
            timeout=5,
        )
        log_buffer.log('Hosts', 'DNS cache flushed (via ipconfig fallback)')
    except (OSError, subprocess.SubprocessError) as exc:
        log_buffer.log('Hosts', f'DNS flush failed (non-fatal): {exc}')
