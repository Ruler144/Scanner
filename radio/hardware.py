"""Read-only SDS200 receiver. See docs/protocol.md for unverified wire assumptions."""
import re
import select
import socket
from contextlib import ExitStack, suppress
from threading import Event
from time import monotonic
from xml.etree.ElementTree import Element, tostring

from .config import validate_ip, validate_port
from .model import Sink
from .rtp import MAX_DATAGRAM, RTPStream
from .status_xml import load_xml

RTP_BIND = "0.0.0.0"
RTSP_PORT = 554
STATUS_PORT = 50536
PATH = "/au:scanner.au"
AUDIO_TIMEOUT = 5.0
CONTROL_TIMEOUT = 3.0
TEARDOWN_TIMEOUT = 0.5
POLL_PERIOD = 0.25
STATUS_TIMEOUT = 0.5
MAX_HEADER = 4096
MAX_SDP = 8192
MAX_STATUS = 32768
MAX_FRAGMENT = 8192


class ProtocolError(Exception):
    """Discard the protocol state. Never put remote text in this exception."""


class StatusReport:
    """Virtual Serial §3. Ordered, individually framed XML documents per poll."""

    def __init__(self, sent: float):
        self.sent = sent
        self.size = 0
        self.number = 1
        self.kind = None
        self.root: Element | None = None
        self.complete = False

    def append(self, packet: bytes, now: float) -> bytes | None:
        self.size += len(packet)
        if (self.complete or now - self.sent >= STATUS_TIMEOUT or self.number > 32
                or not 0 < len(packet) <= MAX_FRAGMENT or self.size > MAX_STATUS):
            raise ProtocolError

        kind = b""
        if packet.startswith((b"GSI,", b"PSI,")):
            kind, packet = packet[:3], packet[4:].removeprefix(b"<XML>,")
        if self.kind is not None and kind != self.kind:
            raise ProtocolError
        self.kind = kind
        packet = packet.strip()
        # The network PDF depicts fragments ending at a self-closing Footer.
        # Accept either that form or an explicitly closed root.
        if not packet.endswith(b"</ScannerInfo>"):
            if b"<Footer " not in packet or not packet.endswith(b"/>"):
                raise ProtocolError
            packet += b"</ScannerInfo>"
        try:
            root = load_xml(packet)
        except ValueError:
            raise ProtocolError from None
        if root.tag != "ScannerInfo":
            raise ProtocolError
        footers = list(root.iter("Footer"))
        if not footers:
            # The remote-command snapshot example shows no Footer. This is
            # allowed only for a complete, stand-alone ScannerInfo snapshot.
            if self.number != 1:
                raise ProtocolError
            self.complete = True
            return packet
        footer = footers[0]
        if (len(footers) != 1 or not len(root) or root[-1] is not footer
                or set(footer.attrib) != {"No", "EOT"}
                or len(footer) or footer.get("No") != str(self.number)
                or footer.get("EOT") not in ("0", "1")):
            raise ProtocolError
        root.remove(footer)
        if self.root is None:
            self.root = root
        else:
            if self.root.attrib != root.attrib:
                raise ProtocolError
            self.root.extend(root)
        self.number += 1
        if footer.get("EOT") == "1":
            self.complete = True
            result = tostring(self.root, encoding="utf-8")
            if len(result) > MAX_STATUS:
                raise ProtocolError
            return result
        return None


class StatusPoll:
    """One connected ephemeral socket per request limits cross-poll confusion."""

    def __init__(self, ip: str):
        self.ip = ip
        self.next_poll = 0.0
        self.sock: socket.socket | None = None
        self.report: StatusReport | None = None

    def close(self) -> None:
        if self.sock:
            self.sock.close()
            self.sock = None
        self.report = None

    def update(self, now: float) -> None:
        if self.report and now - self.report.sent >= STATUS_TIMEOUT:
            self.close()
        if self.sock or now < self.next_poll:
            return
        self.next_poll = now + POLL_PERIOD
        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.sock.setblocking(False)
            self.sock.connect((self.ip, STATUS_PORT))  # kernel enforces UDP peer
            self.sock.send(b"GSI\r")
            self.report = StatusReport(now)
        except OSError:
            self.close()  # status loss must not halt audio

    def receive(self) -> bytes | None:
        if self.sock and self.report:
            try:
                xml = self.report.append(self.sock.recv(MAX_FRAGMENT + 1), monotonic())
                if xml is not None:
                    self.close()
                return xml
            except (ProtocolError, OSError):
                self.close()
        return None


