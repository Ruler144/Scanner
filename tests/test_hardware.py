"""Synthetic wire examples, plus an end-to-end loopback fake RTSP peer."""
import socket
import struct
import unittest
from select import select
from threading import Event, Thread
from time import monotonic
from unittest.mock import patch

from radio import hardware
from radio.hardware import Hardware, ProtocolError, StatusReport
from radio.rtp import RTPStream
from radio.status_xml import parse_status


def rtp(seq, ts, payload=b"\xff" * 160, *, flags=128, pt=0, ssrc=77):
    return struct.pack("!BBHII", flags, pt, seq, ts, ssrc) + payload


class RTPTests(unittest.TestCase):
    def test_reorder_duplicates_wrap_and_noise(self):
        stream = RTPStream()
        self.assertEqual(stream.feed(rtp(65535, 2**32 - 160)), [(bytes(320), False)])
        self.assertEqual(stream.feed(rtp(65535, 2**32 - 160)), [])
        self.assertEqual(stream.feed(rtp(1, 160)), [])
        self.assertEqual(stream.feed(rtp(1, 160)), [])
        self.assertEqual(stream.feed(rtp(0, 0, ssrc=88)), [])
        self.assertEqual(stream.feed(rtp(0, 0)), [(bytes(320), False)] * 2)
        self.assertEqual(stream.feed(rtp(2, 0)), [])  # timestamp regresses
        self.assertEqual(stream.feed(rtp(3, 320)), [(bytes(320), False)])

    def test_loss_and_gap_insertion_cap(self):
        stream = RTPStream()
        stream.feed(rtp(0, 0))
        self.assertFalse(stream.feed(rtp(2, 320)))
        self.assertFalse(stream.feed(rtp(3, 480)))
        self.assertEqual(stream.feed(rtp(4, 640)),
                         [(bytes(640), True)] + [(bytes(320), False)] * 2)
        self.assertEqual(stream.feed(rtp(5, 2**30)), [(bytes(3520), True)])
        self.assertEqual(stream.feed(rtp(2048, 2**30 + 160)), [(bytes(320), True)])
        self.assertFalse(stream.feed(rtp(2050, 2**30 + 480)))
        self.assertEqual(stream.flush(), [(bytes(640), True)])
        self.assertFalse(stream.flush())

    def test_payload_extension_padding_and_pcmu(self):
        stream = RTPStream()
        for invalid in (b"\x80", rtp(0, 0, pt=8), rtp(0, 0, flags=64),
                        rtp(0, 0, b"\x00", flags=0xa0),
                        rtp(0, 0, b"\x02", flags=0xa0),
                        rtp(0, 0, b"\x00", flags=0x90),
                        rtp(0, 0, b"\xff" * 1601),
                        rtp(0, 0, b"\xff" * 5000)):
            self.assertEqual(stream.feed(invalid), [])
        # 1 CSRC, one extension word, PT0 + marker, 3 PCMU samples and 2 pad octets.
        payload = b"abcd\x00\x00\x00\x01abcd\x00\x80\xff\x00\x02"
        self.assertEqual(stream.feed(rtp(0, 0, payload, flags=0xb1, pt=128)),
                         [(struct.pack("<hhh", -32124, 32124, 0), False)])


XML = b'<ScannerInfo><Property Mute="Unmute" /></ScannerInfo>'


def fragment(no, end=False, *, content=b"", close=True, kind=b"GSI"):
    return (
        kind + b',<XML>,\r<?xml version="1.0" encoding="utf-8"?>\r'
        + b'<ScannerInfo>' + content
        + f'<Footer No="{no}" EOT="{int(end)}"/>'.encode()
        + (b"</ScannerInfo>" if close else b"") + b"\r"
    )


FIRST = fragment(1, content=b'<System Name="Autumn"/>', close=False)
SECOND = fragment(2, True, content=b'<Property Mute="Unmute"/>')
SDP = b"v=0\r\nm=audio 0 RTP/AVP 0\r\na=rtpmap:0 PCMU/8000\r\na=control:trackID=1\r\n"


