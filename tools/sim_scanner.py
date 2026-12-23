"""Test-only SDS200 stand-in that follows Uniden's published RTSP and UDP examples.

It plays the same fabricated calls as the demo. Never run it on a home network.
"""
import argparse
import re
import select
import socket
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from radio.demo import FRAME_MS, frames

SSRC = 0x7812
SESSION = "0012345678"


def reply(request, ip, server_port, packets):
    """One response, in the layout of the RTSP PDF's sequence table."""
    method, uri, _ = request.split("\r\n", 1)[0].split(" ")
    seq = re.search(r"^CSeq: (\d+)", request, re.M)[1]
    head, body = [f"CSeq: {seq}"], ""
    if method == "DESCRIBE":
        body = ("v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=scanner.au\r\nc=IN IP4 0.0.0.0\r\nt=0 0\r\n"
                "a=sdplang:en\r\na=control:*\r\nm=audio 0 RTP/AVP 0\r\na=control:trackID=1\r\n")
        head += [f"Content-Base: {uri}/", "Content-Type: application/sdp"]
    elif method == "SETUP":
        port = re.search(r"client_port=(\d+)", request)[1]
        packets["client"] = int(port)
        head += [f"Transport: RTP/AVP;unicast;client_port={port};source={ip};"
                 f"server_port={server_port};ssrc={SSRC:08X}", f"Session: {SESSION};timeout=60"]
    elif method == "PLAY":
        packets["playing"] = True
        head += [f"Session: {SESSION}", "Range: npt=0.0-596.48",
                 f"RTP-Info: url={uri}trackID=1;seq=1;rtptime=0"]
    elif method == "TEARDOWN":
        packets["playing"] = False
        print("TEARDOWN", flush=True)
    else:
        head += ["Supported: play.basic, con.persistent",
                 "Public: DESCRIBE, SETUP, TEARDOWN, PLAY, OPTIONS, GET_PARAMETER"]
    if body:
        head.append(f"Content-Length: {len(body)}")
    return ("RTSP/1.0 200 OK\r\n" + "\r\n".join(head) + "\r\n\r\n" + body).encode()


def serve(ip):
    control, status, audio = socket.socket(), socket.socket(type=socket.SOCK_DGRAM), socket.socket(type=socket.SOCK_DGRAM)
    control.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    control.bind((ip, 554))
    control.listen(1)
    status.bind((ip, 50536))
    audio.bind((ip, 0))
    print("READY", flush=True)
    conn, peer, buffer, state = None, None, "", {}
    source, xml, deadline, sent = frames(), b"", time.monotonic(), 0
    while True:
        ready = select.select([s for s in (conn or control, status) if s], [], [],
                              max(0, deadline - time.monotonic()))[0]
        if conn is None and control in ready:
            conn, peer = control.accept()
            print("CONNECTED", flush=True)
        elif conn in ready:
            data = conn.recv(4096).decode("ascii")
            buffer += data
            while "\r\n\r\n" in buffer:
                request, _, buffer = buffer.partition("\r\n\r\n")
                conn.sendall(reply(request, ip, audio.getsockname()[1], state))
            if not data:
                conn.close()
                conn, buffer, state = None, "", {}
        if status in ready:
            query, client = status.recvfrom(64)
            if query == b"GSI\r" and xml:
                # §3 ends each datagram at the Footer, without closing the root.
                status.sendto(b"GSI,<XML>,\r" + xml.replace(b"</ScannerInfo>", b'<Footer No="1" EOT="1"/>') + b"\r", client)
        if time.monotonic() >= deadline:
            deadline += FRAME_MS / 1000
            try:
                update, packet = next(source)
            except StopIteration:
                source = frames()
                continue
            xml = update or xml
            if state.get("playing"):
                # One continuous stream, unlike the demo's repeated cycles.
                sent += 1
                header = struct.pack("!BBHII", 0x80, 0, sent % 65536, sent * 160 % 2**32, SSRC)
                audio.sendto(header + packet[12:], (peer[0], state["client"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ip")
    serve(parser.parse_args().ip)
