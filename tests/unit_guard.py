"""sitecustomize used by run-parallel unit children to reject real external effects."""
import os
import socket
import subprocess
import sys
import time


_path = os.environ.get("FLOWY_UNIT_GUARD_FILE")


def _deny(kind, *args, **kwargs):
    if _path:
        fd = os.open(_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, (kind + "\n").encode())
        finally:
            os.close(fd)
    raise RuntimeError("unit boundary guard blocked " + kind)


def _audit(event, _args):
    if event.startswith(("subprocess.", "os.exec")) or event in ("os.system", "socket.connect", "socket.getaddrinfo"):
        _deny("audit:" + event)


sys.addaudithook(_audit)


_Popen = subprocess.Popen


class _GuardedPopen(_Popen):
    def __init__(self, *args, **kwargs):
        _deny("subprocess.Popen")


subprocess.Popen = _GuardedPopen
for _name in ("run", "call", "check_call", "check_output"):
    setattr(subprocess, _name, (lambda name: lambda *a, **kw: _deny("subprocess." + name))(_name))


_Socket = socket.socket


class _GuardedSocket(_Socket):
    def connect(self, *args, **kwargs):
        return _deny("socket.connect")

    def connect_ex(self, *args, **kwargs):
        return _deny("socket.connect_ex")

    def sendto(self, *args, **kwargs):
        return _deny("socket.sendto")


socket.socket = _GuardedSocket
socket.create_connection = lambda *a, **kw: _deny("socket.create_connection")
socket.getaddrinfo = lambda *a, **kw: _deny("socket.getaddrinfo")
time.sleep = lambda *a, **kw: _deny("time.sleep")
