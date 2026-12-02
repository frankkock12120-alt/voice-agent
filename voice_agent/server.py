"""Die Handy-App: ein kleiner Webserver auf dem Mac, den du vom Handy aus bedienst.

    python -m voice_agent.server

Danach zeigt das Terminal eine Adresse an. Die öffnest du auf dem Handy (im selben WLAN)
und legst sie mit "Zum Home-Bildschirm" als App ab. Telefoniert wird weiterhin vom Mac aus.
"""

import json
import logging
import mimetypes
import re
import secrets
import socket
import sys
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import anthropic

from . import config
from .call import execute_call, save_result
from .contacts import delete_contact, import_vcards, load_contacts, upsert_contact
from .planner import plan_call

WEB_DIR = Path(__file__).parent / "web"
PORT = 8080
log = logging.getLogger("voice_agent.server")


# --- Zugangsschlüssel ---------------------------------------------------------

def app_token() -> str:
    """Geheimer Schlüssel, damit nicht jeder im WLAN Lena anrufen lassen kann."""
    env = config.PROJECT_DIR / ".env"
    text = env.read_text(encoding="utf-8") if env.exists() else ""
    m = re.search(r"(?m)^APP_TOKEN=(\S+)", text)
    if m:
        return m.group(1)
    token = secrets.token_urlsafe(16)
    env.write_text(text.rstrip("\n") + f"\nAPP_TOKEN={token}\n", encoding="utf-8")
    return token


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 80))  # es wird nichts gesendet, nur die eigene Adresse ermittelt
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


# --- Anrufe -------------------------------------------------------------------

class CallJob:
    def __init__(self, plan: dict):
        self.id = uuid.uuid4().hex[:8]
        self.plan = plan
        self.state = "läuft"
        self.events: list[dict] = []
        self.result: dict | None = None
        self.stop = threading.Event()
        self.lock = threading.Lock()

    def emit(self, kind: str, text: str = "") -> None:
        with self.lock:
            self.events.append({"kind": kind, "text": text})

    def snapshot(self, since: int) -> dict:
        with self.lock:
            return {"id": self.id, "state": self.state, "events": self.events[since:],
                    "next": len(self.events), "result": self.result,
                    "number": self.plan["number"], "contact": self.plan["brief"].get("contact_name")
                    or self.plan["brief"].get("person_name") or self.plan["number"]}


class App:
    def __init__(self):
        self.client = anthropic.Anthropic()
        self.plans: dict[str, dict] = {}
        self.job: CallJob | None = None
        self.lock = threading.Lock()

    def plan(self, instruction: str, number: str, contact_key: str = "") -> dict:
        contacts = load_contacts(config.CONTACTS_FILE)
        chosen = contacts.get(contact_key)
        if chosen:
            number = number or str(chosen.get("phone", ""))
            instruction = f"{instruction}\n(Anzurufen: {chosen.get('name')}, Telefonnummer: {number})"
        elif number:
            instruction = f"{instruction}\n(Telefonnummer: {number})"
        brief = plan_call(self.client, instruction, contacts)
        plan_id = uuid.uuid4().hex[:8]
        target = number or brief.phone or ""
        self.plans[plan_id] = {"instruction": instruction, "brief_obj": brief,
                               "brief": brief.model_dump(), "number": target}
        return {"plan_id": plan_id, "brief": brief.model_dump(), "number": target}

    def start_call(self, plan_id: str) -> CallJob:
        plan = self.plans.get(plan_id)
        if not plan:
            raise ValueError("Diesen Anrufplan gibt es nicht mehr. Bitte neu planen.")
        if not plan["number"]:
            raise ValueError("Keine Telefonnummer im Anrufplan.")
        with self.lock:
            if self.job and self.job.state == "läuft":
                raise ValueError("Lena telefoniert gerade schon.")
            job = self.job = CallJob(plan)
        threading.Thread(target=self._run, args=(job,), daemon=True).start()
        return job

    def _run(self, job: CallJob) -> None:
        plan = job.plan
        try:
            result = execute_call(self.client, plan["brief_obj"], plan["number"], job.emit, job.stop)
            record = save_result(plan["instruction"], plan["number"], plan["brief_obj"], result)
            job.result = record["result"]
        except Exception as e:  # noqa: BLE001 – Fehler sollen in der App sichtbar sein
            log.exception("Anruf fehlgeschlagen")
            job.result = {"outcome": "other", "appointment": "", "summary": f"Fehler: {e}"}
        job.state = "beendet"

    def history(self) -> list[dict]:
        items = []
        for f in sorted(config.CALLS_DIR.glob("*.json"), reverse=True)[:40]:
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            brief = data.get("brief", {})
            items.append({
                "time": data.get("time") or f.stem[:13],
                "contact": brief.get("person_name") or brief.get("contact_name") or data.get("number", ""),
                "purpose": brief.get("purpose", ""),
                "result": data.get("result", {}),
            })
        return items