def _response(data: bytearray, seq: int) -> tuple[dict[str, str], bytes] | None:
    """Consume exactly one RTSP response. Only one request may be outstanding."""
    pivot = data.find(b"\r\n\r\n")
    if pivot < 0:
        if len(data) > MAX_HEADER:
            raise ProtocolError
        return None
    if pivot > MAX_HEADER:
        raise ProtocolError
    try:
        lines = data[:pivot].decode("ascii").split("\r\n")
    except UnicodeError:
        raise ProtocolError from None
    if not re.fullmatch(r"RTSP/1\.0 200(?: [ -~]*)?", lines[0]):
        raise ProtocolError
    headers = {}
    for line in lines[1:]:
        key, sep, value = line.partition(":")
        key = key.lower()
        if (not sep or not re.fullmatch("[a-z0-9-]+", key) or key in headers
                or not re.fullmatch(r"[\t -~]*", value)):
            raise ProtocolError
        headers[key] = value.strip()
    size = headers.get("content-length", "0")
    if (headers.get("cseq") != str(seq) or not re.fullmatch("[0-9]{1,5}", size)
            or int(size) > MAX_SDP or "transfer-encoding" in headers):
        raise ProtocolError
    body = data[pivot + 4:]
    if len(body) < int(size):
        return None
    if len(body) > int(size):
        raise ProtocolError
    data.clear()
    return headers, bytes(body)


def _track(base: str, sdp: bytes) -> str:
    """Only use the configured resource, optionally with one safe track segment."""
    media = False
    audio = False
    control = ""
    for line in sdp.decode("ascii", "replace").splitlines():
        if line.startswith("m="):
            if audio:
                break
            media = True
            fields = line.split()
            audio = (len(fields) >= 4 and fields[0] == "m=audio"
                     and fields[2] == "RTP/AVP" and "0" in fields[3:])
        elif media and audio:
            if line.startswith("a=control:"):
                control = line[10:].strip()
            if re.match(r"a=rtpmap:0\s", line) and not re.fullmatch(
                    r"a=rtpmap:0\s+PCMU/8000(?:/1)?", line, re.I):
                raise ProtocolError
    if not audio:
        raise ProtocolError
    track = "trackID=1"
    if control not in (track, base + "/" + track):
        raise ProtocolError
    return base + "/" + track


def _transport(value: str, ip: str, port: int) -> tuple[int, int | None]:
    fields = value.lower().split(";")
    if fields[0] not in ("rtp/avp", "rtp/avp/udp"):
        raise ProtocolError
    params = {}
    for field in fields[1:]:
        key, _, item = field.strip().partition("=")
        if key in params:
            raise ProtocolError
        params[key] = item
    if ("unicast" not in params or "multicast" in params or "interleaved" in params
            or params.get("source", ip) != ip
            or params.get("client_port") != str(port)):
        raise ProtocolError
    remote = params.get("server_port", "")
    if not re.fullmatch(r"[0-9]{1,5}", remote) or not 0 < int(remote) <= 65535:
        raise ProtocolError
    ssrc = params.get("ssrc")
    if ssrc is not None and not re.fullmatch(r"[a-f0-9]{1,8}", ssrc):
        raise ProtocolError
    return int(remote), int(ssrc, 16) if ssrc else None


class Control:
    """No redirects, proxy lookup, arbitrary commands or addresses from SDP."""

    def __init__(self, sock: socket.socket, ip: str):
        self.sock = sock
        self.ip = ip
        self.base = f"rtsp://{ip}:{RTSP_PORT}{PATH}"
        self.cseq = 0
        self.session = ""
        self.buffer = bytearray()
        self.interval = 15.0

    def _send(self, method: str, uri: str, extra: str = "") -> None:
        self.cseq += 1
        session = f"Session: {self.session}\r\n" if self.session else ""
        wire = f"{method} {uri} RTSP/1.0\r\nCSeq: {self.cseq}\r\nUser-Agent: PrivateRadio/1\r\n{session}{extra}\r\n"
        self.sock.sendall(wire.encode("ascii"))

    def receive(self) -> tuple[dict[str, str], bytes] | None:
        chunk = self.sock.recv(4096)
        if not chunk:
            raise ProtocolError
        self.buffer.extend(chunk)
        reply = _response(self.buffer, self.cseq)
        if reply and self.session:
            token = reply[0].get("session", self.session).split(";")[0]
            if token != self.session:
                raise ProtocolError
        return reply

    def _wait(self, stop: Event) -> tuple[dict[str, str], bytes]:
        deadline = monotonic() + CONTROL_TIMEOUT
        while not stop.is_set() and monotonic() < deadline:
            if select.select([self.sock], [], [], 0.1)[0]:
                response = self.receive()
                if response:
                    return response
        raise ProtocolError

    def start(self, port: int, stop: Event) -> tuple[int, int | None]:
        self.sock.settimeout(CONTROL_TIMEOUT)
        self.sock.connect((self.ip, RTSP_PORT))
        self.sock.settimeout(0.5)
        self._send("OPTIONS", self.base)
        self._wait(stop)
        self._send("DESCRIBE", self.base, "Accept: application/sdp\r\n")
        _, sdp = self._wait(stop)
        track = _track(self.base, sdp)
        transport = f"Transport: RTP/AVP;unicast;client_port={port}\r\n"
        self._send("SETUP", track, transport)
        headers, _ = self._wait(stop)
        token, *options = headers.get("session", "").split(";")
        if not re.fullmatch("[A-Za-z0-9_.+~-]{1,128}", token):
            raise ProtocolError
        self.session = token
        for option in options:
            if option.strip().lower().startswith("timeout="):
                seconds = option.split("=", 1)[1]
                if not re.fullmatch("[0-9]{1,5}", seconds) or int(seconds) < 2:
                    raise ProtocolError
                self.interval = min(self.interval, int(seconds) / 2)
        remote = _transport(headers.get("transport", ""), self.ip, port)
        self._send("PLAY", self.base + "/", "Range: npt=0.000-\r\n")
        self._wait(stop)
        return remote

    def keepalive(self) -> None:
        self._send("GET_PARAMETER", self.base + "/")

    def close(self) -> None:
        """Release the scanner's only audio session before closing the socket.

        Closing at once while a reply is unread or on its way makes the kernel
        reset the connection. The scanner may then never process TEARDOWN, and
        would refuse the next session. Wait briefly for its answer instead.
        """
        if not self.session:
            return
        with suppress(OSError):
            self._send("TEARDOWN", self.base + "/")
            deadline = monotonic() + TEARDOWN_TIMEOUT
            answer = b""
            wanted = f"cseq: {self.cseq}\r\n".encode()
            while (left := deadline - monotonic()) > 0 and len(answer) <= MAX_HEADER:
                if not select.select([self.sock], [], [], left)[0]:
                    break
                chunk = self.sock.recv(4096)
                if not chunk:
                    break
                # An earlier keepalive reply can arrive first. Keep reading.
                answer += chunk.lower()
                if wanted in answer and answer.endswith(b"\r\n\r\n"):
                    break