class ControlTests(unittest.TestCase):
    def test_target_and_port_policy(self):
        self.assertEqual(Hardware("10.0.0.1", 44000).ip, "10.0.0.1")
        for target in ("8.8.8.8", "localhost", "127.0.0.1", "::1", "10.1.1.255",
                       "10.1.2.3\r\nHOLD", "0.0.0.0", "192.168.2.0"):
            with self.assertRaises(ValueError):
                Hardware(target, 44000)
        for port in (1023, 8080, 50536, 65535, 65536):
            with self.assertRaises(ValueError):
                Hardware("192.168.2.10", port)

    def test_partial_responses_and_cseq(self):
        first = bytearray(b"RTSP/1.0 200 OK\r\nCSeq: 1\r\nContent-Length: 2\r\n\r\nx")
        self.assertIsNone(hardware._response(first, 1))
        first.extend(b"y")
        self.assertEqual(hardware._response(first, 1)[1], b"xy")
        for invalid in (b"x" * 4097, b"RTSP/1.0 503 Busy\r\n\r\n",
                        b"RTSP/1.0 200 OK\r\nCSeq: 1\r\nCSeq: 1\r\n\r\n",
                        b"RTSP/1.0 200 OK\r\nCSeq: 1\r\nContent-Length: 9000\r\n\r\n",
                        b"RTSP/1.0 200 OK\r\nCSeq: 2\r\n\r\n"):
            with self.assertRaises(ProtocolError):
                hardware._response(bytearray(invalid), 1)

    def test_close_waits_for_teardown_answer(self):
        # An early close resets the connection, which can hide TEARDOWN from
        # the scanner and leave its single audio session occupied.
        for answers in (True, False):
            with self.subTest(answers=answers):
                client, scanner = socket.socketpair()
                with client, scanner, patch.object(hardware, "TEARDOWN_TIMEOUT", .2):
                    control = hardware.Control(client, "10.0.0.1")
                    control.session = "abc"
                    control.cseq = 6
                    closed = Event()
                    worker = Thread(target=lambda: (control.close(), closed.set()), daemon=True)
                    worker.start()
                    scanner.settimeout(2)
                    self.assertTrue(scanner.recv(4096).startswith(b"TEARDOWN "))
                    scanner.sendall(b"RTSP/1.0 200 OK\r\nCSeq: 6\r\n\r\n")  # late keepalive reply
                    self.assertFalse(closed.wait(.05))
                    if answers:
                        scanner.sendall(b"RTSP/1.0 200 OK\r\nCSeq: 7\r\n\r\n")
                    self.assertTrue(closed.wait(.1 if answers else 2))
                    worker.join(2)

    def test_reject_control_redirects_and_wrong_audio(self):
        base = "rtsp://10.0.0.1:554/au:scanner.au"
        self.assertEqual(hardware._track(base, SDP), base + "/trackID=1")
        for invalid in (SDP.replace(b"PCMU", b"PCMA"),
                        SDP.replace(b"AVP 0", b"AVP 8"),
                        SDP.replace(b"trackID=1", b"../command"),
                        SDP.replace(b"trackID=1", b"rtsp://other/")):
            with self.assertRaises(ProtocolError):
                hardware._track(base, invalid)

    def test_reject_wrong_transport(self):
        ok = "RTP/AVP/UDP;unicast;client_port=42000;server_port=3000;ssrc=abcd0000"
        self.assertEqual(hardware._transport(ok, "10.0.0.1", 42000), (3000, 0xabcd0000))
        for invalid in (ok.replace("UDP", "TCP"), ok.replace("unicast", "multicast"),
                        ok.replace("42000", "42002"), ok + ";source=10.0.0.2",
                        ok.replace("=3000", "=65536"), ok + ";ssrc=1", ok + ";interleaved=0-1"):
            with self.assertRaises(ProtocolError):
                hardware._transport(invalid, "10.0.0.1", 42000)

    def test_xml_framing_and_order(self):
        for prefix in (b"PSI,<XML>,\r", b"GSI,<XML>,\r", b""):
            self.assertEqual(StatusReport(0).append(prefix + XML + b"\r", 0), XML)
        report = StatusReport(0)
        self.assertIsNone(report.append(FIRST, 0))
        result = report.append(SECOND, 0.1)
        self.assertNotIn(b"Footer", result)
        self.assertEqual(parse_status(result).channel.system, "Autumn")
        with self.assertRaises(ProtocolError):
            report.append(SECOND, 0.2)
        for bad in (XML[18:], XML + b"extra", XML * 200, b"CMD,OK", SECOND,
                    fragment(0), fragment(1, 2), fragment(1, content=b"<Footer/>"),
                    fragment(1, content=b"<Broken>"), b"<!DOCTYPE x>" + XML):
            with self.assertRaises(ProtocolError):
                StatusReport(0).append(bad, 0)
        for bad in (FIRST, XML, fragment(3, True),
                    fragment(2, True, kind=b"PSI"),
                    SECOND.replace(b"<ScannerInfo>", b'<ScannerInfo Mode="other">')):
            with self.assertRaises(ProtocolError):
                report = StatusReport(0)
                report.append(FIRST, 0)
                report.append(bad, 0)

    def test_xml_size_and_time_limits(self):
        with self.assertRaises(ProtocolError):
            StatusReport(0).append(XML, 1)
        with self.assertRaises(ProtocolError):
            report = StatusReport(0)
            for i in range(1, 34):
                report.append(fragment(i), 0)
        with self.assertRaises(ProtocolError):
            report = StatusReport(0)
            for i in range(1, 6):
                report.append(fragment(i, content=b" " * 7500), 0)

    def test_retries_are_bounded(self):
        stop = Event()
        delays = []

        def step(seconds):
            delays.append(seconds)
            if len(delays) == 8:
                stop.set()

        with patch.object(Hardware, "_attempt", side_effect=OSError), patch.object(stop, "wait", step):
            Hardware("10.0.0.1", 44000).run(Capture(), stop)
        self.assertEqual(delays, [1, 2, 4, 8, 16, 30, 30, 30])


