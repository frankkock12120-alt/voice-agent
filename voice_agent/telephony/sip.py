"""Minimales SIP-Telefon für ausgehende Anrufe über die Telekom.

Kann: anmelden (REGISTER), anrufen (INVITE mit G.711), Audio per RTP senden und
empfangen, auflegen (BYE), auf Auflegen der Gegenseite reagieren.
Bewusst klein gehalten und ohne Fremdbibliotheken.
"""

import logging
import queue
import random
import re
import socket
import struct
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

from ..audio import FRAME_BYTES, FRAME_SAMPLES, PT_PCMA, PT_PCMU, decode_g711, encode_g711
from .sip_check import _header, _md5, _parse_challenge, _status, resolve_server

log = logging.getLogger("voice_agent.sip")

CODECS = {PT_PCMA: "PCMA", PT_PCMU: "PCMU"}
PT_EVENT = 101
SILENCE = b"\x00" * FRAME_BYTES


class SipError(Exception):
    pass


def _headers(msg: str, name: str) -> list[str]:
    return [m.strip() for m in re.findall(rf"^{name}\s*:\s*(.+)$", msg, re.IGNORECASE | re.MULTILINE)]


def _split_list(values: list[str]) -> list[str]:
    out = []
    for v in values:
        out += [p.strip() for p in re.split(r",(?=\s*<)", v) if p.strip()]
    return out


def _uri(header_value: str) -> str:
    m = re.search(r"<([^>]+)>", header_value)
    return m.group(1) if m else header_value.split(";")[0].strip()


def _tag(header_value: str) -> str:
    m = re.search(r";\s*tag=([^;>\s]+)", header_value)
    return m.group(1) if m else ""


def _body(msg: str) -> str:
    return msg.split("\r\n\r\n", 1)[1] if "\r\n\r\n" in msg else ""


def normalize_number(number: str) -> str:
    n = re.sub(r"[^\d+]", "", number)
    if n.startswith("00"):
        n = "+" + n[2:]
    elif n.startswith("0"):
        n = "+49" + n[1:]  # deutsche Nummer ohne Ländervorwahl
    return n


# --- RTP --------------------------------------------------------------------

class RtpSession:
    """Sendet alle 20 ms einen Audioblock und nimmt eingehendes Audio entgegen."""

    def __init__(self, sock: socket.socket, remote: tuple[str, int], pt: int):
        self.sock = sock
        self.remote = remote
        self.pt = pt
        self.seq = random.randint(0, 0xFFFF)
        self.ts = random.randint(0, 0xFFFFFFFF)
        self.ssrc = random.getrandbits(32)
        self.outgoing: "queue.Queue[bytes]" = queue.Queue()
        self.incoming: "queue.Queue[bytes]" = queue.Queue()
        self.running = True
        self._buf = b""
        threading.Thread(target=self._send_loop, daemon=True).start()
        threading.Thread(target=self._recv_loop, daemon=True).start()

    def play(self, pcm: bytes) -> None:
        """PCM 8 kHz 16 bit in die Warteschlange (wird im 20-ms-Takt gesendet)."""
        self._buf += pcm
        while len(self._buf) >= FRAME_BYTES:
            self.outgoing.put(self._buf[:FRAME_BYTES])
            self._buf = self._buf[FRAME_BYTES:]

    def flush(self) -> None:
        if self._buf:
            self.outgoing.put(self._buf.ljust(FRAME_BYTES, b"\x00"))
            self._buf = b""

    @property
    def playing(self) -> bool:
        return not self.outgoing.empty() or bool(self._buf)

    def _send_loop(self) -> None:
        nxt = time.monotonic()
        while self.running:
            try:
                frame = self.outgoing.get_nowait()
            except queue.Empty:
                frame = SILENCE  # Stille senden hält die NAT-Verbindung offen
            header = struct.pack("!BBHII", 0x80, self.pt, self.seq, self.ts, self.ssrc)
            try:
                self.sock.sendto(header + encode_g711(frame, self.pt), self.remote)
            except OSError:
                pass
            self.seq = (self.seq + 1) & 0xFFFF
            self.ts = (self.ts + FRAME_SAMPLES) & 0xFFFFFFFF
            nxt += 0.02
            time.sleep(max(0.0, nxt - time.monotonic()))

    def _recv_loop(self) -> None:
        self.sock.settimeout(0.5)
        while self.running:
            try:
                data, addr = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            if len(data) < 12 or data[0] >> 6 != 2:
                continue
            pt = data[1] & 0x7F
            if pt not in CODECS:
                continue  # z. B. Tastentöne (telephone-event) ignorieren
            offset = 12 + 4 * (data[0] & 0x0F)
            if data[0] & 0x10 and len(data) >= offset + 4:  # Header-Erweiterung
                offset += 4 + 4 * struct.unpack("!H", data[offset + 2: offset + 4])[0]
            if data[0] & 0x20:  # Padding
                data = data[: len(data) - data[-1]]
            self.remote = addr  # symmetrisches RTP: dorthin antworten, woher es kommt
            self.incoming.put(decode_g711(data[offset:], pt))

    def stop(self) -> None:
        self.running = False


