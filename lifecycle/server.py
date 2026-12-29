"""Signed event webhook and one-click unsubscribe. python -m lifecycle.server"""
import hashlib
import hmac
import json
import os
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

from .db import connect
from .engine import Engine

MAX_AGE = 300
CONFIRM_PAGE = (b"<!doctype html><meta charset=utf-8><title>Unsubscribe</title>"
                b"<p>Stop these emails?</p><form method=post><button>Unsubscribe</button></form>")


def sign(secret: str, message: bytes) -> str:
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def unsubscribe_url(base: str, secret: str, email: str) -> str:
    return f"{base}/unsubscribe?" + urlencode({"email": email, "token": sign(secret, f"unsub:{email}".encode())})


def make_server(engine: Engine, secret: str, port: int = 8000, clock=time.time) -> HTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status: int, text: str):
            data = json.dumps({"status": text}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def unsubscriber(self, url):
            """The address the signed link belongs to, or None if the token is wrong."""
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            email, token = query.get("email", ""), query.get("token", "")
            good = hmac.compare_digest(token.encode(), sign(secret, f"unsub:{email}".encode()).encode())
            return email if good else None

        def do_GET(self):
            # Only shows the button. Mail scanners open links, so a GET must not unsubscribe.
            url = urlparse(self.path)
            if url.path != "/unsubscribe":
                return self.reply(404, "not found")
            if self.unsubscriber(url) is None:
                return self.reply(403, "bad token")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(CONFIRM_PAGE)))
            self.end_headers()
            self.wfile.write(CONFIRM_PAGE)

        def do_POST(self):
            url = urlparse(self.path)
            body = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 65_536))
            now = int(clock())
            if url.path == "/unsubscribe":
                email = self.unsubscriber(url)
                if email is None:
                    return self.reply(403, "bad token")
                engine.ingest({"id": f"unsub:{email}", "type": "unsubscribed", "email": email, "at": now})
                return self.reply(200, "unsubscribed")
            if url.path != "/events":
                return self.reply(404, "not found")
            stamp = self.headers.get("X-Timestamp", "")
            expected = sign(secret, stamp.encode("latin-1") + b"." + body)
            if not (stamp.isascii() and stamp.isdigit() and abs(now - int(stamp)) <= MAX_AGE
                    and hmac.compare_digest(self.headers.get("X-Signature", "").encode("latin-1"), expected.encode())):
                return self.reply(401, "bad signature")
            try:
                return self.reply(200, engine.ingest(json.loads(body)))
            except (ValueError, KeyError, TypeError, AttributeError, sqlite3.Error):
                return self.reply(400, "bad event")

    return HTTPServer(("127.0.0.1", port), Handler)  # one request at a time, so one database connection is safe


if __name__ == "__main__":
    make_server(Engine(connect("lifecycle.db")), os.environ["WEBHOOK_SECRET"]).serve_forever()
