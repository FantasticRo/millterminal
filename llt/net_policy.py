"""Socket-level outbound network policy injected into test subprocesses."""
from __future__ import annotations

from .config import Contract

_NO_NETWORK_SITECUSTOMIZE = '''\
"""Injected by LocalMill. Denies outbound network access to generated code."""
import socket


class NetworkBlocked(OSError):
    pass


def _deny(*args, **kwargs):
    raise NetworkBlocked(
        "network access is disabled inside the LocalMill sandbox "
        "(set contract.allow_network in roster.json to permit it)"
    )


socket.socket.connect = _deny
socket.socket.connect_ex = _deny
socket.socket.sendto = _deny
socket.create_connection = _deny
socket.getaddrinfo = _deny
'''

_HOST_ALLOWLIST_SITECUSTOMIZE = '''\
"""Injected by LocalMill. Restricts outbound network to an allowlist."""
import socket

ALLOWED = {allowed!r}


class NetworkBlocked(OSError):
    pass


_resolved = set()
_orig_getaddrinfo = socket.getaddrinfo
_orig_connect = socket.socket.connect
_orig_connect_ex = socket.socket.connect_ex


def _host_ok(host):
    h = str(host).lower().rstrip(".")
    return any(h == a or h.endswith("." + a) for a in ALLOWED)


def getaddrinfo(host, port, *args, **kwargs):
    if not _host_ok(host):
        raise NetworkBlocked(
            "blocked DNS lookup of %r: this sandbox may only reach %s "
            "(contract.network_allowlist)" % (host, ", ".join(sorted(ALLOWED)))
        )
    res = _orig_getaddrinfo(host, port, *args, **kwargs)
    for entry in res:
        _resolved.add(entry[4][0])
    return res


def _check_addr(address):
    host = address[0] if isinstance(address, (tuple, list)) else address
    if host in _resolved or _host_ok(host):
        return
    raise NetworkBlocked(
        "blocked connection to %r: this sandbox may only reach %s "
        "(contract.network_allowlist)" % (host, ", ".join(sorted(ALLOWED)))
    )


def connect(self, address):
    _check_addr(address)
    return _orig_connect(self, address)


def connect_ex(self, address):
    _check_addr(address)
    return _orig_connect_ex(self, address)


socket.getaddrinfo = getaddrinfo
socket.socket.connect = connect
socket.socket.connect_ex = connect_ex
'''


def _sitecustomize_for(contract: Contract) -> str | None:
    """The network policy to inject, or None to leave the subprocess alone."""
    if not contract.allow_network:
        return _NO_NETWORK_SITECUSTOMIZE
    if contract.network_allowlist:
        return _HOST_ALLOWLIST_SITECUSTOMIZE.format(
            allowed=set(contract.network_allowlist)
        )
    return None
