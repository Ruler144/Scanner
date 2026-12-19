"""Guard against accidental outbound requests. This is not a kernel firewall."""
import socket
import sys

from .config import Config


def install(config: Config):
    allowed = set()
    if config.mode == "hardware":
        allowed.update(((socket.SOCK_STREAM, (config.ip, 554)),
                        (socket.SOCK_DGRAM, (config.ip, 50536))))

    def enforce(event, args):
        if event == "socket.connect":
            sock, address = args
            # Local asyncio uses socketpair(), not connect().
            if sock.family == socket.AF_INET and (sock.type, address) in allowed:
                return
        elif event not in ("socket.sendto", "socket.sendmsg", "socket.getaddrinfo",
                           "socket.gethostbyname", "socket.gethostbyaddr",
                           "socket.getnameinfo"):
            return
        raise PermissionError("Outbound destination denied")

    sys.addaudithook(enforce)


def restrict_container(*, allow_scanner: bool):
    """Add a Linux syscall filter before worker creation. Keep Docker's filter too.

    libseccomp supplies the syscall numbers and compiles the rules. On x86-64
    send() uses sendto() with a null destination, including for web responses.
    A connected UDP socket also uses this form for the fixed GSI request.
    """
    import ctypes as c
    import errno

    class ArgCompare(c.Structure):
        _fields_ = [("arg", c.c_uint), ("op", c.c_int),
                    ("a", c.c_uint64), ("b", c.c_uint64)]

    allow, deny = 0x7fff0000, 0x00050000 | errno.EPERM  # SCMP_ACT_ALLOW / ERRNO
    lib = c.CDLL("libseccomp.so.2")
    lib.seccomp_init.argtypes = [c.c_uint32]
    lib.seccomp_init.restype = c.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [c.c_char_p]
    lib.seccomp_rule_add_array.argtypes = [
        c.c_void_p, c.c_uint32, c.c_int, c.c_uint, c.POINTER(ArgCompare)]
    lib.seccomp_load.argtypes = [c.c_void_p]
    lib.seccomp_release.argtypes = [c.c_void_p]
    lib.seccomp_release.restype = None
    ctx = lib.seccomp_init(allow)
    if not ctx:
        raise RuntimeError("Could not initialize container network restrictions")
    try:
        blocked = ["sendmsg", "sendmmsg", "io_uring_setup", "sendto"]
        if not allow_scanner:
            blocked.append("connect")
        for name in blocked:
            code = lib.seccomp_syscall_resolve_name(name.encode())
            # Argument 4 (zero-based) is the destination sockaddr pointer.
            rule = ArgCompare(4, 1, 0, 0) if name == "sendto" else None  # SCMP_CMP_NE
            if code < 0 or lib.seccomp_rule_add_array(ctx, deny, code, int(rule is not None), rule):
                raise RuntimeError("Cannot install container network rule")
        if lib.seccomp_load(ctx):
            raise RuntimeError("Cannot enforce container network restrictions")
    finally:
        lib.seccomp_release(ctx)