# --- HTTP ---------------------------------------------------------------------

def make_handler(app: App, token: str):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Lena/1.0"

        def log_message(self, fmt, *args):  # ruhige Konsole
            log.debug(fmt, *args)

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, status: int = 200) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def _authorized(self) -> bool:
            return secrets.compare_digest(self.headers.get("X-Token", ""), token)

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if length > 5_000_000:  # vCard-Import mit vielen Kontakten
                return {}
            try:
                return json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                return {}

        def do_GET(self):  # noqa: N802
            url = urlparse(self.path)
            if not url.path.startswith("/api/"):
                name = "index.html" if url.path in ("/", "") else url.path.lstrip("/")
                path = (WEB_DIR / name).resolve()
                if WEB_DIR.resolve() not in path.parents or not path.is_file():
                    return self._send(404, b"Nicht gefunden", "text/plain")
                ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                if path.suffix == ".webmanifest":
                    ctype = "application/manifest+json"
                return self._send(200, path.read_bytes(), ctype)
            if not self._authorized():
                return self._json({"error": "Nicht angemeldet"}, HTTPStatus.UNAUTHORIZED)
            if url.path == "/api/info":
                return self._json({"owner": config.OWNER_NAME, "agent": config.AGENT_NAME,
                                   "anrede": config.DEFAULT_ADDRESS})
            if url.path == "/api/call":
                since = int(parse_qs(url.query).get("since", ["0"])[0] or 0)
                return self._json(app.job.snapshot(since) if app.job else None)
            if url.path == "/api/history":
                return self._json(app.history())
            if url.path == "/api/contacts":
                contacts = load_contacts(config.CONTACTS_FILE)
                return self._json([{"key": k, **{f: str(c.get(f, "") or "") for f in ("name", "phone", "notes", "anrede")}}
                                   for k, c in contacts.items()])
            return self._json({"error": "Unbekannt"}, 404)

        def do_POST(self):  # noqa: N802
            if not self._authorized():
                return self._json({"error": "Nicht angemeldet"}, HTTPStatus.UNAUTHORIZED)
            path = urlparse(self.path).path
            data = self._body()
            try:
                if path == "/api/plan":
                    instruction = str(data.get("auftrag", "")).strip()
                    if not instruction:
                        raise ValueError("Bitte sag Lena, was sie erledigen soll.")
                    return self._json(app.plan(instruction, str(data.get("nummer", "")).strip(),
                                               str(data.get("kontakt", ""))))
                if path == "/api/contacts":
                    anrede = data.get("anrede")
                    key = upsert_contact(config.CONTACTS_FILE, str(data.get("name", "")), str(data.get("phone", "")),
                                         str(data.get("notes", "")), str(data.get("key", "")),
                                         anrede if anrede in ("Du", "Sie", "") else None)
                    return self._json({"key": key})
                if path == "/api/contacts/delete":
                    delete_contact(config.CONTACTS_FILE, str(data.get("key", "")))
                    return self._json({"ok": True})
                if path == "/api/contacts/import":
                    count = import_vcards(config.CONTACTS_FILE, str(data.get("vcf", "")))
                    if not count:
                        raise ValueError("In der Datei wurden keine Kontakte mit Telefonnummer gefunden.")
                    return self._json({"imported": count})
                if path == "/api/call":
                    job = app.start_call(str(data.get("plan_id", "")))
                    return self._json({"id": job.id})
                if path == "/api/hangup":
                    if app.job:
                        app.job.stop.set()
                    return self._json({"ok": True})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except anthropic.APIError as e:
                return self._json({"error": f"Claude ist gerade nicht erreichbar: {e}"}, 502)
            return self._json({"error": "Unbekannt"}, 404)

    return Handler


def main() -> int:
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    token = app_token()
    app = App()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(app, token))
    ip = lan_ip()
    print(f"\n{config.AGENT_NAME} ist bereit.\n")
    print("Öffne auf deinem Handy (im selben WLAN) diese Adresse:\n")
    print(f"    http://{ip}:{PORT}/?t={token}\n")
    print("Danach im Browser 'Zum Home-Bildschirm' wählen. Der Mac muss an bleiben,")
    print("solange du die App benutzt. Beenden mit ctrl+C.\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBeendet.")
    finally:
        if app.job:
            app.job.stop.set()
            time.sleep(1)
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
