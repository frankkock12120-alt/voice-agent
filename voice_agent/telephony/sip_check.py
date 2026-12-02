"""Prüft, ob sich der Voice Agent mit deinen Telekom-SIP-Daten anmelden kann.

Auf einem Rechner in deinem Heimnetz ausführen (hinter dem Speedport):

    python -m voice_agent.telephony.sip_check

Ablauf: REGISTER an tel.t-online.de mit Digest-Anmeldung. Bei Erfolg meldet sich das
Skript sofort wieder ab (nur die eigene Kontaktadresse), damit dein Speedport und deine
Telefone ungestört bleiben. Es wird nicht telefoniert.
"""

import hashlib
import os
import random
import re
import socket
import sys
import uuid

import dns.resolver

from .. import config  # noqa: F401  (lädt die .env)

REGISTRAR = os.getenv("SIP_REGISTRAR", "tel.t-online.de")
PORT = int(os.getenv("SIP_PORT", "5060"))
USER = os.getenv("SIP_USER", "")
AUTH_USER = os.getenv("SIP_AUTH_USER", "") or USER
PASSWORD = os.getenv("SIP_PASSWORD", "")
TIMEOUT = 5


def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


def resolve_server(domain: str = "", port: int = 0) -> tuple[str, int]:
    """Findet den SIP-Server. Die Telekom veröffentlicht ihn nur als SRV-Eintrag."""
    domain, port = domain or REGISTRAR, port or PORT
    try:
        records = sorted(dns.resolver.resolve(f"_sip._udp.{domain}", "SRV"),
                         key=lambda r: (r.priority, -r.weight))
        if records:
            return str(records[0].target).rstrip("."), records[0].port
    except Exception:
        pass
    return domain, port


def _local_ip(host: str, port: int) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, port))
        return s.getsockname()[0]
    finally:
        s.close()


def _parse_challenge(header: str) -> dict[str, str]:
    return {k.lower(): v1 or v2 for k, v1, v2 in re.findall(r'(\w+)=(?:"([^"]*)"|([^,\s]+))', header)}


def _status(resp: str) -> tuple[int, str]:
    first = resp.split("\r\n", 1)[0]
    parts = first.split(" ", 2)
    return int(parts[1]), parts[2] if len(parts) > 2 else ""


def _header(resp: str, name: str) -> str:
    m = re.search(rf"^{name}\s*:\s*(.+)$", resp, re.IGNORECASE | re.MULTILINE)
    return m.group(1).strip() if m else ""


