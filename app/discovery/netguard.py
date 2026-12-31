"""Keeps requests on the public internet.

Addresses come from untrusted pages, so a name may point to this computer or its network. Every connection resolves the
name here, checks the addresses and connects to the one that was checked. A second DNS answer cannot change the target.
"""

from __future__ import annotations

import ipaddress
import socket
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpcore
import httpx

_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_V4_COMPATIBLE = ipaddress.ip_network("::/96")


class AddressNotAllowed(Exception):
    """The address must not be requested. Deliberately no network error, so it is never retried."""


def is_public(address: str) -> bool:
    """Whether an IP address is reachable from everywhere, also when an IPv4 address is wrapped in an IPv6 one."""
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        inner = ip.ipv4_mapped or ip.sixtofour
        if inner is None and (ip in _NAT64 or ip in _V4_COMPATIBLE):
            inner = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if inner is not None:
            return is_public(str(inner))
        if ip.is_site_local:
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified or ip.is_loopback or ip.is_link_local)


def resolve(host: str, port: int) -> list[str]:
    return list(dict.fromkeys(str(info[4][0]) for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))


@dataclass(frozen=True)
class AddressGuard:
    """The rules. Tests replace the parts, for example to allow a local test server."""

    is_allowed: Callable[[str], bool] = is_public
    resolve: Callable[[str, int], Iterable[str]] = resolve
    schemes: frozenset[str] = frozenset({"http", "https"})
    ports: frozenset[int] = field(default_factory=lambda: frozenset({80, 443}))

    def check_url(self, url: str) -> None:
        """Everything that can be judged without a DNS request."""
        try:
            parts = urlsplit(url)
            host, port = parts.hostname, parts.port
        except ValueError:
            raise AddressNotAllowed("invalid address") from None
        if parts.scheme.lower() not in self.schemes:
            raise AddressNotAllowed(f"scheme '{parts.scheme[:20]}' is not allowed")
        if not host:
            raise AddressNotAllowed("address without host")
        if parts.username is not None or parts.password is not None:
            raise AddressNotAllowed("address with login data")
        port = port if port is not None else (443 if parts.scheme.lower() == "https" else 80)
        if port not in self.ports:
            raise AddressNotAllowed(f"port {port} is not allowed")
        try:
            ipaddress.ip_address(host.split("%")[0])
        except ValueError:
            return  # a name: checked when it is resolved
        if not self.is_allowed(host):
            raise AddressNotAllowed("not a public address")


_running = threading.local()


@contextmanager
def limited(seconds_left: Callable[[], float | None]) -> Iterator[None]:
    """Ask `seconds_left` before every network step of this thread. It may raise to end the request, also while headers
    arrive or a body unpacks to nothing, which the caller of the client never gets to see."""
    before, _running.seconds_left = getattr(_running, "seconds_left", None), seconds_left
    try:
        yield
    finally:
        _running.seconds_left = before


def _within_limit(timeout: float | None) -> float | None:
    ask = getattr(_running, "seconds_left", None)
    left = ask() if ask is not None else None
    if left is None:
        return timeout
    return left if timeout is None else min(timeout, left)


class _LimitedStream(httpcore.NetworkStream):
    def __init__(self, stream: httpcore.NetworkStream) -> None:
        self._stream = stream

    def read(self, max_bytes, timeout=None):
        return self._stream.read(max_bytes, _within_limit(timeout))

    def write(self, buffer, timeout=None):
        self._stream.write(buffer, _within_limit(timeout))

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        return _LimitedStream(self._stream.start_tls(ssl_context, server_hostname, _within_limit(timeout)))

    def get_extra_info(self, info):
        return self._stream.get_extra_info(info)

    def close(self):
        self._stream.close()


def _is_own_address(stream: httpcore.NetworkStream) -> bool:
    """Whether both ends are this computer. It may have a public address, which only it could tell apart. Loopback
    addresses are the business of `is_allowed`."""
    here, there = stream.get_extra_info("client_addr"), stream.get_extra_info("server_addr")
    return bool(here and there) and here[0] == there[0] and not ipaddress.ip_address(there[0].split("%")[0]).is_loopback


class _GuardedBackend(httpcore.NetworkBackend):
    def __init__(self, guard: AddressGuard) -> None:
        self._guard = guard
        self._inner = httpcore.SyncBackend()

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        if port not in self._guard.ports:
            raise AddressNotAllowed(f"port {port} is not allowed")
        try:
            addresses = list(self._guard.resolve(host, port))
        except (OSError, UnicodeError) as exc:
            raise httpcore.ConnectError(f"name not found: {exc}") from exc
        allowed = [a for a in addresses if self._guard.is_allowed(a)]
        if not allowed:
            raise AddressNotAllowed("not a public address")
        timeout = _within_limit(timeout)
        deadline = None if timeout is None else time.monotonic() + timeout
        error: Exception | None = None
        for address in allowed[:4]:
            left = None if deadline is None else max(0.1, deadline - time.monotonic())
            try:
                stream = self._inner.connect_tcp(address, port, timeout=left, local_address=local_address, socket_options=socket_options)
                if _is_own_address(stream):
                    stream.close()
                    raise AddressNotAllowed("an address of this computer")
                return _LimitedStream(stream)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                error = exc
                if deadline is not None and time.monotonic() >= deadline:
                    break
        raise error or httpcore.ConnectError("no address")

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise AddressNotAllowed("not a public address")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


class GuardedTransport(httpx.HTTPTransport):
    """httpx's transport with checked connections. TLS still verifies the certificate against the host name."""

    def __init__(self, guard: AddressGuard) -> None:
        context = httpx.create_ssl_context(trust_env=False)
        super().__init__(verify=context, trust_env=False)
        if not isinstance(getattr(self, "_pool", None), httpcore.ConnectionPool):  # httpx changed: fail, never go unguarded
            raise RuntimeError("This httpx version does not allow checked connections")
        self._pool.close()
        self._pool = httpcore.ConnectionPool(
            ssl_context=context, max_connections=100, max_keepalive_connections=20, keepalive_expiry=5.0,
            network_backend=_GuardedBackend(guard),
        )


def guarded_client(user_agent: str, guard: AddressGuard | None = None) -> httpx.Client:
    """A client without proxies and without automatic redirects."""
    return httpx.Client(
        transport=GuardedTransport(guard or AddressGuard()), trust_env=False, follow_redirects=False,
        headers={"User-Agent": user_agent},
    )
