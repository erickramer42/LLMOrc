"""The socket guard a run's Python loads through PYTHONPATH (ADR-0105): a name resolves and a socket connects or sends only to loopback and the hosts NET_GUARD_ALLOW names."""

import errno
import ipaddress
import os
import socket

ALLOW = tuple(h.strip().lower().lstrip(".") for h in os.environ.get("NET_GUARD_ALLOW", "").split(",") if h.strip())
LOCAL_NAMES = ("localhost",)
_resolved = set()
_getaddrinfo = socket.getaddrinfo
_gethostbyname = socket.gethostbyname
_gethostbyname_ex = socket.gethostbyname_ex
_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex
_sendto = socket.socket.sendto


def _refuse(host):
    raise PermissionError(errno.EACCES, f"network blocked by the run's guard: {host}")


def _loopback(host):
    try:
        return ipaddress.ip_address(str(host).split("%")[0]).is_loopback
    except ValueError:
        return False


def _named(host):
    name = str(host).lower().rstrip(".")
    return name in LOCAL_NAMES or any(name == a or name.endswith("." + a) for a in ALLOW)


def _check_name(host):
    if host is None or _loopback(host) or _named(host):
        return
    _refuse(host)


def _check_address(sock, address):
    if sock.family not in (socket.AF_INET, socket.AF_INET6):
        return
    host = address[0] if isinstance(address, tuple) else address
    if not (_loopback(host) or str(host) in _resolved or _named(host)):
        _refuse(host)


def getaddrinfo(host, *args, **kwargs):
    _check_name(host)
    found = _getaddrinfo(host, *args, **kwargs)
    _resolved.update(str(info[4][0]) for info in found)
    return found


def gethostbyname(host):
    _check_name(host)
    found = _gethostbyname(host)
    _resolved.add(found)
    return found


def gethostbyname_ex(host):
    _check_name(host)
    found = _gethostbyname_ex(host)
    _resolved.update(found[2])
    return found


def connect(self, address):
    _check_address(self, address)
    return _connect(self, address)


def connect_ex(self, address):
    _check_address(self, address)
    return _connect_ex(self, address)


def sendto(self, data, *args):
    _check_address(self, args[-1])
    return _sendto(self, data, *args)


socket.getaddrinfo = getaddrinfo
socket.gethostbyname = gethostbyname
socket.gethostbyname_ex = gethostbyname_ex
socket.socket.connect = connect
socket.socket.connect_ex = connect_ex
socket.socket.sendto = sendto
