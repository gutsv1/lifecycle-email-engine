"""The web side: events in, one-click unsubscribe, tracked links and the report page."""
import base64
import hashlib
import hmac
import json
import sqlite3
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

from .config import Settings
from .engine import Engine
from .mail import link_target, sign
from .report import page

MAX_AGE = 300
CONFIRM_PAGE = ("<!doctype html><meta charset=utf-8><title>Unsubscribe</title>"
                "<p>Stop these emails?</p><form method=post><button>Unsubscribe</button></form>")


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8", "replace"), b.encode())


def make_server(engine: Engine, settings: Settings, clock=time.time, banner: str = "") -> HTTPServer:
    secret = settings.secret

    class Handler(BaseHTTPRequestHandler):
        timeout = 10          # a slow caller can't hold up the others for long

        def log_message(self, *args):
            pass              # addresses and tokens stay out of the log

        def send(self, status: int, data: bytes, kind: str, **headers):
            self.send_response(status)
            for name, value in {"Content-Type": kind, "Content-Length": str(len(data)),
                                "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
                                **{k.replace("_", "-"): v for k, v in headers.items()}}.items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def reply(self, status: int, text: str, **headers):
            self.send(status, json.dumps({"status": text}).encode(), "application/json", **headers)

        def html(self, text: str):
            self.send(200, text.encode(), "text/html; charset=utf-8")

        def signed(self, query: dict, kind: str, *keys) -> list[int] | None:
            """The numbers a signed link carries, or None if it was changed."""
            values = [query.get(k, "") for k in keys]
            if not all(v.isascii() and v.isdigit() and len(v) < 19 for v in values):
                return None
            good = same(query.get("token", ""), sign(secret, ":".join([kind, *values]).encode()))
            return [int(v) for v in values] if good else None

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            url = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            if url.path == "/health":
                return self.reply(200, "ok")
            if url.path in ("/", "/report"):
                return self.report()
            if url.path == "/click":
                return self.click(query)
            if url.path != "/unsubscribe":
                return self.reply(404, "not found")
            # Only shows the button. Mail scanners open links, so a GET must not unsubscribe.
            if self.signed(query, "unsub", "c") is None:
                return self.reply(403, "bad token")
            self.html(CONFIRM_PAGE)

        def report(self):
            if settings.report_password:
                kind, _, given = self.headers.get("Authorization", "").partition(" ")
                try:
                    password = base64.b64decode(given).decode().partition(":")[2] if kind.lower() == "basic" else ""
                except ValueError:
                    password = ""
                if not same(password, settings.report_password):
                    return self.reply(401, "password needed", WWW_Authenticate='Basic realm="report"')
            self.html(page(engine, settings.company, int(clock()), banner))

        def click(self, query: dict):
            found = self.signed(query, "click", "s", "n")
            send = found and engine.db.execute(
                "SELECT s.body, c.email FROM sends s JOIN contacts c ON c.id = s.contact_id WHERE s.id = ?",
                (found[0],)).fetchone()
            target = send and link_target(send["body"], found[1])
            if not target:
                return self.reply(403, "bad link")
            if self.command == "GET":
                engine.ingest({"id": f"click:{found[0]}:{found[1]}", "type": "clicked", "email": send["email"],
                               "at": int(clock()), "send_id": found[0]})
            self.reply(302, "found", Location=target)

        def allowed(self, body: bytes, now: int) -> bool:
            """Either our signature over the body, or the shared token for tools that can only set a header."""
            token = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
            if settings.event_token and token and same(token, settings.event_token):
                return True
            stamp = self.headers.get("X-Timestamp", "")
            return (stamp.isascii() and stamp.isdigit() and abs(now - int(stamp)) <= MAX_AGE
                    and same(self.headers.get("X-Signature", ""), sign(secret, stamp.encode() + b"." + body)))

        def do_POST(self):
            url = urlparse(self.path)
            try:
                size = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                size = -1
            if not 0 <= size <= 65_536:
                return self.reply(413, "too large")
            body = self.rfile.read(size)
            now = int(clock())
            if url.path == "/unsubscribe":
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                found = self.signed(query, "unsub", "c")
                contact = found and engine.db.execute("SELECT email FROM contacts WHERE id = ?", (found[0],)).fetchone()
                if not contact:
                    return self.reply(403, "bad token")
                engine.ingest({"id": f"unsub:{found[0]}:{now}", "type": "unsubscribed", "email": contact["email"],
                               "at": now, "send_id": self.last_send(found[0])})
                return self.html("<!doctype html><meta charset=utf-8><title>Unsubscribed</title>"
                                 "<p>Done. You will not get these emails again.</p>")
            if url.path != "/events":
                return self.reply(404, "not found")
            if not self.allowed(body, now):
                return self.reply(401, "bad signature or token")
            try:
                event = json.loads(body)
                if not isinstance(event, dict):
                    raise ValueError("send one JSON object")
                return self.reply(200, engine.ingest({"at": now, **event}))
            except json.JSONDecodeError:
                return self.reply(400, "not valid JSON")
            except ValueError as err:
                return self.reply(400, str(err))
            except (TypeError, AttributeError, OverflowError):
                return self.reply(400, "bad event")
            except sqlite3.Error as err:      # ours to fix, so ask the caller to try again
                print(f"event not saved: {err}", file=sys.stderr, flush=True)
                return self.reply(503, "try again")

        def last_send(self, contact_id: int):
            row = engine.db.execute("SELECT MAX(id) FROM sends WHERE contact_id = ? AND status = 'sent'", (contact_id,)).fetchone()
            return row[0]

    return HTTPServer((settings.host, settings.port), Handler)  # one request at a time, so one connection is safe
