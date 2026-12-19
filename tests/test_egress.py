"""Separate subprocesses so irreversible process controls cannot affect other tests."""
import ctypes.util
import subprocess
import sys
import unittest


class OutboundTests(unittest.TestCase):
    def test_audit_hook(self):
        subprocess.run([sys.executable, "-c", """
from pathlib import Path
import sys, socket
from radio.config import Config
from radio.egress import install
install(Config(Path("."), "http://127.0.0.1:18765", trial=True))
for op in (lambda:socket.getaddrinfo("localhost", 1234),
           lambda:socket.socket().connect(("127.0.0.1", 1)),
           lambda:socket.socket(type=socket.SOCK_DGRAM).sendto(b"", ("127.0.0.1", 1))):
    try:
        op()
    except PermissionError:
        continue
    raise AssertionError("Unrestricted outbound operation")
"""], check=True)

    def test_hardware_allowlist_without_sending(self):
        subprocess.run([sys.executable, "-c", """
from pathlib import Path
import sys, socket
from radio.config import Config
from radio.egress import install
ip = "192.168.44.11"
install(Config(Path("."), "https://owner.example", mode="hardware", ip=ip))
# Dispatch audit events only, never call connect().
for kind, port in ((socket.SOCK_STREAM, 554), (socket.SOCK_DGRAM, 50536)):
    with socket.socket(type=kind) as sock:
        sys.audit("socket.connect",sock,(ip,port))
        for bad in ((ip,port+1),("192.168.44.12",port),(ip,554 if port!=554 else 50536)):
            try:
                sys.audit("socket.connect",sock,bad)
            except PermissionError:
                continue
            raise AssertionError("Wrong target accepted")
"""], check=True)

    @unittest.skipUnless(sys.platform == "linux" and ctypes.util.find_library("seccomp"),
                         "requires Linux libseccomp")
    def test_container_filter(self):
        subprocess.run([sys.executable, "-c", """
import socket, errno
from radio.egress import restrict_container
with socket.socket() as listener, socket.socket() as existing:
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    existing.connect(listener.getsockname())
    peer, _ = listener.accept()
    restrict_container(allow_scanner=False)
    peer.sendall(b"ok")
    assert existing.recv(2) == b"ok"
    assert socket.socket().connect_ex(listener.getsockname()) == errno.EPERM
    with socket.socket(type=socket.SOCK_DGRAM) as udp:
        try:
            udp.sendto(b"test", listener.getsockname())
        except PermissionError:
            pass
        else:
            raise AssertionError("Addressed send accepted")
"""], check=True)