class Hardware:
    def __init__(self, ip: str, rtp_port: int):
        self.ip = validate_ip(ip)
        self.rtp_port = validate_port(rtp_port)
        self._excluded = False

    def run(self, sink: Sink, stop: Event) -> None:
        delay = 1
        while not stop.is_set():
            started = monotonic()
            try:
                self._attempt(sink, stop)
            except (OSError, ProtocolError):
                pass  # only the offline state crosses the trust boundary
            finally:
                sink.connection(False)
            if monotonic() - started > 30:
                delay = 1
            stop.wait(delay)
            delay = min(30, delay * 2)

    def _drain(self, stream: RTPStream, sink: Sink) -> None:
        """Finish only accepted packets. Never publish teardown audio to listeners."""
        if not self._excluded:
            for pcm, gap in stream.flush():
                sink.archive_audio(pcm, gap)

    def _attempt(self, sink: Sink, stop: Event) -> None:
        with ExitStack() as stack:
            audio = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            audio.bind((RTP_BIND, self.rtp_port))
            audio.setblocking(False)
            status = StatusPoll(self.ip)
            stack.callback(status.close)
            tcp = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
            control = Control(tcp, self.ip)
            stack.callback(control.close)
            server_port, ssrc = control.start(self.rtp_port, stop)
            peer = (self.ip, server_port)
            stream = RTPStream(ssrc)
            # A retry starts with fresh RTP ordering but the same exclusion.
            # Otherwise a reordered pre-clear packet could survive in the new
            # decoder until the first explicit clearance arrives.
            stream.exclude(self._excluded)
            # Runs on stop and on any transport failure, before run() closes
            # the segment. An ordinary timer flush has already popped its data.
            stack.callback(self._drain, stream, sink)
            online = False
            last = monotonic()
            keepalive = last
            pending_until = 0.0
            while not stop.is_set():
                now = monotonic()
                if now - last >= AUDIO_TIMEOUT or (pending_until and now >= pending_until):
                    raise ProtocolError
                if now >= keepalive and not pending_until:
                    control.keepalive()
                    pending_until = now + min(CONTROL_TIMEOUT, control.interval)
                status.update(now)
                readers = [tcp, audio]
                if status.sock:
                    readers.append(status.sock)
                ready = select.select(readers, [], [], 0.05)[0]
                # A ready exclusion must win even on simultaneous control loss.
                if status.sock in ready:
                    xml = status.receive()
                    if xml is not None:
                        self._excluded = bool(sink.status(xml))
                        stream.exclude(self._excluded)
                if stop.is_set():
                    break
                if tcp in ready:
                    if not pending_until:
                        raise ProtocolError
                    if control.receive():
                        pending_until = 0.0
                        keepalive = monotonic() + control.interval
                frames = []
                if audio in ready:
                    try:
                        packet, source = audio.recvfrom(MAX_DATAGRAM + 1)
                    except BlockingIOError:
                        continue
                    if source == peer:
                        frames = stream.feed(packet)
                if monotonic() - last >= 0.08:
                    frames.extend(stream.flush())
                for pcm, gap in frames:
                    if stop.is_set():
                        sink.archive_audio(pcm, gap)
                        continue
                    if not online:
                        sink.connection(True)
                        online = True
                    last = monotonic()
                    sink.audio(pcm, gap)