class Registrar:
    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(TIMEOUT)
        self.sock.bind(("0.0.0.0", 0))
        self.server = resolve_server()
        self.ip = _local_ip(*self.server)
        self.port = self.sock.getsockname()[1]
        self.call_id = f"{uuid.uuid4().hex}@{self.ip}"
        self.tag = uuid.uuid4().hex[:10]
        self.cseq = 0
        self.nc = 0

    def _request(self, expires: int, auth: str = "") -> str:
        self.cseq += 1
        branch = "z9hG4bK" + uuid.uuid4().hex[:16]
        aor = f"sip:{USER}@{REGISTRAR}"
        lines = [
            f"REGISTER sip:{REGISTRAR} SIP/2.0",
            f"Via: SIP/2.0/UDP {self.ip}:{self.port};branch={branch};rport",
            "Max-Forwards: 70",
            f"From: <{aor}>;tag={self.tag}",
            f"To: <{aor}>",
            f"Call-ID: {self.call_id}",
            f"CSeq: {self.cseq} REGISTER",
            f"Contact: <sip:{USER}@{self.ip}:{self.port};transport=udp>;expires={expires}",
            f"Expires: {expires}",
            "User-Agent: voice-agent-sipcheck/0.1",
        ]
        if auth:
            lines.append(auth)
        lines += ["Content-Length: 0", "", ""]
        self.sock.sendto("\r\n".join(lines).encode(), self.server)
        while True:
            data, _ = self.sock.recvfrom(65535)
            resp = data.decode(errors="replace")
            code, _ = _status(resp)
            if code >= 200:  # 100 Trying überspringen
                return resp

    def _auth_header(self, resp: str, code: int) -> str:
        challenge = _header(resp, "WWW-Authenticate" if code == 401 else "Proxy-Authenticate")
        c = _parse_challenge(challenge)
        if c.get("algorithm", "MD5").upper() != "MD5":
            raise RuntimeError(f"Nicht unterstützter Algorithmus: {c.get('algorithm')}")
        uri = f"sip:{REGISTRAR}"
        ha1 = _md5(f"{AUTH_USER}:{c['realm']}:{PASSWORD}")
        ha2 = _md5(f"REGISTER:{uri}")
        fields = [f'username="{AUTH_USER}"', f'realm="{c["realm"]}"', f'nonce="{c["nonce"]}"', f'uri="{uri}"']
        if "auth" in c.get("qop", "").split(","):
            self.nc += 1
            nc = f"{self.nc:08x}"
            cnonce = f"{random.getrandbits(64):016x}"
            response = _md5(f"{ha1}:{c['nonce']}:{nc}:{cnonce}:auth:{ha2}")
            fields += ["qop=auth", f"nc={nc}", f'cnonce="{cnonce}"']
        else:
            response = _md5(f"{ha1}:{c['nonce']}:{ha2}")
        fields += [f'response="{response}"', "algorithm=MD5"]
        if "opaque" in c:
            fields.append(f'opaque="{c["opaque"]}"')
        name = "Authorization" if code == 401 else "Proxy-Authorization"
        return f"{name}: Digest " + ", ".join(fields)

    def register(self, expires: int) -> tuple[int, str, str]:
        auth = ""
        for _ in range(4):
            resp = self._request(expires, auth)
            code, reason = _status(resp)
            if code in (401, 407) and not auth:
                auth = self._auth_header(resp, code)
            elif code == 423:  # Interval Too Brief: Server verlangt längere Anmeldedauer
                expires = int(_header(resp, "Min-Expires") or 3600)
                auth = ""  # neue Anfrage braucht eine frische Anmeldung
            else:
                break
        return code, reason, resp


HINTS = {
    401: "Anmeldung abgelehnt: SIP_AUTH_USER muss deine Telekom-E-Mail-Adresse sein, SIP_PASSWORD deren Passwort.",
    403: "Verboten: Daten falsch, oder die Anmeldung kommt nicht aus deinem eigenen Telekom-Anschluss.",
    404: "Nummer unbekannt: Schreibweise von SIP_USER prüfen (z. B. +4930123456 statt 030123456).",
}


def main() -> int:
    if not (USER and PASSWORD):
        print("Bitte SIP_USER und SIP_PASSWORD in der .env eintragen.")
        return 2
    try:
        reg = Registrar()
    except socket.gaierror:
        print(f"Der Server {REGISTRAR} wurde nicht gefunden. Läuft der Mac über deinen Telekom-Anschluss "
              "(WLAN/LAN am Speedport, kein VPN)?")
        return 1
    host, port = reg.server
    print(f"Melde {USER} bei {REGISTRAR} an (Server {host}:{port}, von {reg.ip}:{reg.port}) …")
    try:
        code, reason, resp = reg.register(expires=600)
    except socket.timeout:
        print("Keine Antwort. Läuft das Skript im Heimnetz? Blockiert eine Firewall UDP 5060?")
        return 1
    if code != 200:
        print(f"Fehlgeschlagen: {code} {reason}")
        print(HINTS.get(code, "Unerwartete Antwort, siehe Ausgabe oben."))
        return 1
    print("✅ Anmeldung erfolgreich. Die Telekom akzeptiert den Voice Agent als SIP-Client.")
    contacts = re.findall(r"^Contact\s*:\s*(.+)$", resp, re.IGNORECASE | re.MULTILINE)
    if len(contacts) > 1 or "," in "".join(contacts):
        print("Hinweis: Für diese Nummer sind noch weitere Geräte angemeldet (vermutlich dein Speedport).")
    reg.register(expires=0)  # nur die eigene Kontaktadresse wieder abmelden
    print("Wieder abgemeldet. Dein Speedport wurde nicht verändert.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