class Capture:
    def __init__(self):
        self.states = []
        self.frames = []
        self.drained = []
        self.snapshot = Event()
        self.received = Event()
        self.lost = Event()

    def connection(self, online):
        self.states.append(online)
        if not online:
            self.lost.set()

    def status(self, xml):
        parse_status(xml)
        self.snapshot.set()

    def audio(self, pcm, gap=False):
        self.frames.append((pcm, gap))
        self.received.set()

    def archive_audio(self, pcm, gap=False):
        self.drained.append((pcm, gap))


LOOP = "127.0.0.1"


class LocalWireTest(unittest.TestCase):
    def bound(self, kind=socket.SOCK_DGRAM):
        sock = self.enterContext(socket.socket(socket.AF_INET, kind))
        sock.bind((LOOP, 0))
        sock.settimeout(4)
        return sock

    def even_port(self):
        for _ in range(32):
            sock = self.bound()
            port = sock.getsockname()[1]
            sock.close()
            if port % 2 == 0 and port != 50536:
                return port
        self.fail("no even temporary port")

    def test_status_source_and_timeout(self):
        sender, wrong = self.bound(), self.bound()
        self.enterContext(patch.object(hardware, "STATUS_PORT", sender.getsockname()[1]))
        poll = hardware.StatusPoll(LOOP)
        self.addCleanup(poll.close)
        start = monotonic()
        poll.update(start)
        query, peer = sender.recvfrom(1024)
        self.assertEqual(query, b"GSI\r")
        wrong.sendto(XML, peer)
        sender.sendto(FIRST, peer)
        self.assertTrue(select([poll.sock], [], [], 1)[0])
        self.assertIsNone(poll.receive())
        old = poll.sock
        poll.update(start + 1)
        self.assertEqual(old.fileno(), -1)
        self.assertIsNotNone(poll.sock)
        self.assertEqual(poll.report.number, 1)

    def test_negotiate_keepalive_source_filter_loss_recovery_and_stop(self):
        control = self.bound(socket.SOCK_STREAM)
        control.listen()
        status, sender, wrong = self.bound(), self.bound(), self.bound()
        client = self.even_port()
        server = sender.getsockname()[1]
        stop = Event()
        capture = Capture()
        self.enterContext(patch.object(hardware, "STATUS_PORT", status.getsockname()[1]))
        self.enterContext(patch.object(hardware, "RTSP_PORT", control.getsockname()[1]))
        self.enterContext(patch.object(hardware, "RTP_BIND", LOOP))
        with patch.object(hardware, "validate_ip", return_value=LOOP):
            receiver = Hardware(LOOP, client)
        worker = Thread(target=receiver.run, args=(capture, stop), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 4)
        self.addCleanup(stop.set)
        base = f"rtsp://{LOOP}:{hardware.RTSP_PORT}/au:scanner.au"

        for attempt in range(2):
            with control.accept()[0] as conn:
                conn.settimeout(3)
                with conn.makefile("rb") as stream:
                    def request(method, seq, headers="", body=b""):
                        uri = base + ("/trackID=1" if method == "SETUP" else "/" if seq >= 4 else "")
                        line = f"{method} {uri} RTSP/1.0\r\n"
                        self.assertEqual(stream.readline(), line.encode())
                        self.assertEqual(stream.readline(), f"CSeq: {seq}\r\n".encode())
                        self.assertEqual(stream.readline(), b"User-Agent: PrivateRadio/1\r\n")
                        if seq >= 4:
                            self.assertEqual(stream.readline(), b"Session: abc-123\r\n")
                        if method == "SETUP":
                            ports = f"Transport: RTP/AVP;unicast;client_port={client}\r\n"
                            self.assertEqual(stream.readline(), ports.encode())
                        if method in ("PLAY", "DESCRIBE"):
                            stream.readline()
                        self.assertEqual(stream.readline(), b"\r\n")
                        if method != "TEARDOWN":
                            head = f"RTSP/1.0 200 OK\r\nCSeq: {seq}\r\n{headers}Content-Length: {len(body)}\r\n\r\n"
                            conn.sendall(head.encode() + body)

                    request("OPTIONS", 1)
                    request("DESCRIBE", 2, body=SDP)
                    request("SETUP", 3, "Session: abc-123;timeout=2\r\n"
                            f"Transport: RTP/AVP;unicast;client_port={client};server_port={server};source={LOOP};ssrc=0000004d\r\n")
                    request("PLAY", 4)
                    request("GET_PARAMETER", 5)
                    query, peer = status.recvfrom(1024)
                    self.assertEqual(query, b"GSI\r")
                    if not attempt:
                        status.sendto(FIRST, peer)
                        status.sendto(SECOND, peer)
                        self.assertTrue(capture.snapshot.wait(1))
                    capture.received.clear()
                    wrong.sendto(rtp(0, 0), (LOOP, client))
                    sender.sendto(rtp(0, 0, ssrc=555), (LOOP, client))
                    sender.sendto(rtp(0, 0, b"\x80"), (LOOP, client))
                    self.assertTrue(capture.received.wait(1))
                    self.assertEqual(capture.frames[-1], (struct.pack("<h", 32124), False))
                    if attempt:
                        request("GET_PARAMETER", 6)
                        stop.set()
                        request("TEARDOWN", 7)
            if not attempt:
                self.assertTrue(capture.lost.wait(1))
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(capture.states, [True, False, True, False])