# --- SIP --------------------------------------------------------------------

@dataclass
class Call:
    phone: "SipPhone"
    number: str
    call_id: str
    local_tag: str
    request_uri: str
    remote_target: str = ""
    remote_tag: str = ""
    route_set: list[str] = field(default_factory=list)
    cseq: int = 1
    rtp: Optional[RtpSession] = None
    ended: threading.Event = field(default_factory=threading.Event)
    end_reason: str = ""

    @property
    def to_header(self) -> str:
        t = f"<{self.request_uri}>"
        return t + (f";tag={self.remote_tag}" if self.remote_tag else "")

    def hangup(self) -> None:
        if self.ended.is_set():
            return
        self.cseq += 1
        try:
            self.phone._transaction(
                "BYE", self.remote_target, self.call_id, self.cseq, self.local_tag, self.to_header,
                routes=self.route_set, timeout=4,
            )
        except SipError as e:
            log.warning("BYE fehlgeschlagen: %s", e)
        self._finish("aufgelegt")

    def _finish(self, reason: str) -> None:
        if not self.end_reason:
            self.end_reason = reason
        if self.rtp:
            self.rtp.stop()
        self.ended.set()


class SipPhone:
    def __init__(self, domain: str, user: str, auth_user: str, password: str, port: int = 5060):
        self.domain = domain
        self.user = user
        self.auth_user = auth_user or user
        self.password = password
        self.server = resolve_server(domain, port)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("0.0.0.0", 0))
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(self.server)
        self.local_ip = probe.getsockname()[0]
        probe.close()
        self.local_port = self.sock.getsockname()[1]
        self.public_ip, self.public_port = self.local_ip, self.local_port
        self.reg_call_id = f"{uuid.uuid4().hex}@{self.local_ip}"
        self.reg_tag = uuid.uuid4().hex[:10]
        self.reg_cseq = 0
        self.nc = 0
        self.calls: dict[str, Call] = {}
        self._responses: "dict[tuple[str, int, str], queue.Queue[str]]" = {}
        self._lock = threading.Lock()
        self._running = True
        threading.Thread(target=self._recv_loop, daemon=True).start()

    # -- Netzwerk --
    def _send(self, msg: str) -> None:
        log.debug(">>> %s", msg.split("\r\n", 1)[0])
        self.sock.sendto(msg.encode(), self.server)

    def _recv_loop(self) -> None:
        self.sock.settimeout(0.5)
        while self._running:
            try:
                data, _ = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            msg = data.decode(errors="replace")
            if not msg.strip():
                continue  # Keep-alive
            first = msg.split("\r\n", 1)[0]
            log.debug("<<< %s", first)
            if first.startswith("SIP/2.0"):
                cseq = _header(msg, "CSeq").split()
                key = (_header(msg, "Call-ID"), int(cseq[0]), cseq[1].upper())
                with self._lock:
                    q = self._responses.get(key)
                if q:
                    q.put(msg)
            else:
                self._handle_request(msg)

    def _reply(self, req: str, code: int, reason: str, extra: list[str] = (), body: str = "") -> None:
        lines = [f"SIP/2.0 {code} {reason}"]
        for name in ("Via", "Record-Route"):
            lines += [f"{name}: {v}" for v in _headers(req, name)]
        to = _header(req, "To")
        if code >= 200 and ";tag=" not in to:
            to += f";tag={uuid.uuid4().hex[:10]}"
        lines += [f"From: {_header(req, 'From')}", f"To: {to}", f"Call-ID: {_header(req, 'Call-ID')}",
                  f"CSeq: {_header(req, 'CSeq')}", *extra, f"Content-Length: {len(body.encode())}", "", body]
        self._send("\r\n".join(lines))

    def _handle_request(self, req: str) -> None:
        method = req.split(" ", 1)[0].upper()
        call = self.calls.get(_header(req, "Call-ID"))
        if method == "BYE":
            self._reply(req, 200, "OK")
            if call:
                call._finish("Gegenseite hat aufgelegt")
        elif method == "OPTIONS":
            self._reply(req, 200, "OK", [f"Allow: {self._allow}"])
        elif method == "INVITE" and call:  # Re-INVITE (z. B. Session-Timer): gleiche Medien bestätigen
            self._reply(req, 200, "OK", [f"Contact: <{self._contact_uri}>", "Content-Type: application/sdp"],
                        self._sdp(call))
        elif method == "INVITE":
            self._reply(req, 486, "Busy Here")  # eingehende Anrufe nimmt der Speedport an
        elif method == "ACK":
            pass
        else:
            self._reply(req, 200, "OK")

    _allow = "INVITE, ACK, BYE, CANCEL, OPTIONS"

    @property
    def _reg_contact_uri(self) -> str:
        # An- und Abmelden immer mit derselben Kontaktadresse, sonst lehnt der Server das Abmelden ab
        return f"sip:{self.user}@{self.local_ip}:{self.local_port};transport=udp"

    @property
    def _contact_uri(self) -> str:
        return f"sip:{self.user}@{self.public_ip}:{self.public_port};transport=udp"

    # -- Anmeldung --
    def _auth(self, resp: str, method: str, uri: str) -> str:
        code, _ = _status(resp)
        c = _parse_challenge(_header(resp, "WWW-Authenticate" if code == 401 else "Proxy-Authenticate"))
        ha1 = _md5(f"{self.auth_user}:{c['realm']}:{self.password}")
        ha2 = _md5(f"{method}:{uri}")
        fields = [f'username="{self.auth_user}"', f'realm="{c["realm"]}"', f'nonce="{c["nonce"]}"', f'uri="{uri}"']
        if "auth" in c.get("qop", "").split(","):
            self.nc += 1
            nc, cnonce = f"{self.nc:08x}", f"{random.getrandbits(64):016x}"
            response = _md5(f"{ha1}:{c['nonce']}:{nc}:{cnonce}:auth:{ha2}")
            fields += ["qop=auth", f"nc={nc}", f'cnonce="{cnonce}"']
        else:
            response = _md5(f"{ha1}:{c['nonce']}:{ha2}")
        fields += [f'response="{response}"', "algorithm=MD5"]
        if "opaque" in c:
            fields.append(f'opaque="{c["opaque"]}"')
        return f"{'Authorization' if code == 401 else 'Proxy-Authorization'}: Digest " + ", ".join(fields)

    def _build(self, method: str, uri: str, call_id: str, cseq: int, from_tag: str, to: str,
               extra: list[str] = (), body: str = "", routes: list[str] = (), branch: str = "") -> str:
        branch = branch or "z9hG4bK" + uuid.uuid4().hex[:16]
        aor = f"sip:{self.user}@{self.domain}"
        lines = [
            f"{method} {uri} SIP/2.0",
            f"Via: SIP/2.0/UDP {self.local_ip}:{self.local_port};branch={branch};rport",
            "Max-Forwards: 70",
            *[f"Route: {r}" for r in routes],
            f"From: <{aor}>;tag={from_tag}",
            f"To: {to}",
            f"Call-ID: {call_id}",
            f"CSeq: {cseq} {method}",
            f"Contact: <{self._reg_contact_uri if method == 'REGISTER' else self._contact_uri}>",
            f"Allow: {self._allow}",
            "User-Agent: voice-agent/0.2",
            *extra,
            f"Content-Length: {len(body.encode())}",
            "",
            body,
        ]
        return "\r\n".join(lines)

    def _transaction(self, method: str, uri: str, call_id: str, cseq: int, from_tag: str, to: str,
                     extra: list[str] = (), body: str = "", routes: list[str] = (), timeout: float = 8,
                     on_provisional=None) -> str:
        """Sendet eine Anfrage (mit Wiederholung und Anmeldung) und liefert die Endantwort."""
        auth = ""
        for _ in range(3):
            q: "queue.Queue[str]" = queue.Queue()
            key = (call_id, cseq, method)
            with self._lock:
                self._responses[key] = q
            branch = "z9hG4bK" + uuid.uuid4().hex[:16]
            msg = self._build(method, uri, call_id, cseq, from_tag, to,
                              [*extra, *([auth] if auth else [])], body, routes, branch)
            self._send(msg)
            start = time.monotonic()
            deadline = start + min(timeout, 8)  # bis zur ersten Antwort
            interval, provisional = 0.5, False
            resp = ""
            while time.monotonic() < deadline:
                try:
                    resp = q.get(timeout=interval if not provisional else 1.0)
                except queue.Empty:
                    if not provisional:
                        self._send(msg)  # UDP: Anfrage wiederholen
                        interval = min(interval * 2, 4)
                    continue
                code, _ = _status(resp)
                if code < 200:
                    if not provisional:
                        deadline = start + timeout  # jetzt darf es klingeln
                    provisional = True
                    if on_provisional:
                        on_provisional(code, resp)
                    continue
                break
            if method == "INVITE" and provisional and (not resp or _status(resp)[0] < 200):
                # Niemand nimmt ab: Anruf abbrechen (CANCEL), sonst klingelt es weiter
                self._send(self._build("CANCEL", uri, call_id, cseq, from_tag, to, routes=routes, branch=branch))
                end = time.monotonic() + 5
                while time.monotonic() < end:
                    try:
                        final = q.get(timeout=max(0.1, end - time.monotonic()))
                    except queue.Empty:
                        break
                    if _status(final)[0] >= 300:
                        self._ack_error(final, uri, routes, branch)
                        break
                with self._lock:
                    self._responses.pop(key, None)
                raise SipError("Niemand hat abgenommen")
            with self._lock:
                self._responses.pop(key, None)
            if not resp or _status(resp)[0] < 200:
                raise SipError(f"Keine Antwort auf {method}")
            code, _ = _status(resp)
            if method == "INVITE" and code >= 300:
                self._ack_error(resp, uri, routes, branch)
            if code in (401, 407) and not auth:
                auth = self._auth(resp, method, uri)
                cseq += 1
                continue
            return resp
        return resp

    def _ack_error(self, resp: str, uri: str, routes: list[str], branch: str) -> None:
        cseq = _header(resp, "CSeq").split()[0]
        lines = [f"ACK {uri} SIP/2.0", f"Via: {_headers(resp, 'Via')[0]}", "Max-Forwards: 70",
                 *[f"Route: {r}" for r in routes], f"From: {_header(resp, 'From')}", f"To: {_header(resp, 'To')}",
                 f"Call-ID: {_header(resp, 'Call-ID')}", f"CSeq: {cseq} ACK", "Content-Length: 0", "", ""]
        self._send("\r\n".join(lines))

    def register(self, expires: int = 600) -> None:
        for _ in range(3):
            self.reg_cseq += 1
            uri = f"sip:{self.domain}"
            resp = self._transaction(
                "REGISTER", uri, self.reg_call_id, self.reg_cseq, self.reg_tag,
                f"<sip:{self.user}@{self.domain}>", [f"Expires: {expires}"],
            )
            self.reg_cseq = int(_header(resp, "CSeq").split()[0])
            code, reason = _status(resp)
            if code == 423:
                expires = int(_header(resp, "Min-Expires") or 3600)
                continue
            if code != 200:
                raise SipError(f"Anmeldung fehlgeschlagen: {code} {reason}")
            via = _headers(resp, "Via")[0]
            if expires and (m := re.search(r"received=([\d.]+)", via)):
                rport = re.search(r"rport=(\d+)", via)
                self.public_ip = m.group(1)
                self.public_port = int(rport.group(1)) if rport else self.local_port
            return

    def unregister(self) -> None:
        try:
            self.register(expires=0)
        except SipError as e:
            log.warning("Abmelden fehlgeschlagen: %s", e)

    # -- Anrufen --
    def _sdp(self, call: Call) -> str:
        port = call.rtp.sock.getsockname()[1] if call.rtp else self._rtp_sock.getsockname()[1]
        sid = random.randint(1000, 9999)
        return "\r\n".join([
            "v=0", f"o=voiceagent {sid} {sid} IN IP4 {self.public_ip}", "s=voice-agent",
            f"c=IN IP4 {self.public_ip}", "t=0 0", f"m=audio {port} RTP/AVP 8 0 {PT_EVENT}",
            "a=rtpmap:8 PCMA/8000", "a=rtpmap:0 PCMU/8000", f"a=rtpmap:{PT_EVENT} telephone-event/8000",
            f"a=fmtp:{PT_EVENT} 0-15", "a=ptime:20", "a=sendrecv", "",
        ])

    def call(self, number: str, ring_timeout: float = 45) -> Call:
        number = normalize_number(number)
        self._rtp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._rtp_sock.bind(("0.0.0.0", 0))
        uri = f"sip:{number}@{self.domain}"
        call = Call(self, number, f"{uuid.uuid4().hex}@{self.local_ip}", uuid.uuid4().hex[:10], uri)
        self.calls[call.call_id] = call
        body = self._sdp(call)
        early: dict = {}

        def provisional(code: int, resp: str) -> None:
            if code == 183 and "m=audio" in _body(resp) and "rtp" not in early:
                early["rtp"] = self._start_rtp(call, _body(resp))  # Ansagen/Freizeichen mithören

        resp = self._transaction(
            "INVITE", uri, call.call_id, call.cseq, call.local_tag, f"<{uri}>",
            ["Content-Type: application/sdp"], body, timeout=ring_timeout, on_provisional=provisional,
        )
        code, reason = _status(resp)
        call.cseq = int(_header(resp, "CSeq").split()[0])
        if code != 200:
            if early.get("rtp"):
                early["rtp"].stop()
            call._finish(f"{code} {reason}")
            raise SipError(f"Anruf nicht zustande gekommen: {code} {reason}")
        call.remote_tag = _tag(_header(resp, "To"))
        call.remote_target = _uri(_header(resp, "Contact")) or uri
        call.route_set = list(reversed(_split_list(_headers(resp, "Record-Route"))))
        if early.get("rtp"):
            early["rtp"].stop()
        call.rtp = self._start_rtp(call, _body(resp))
        ack = self._build("ACK", call.remote_target, call.call_id, call.cseq, call.local_tag,
                          call.to_header, routes=call.route_set).replace("Allow: " + self._allow + "\r\n", "")
        self._send(ack)
        return call

    def _start_rtp(self, call: Call, sdp: str) -> RtpSession:
        ip = re.search(r"^c=IN IP4 ([\d.]+)", sdp, re.MULTILINE)
        media = re.search(r"^m=audio (\d+) RTP/\w+ ([\d ]+)", sdp, re.MULTILINE)
        if not (ip and media):
            raise SipError("Gegenseite hat keine Audio-Daten angeboten")
        offered = [int(p) for p in media.group(2).split()]
        pt = next((p for p in offered if p in CODECS), None)
        if pt is None:
            raise SipError(f"Kein passender Codec angeboten: {offered}")
        return RtpSession(self._rtp_sock, (ip.group(1), int(media.group(1))), pt)

    def close(self) -> None:
        self._running = False
        self.sock.close()
