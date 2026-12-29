"""Real SMTP conversations with a small server that can refuse, stall or hang up on purpose."""
import base64
import re
import socketserver
import threading
import urllib.error
import urllib.request
from dataclasses import replace
from email import message_from_bytes, policy

import pytest

from lifecycle import config, flows, import_csv
from lifecycle.db import connect
from lifecycle.deliver import STALE, deliver
from lifecycle.engine import Engine
from lifecycle.flows import DAY
from lifecycle.mail import click_url
from lifecycle.server import make_server

NOON = 1_800_000_000 // DAY * DAY + 12 * 3600


class MailServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Conversation)
        self.inbox, self.rcpt_reply, self.end = [], "250 ok", "250 ok"


class Conversation(socketserver.StreamRequestHandler):
    def say(self, line):
        self.wfile.write(line.encode() + b"\r\n")

    def handle(self):
        self.say("220 hi")
        while line := self.rfile.readline():
            verb = line[:4].upper()
            if verb == b"RCPT":
                self.say(self.server.rcpt_reply)
            elif verb == b"DATA":
                self.say("354 go")
                data = b""
                while not data.endswith(b"\r\n.\r\n"):
                    data += self.rfile.readline()
                self.server.inbox.append(message_from_bytes(data[:-5], policy=policy.default))
                if self.server.end == "hang up":
                    return
                self.say(self.server.end)
            elif verb == b"QUIT":
                return self.say("221 bye")
            else:
                self.say("250 ok")


@pytest.fixture
def smtp():
    server = MailServer()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def s(smtp):
    return config.Settings(send_mode="smtp", smtp_host="127.0.0.1", smtp_port=smtp.server_address[1], smtp_security="none",
                           secret="a-long-enough-secret", base_url="https://mail.example", port=0)


@pytest.fixture
def engine():
    return Engine(connect())


def sign_up(engine, n=1, **extra):
    for i in range(n):
        engine.ingest({"id": f"s{i}", "type": "signed_up", "email": f"u{i}@example.com", "at": NOON, "first_name": "Zoë", **extra})
    engine.tick(NOON)


def states(engine):
    return [r[0] for r in engine.db.execute("SELECT status FROM sends ORDER BY id")]


def test_email_arrives_once_with_text_html_links_and_address(engine, s, smtp):
    sign_up(engine)
    assert deliver(engine, s, NOON) == {"sent": 1}
    assert deliver(engine, s, NOON + 60) == {} and len(smtp.inbox) == 1
    msg = smtp.inbox[0]
    text, page = msg.get_body(("plain",)).get_content(), msg.get_body(("html",)).get_content()
    for part in (text, page):
        assert "Hi Zoë," in part and "1 Example Street" in part and "/click?s=1&" in part.replace("&amp;", "&")
        assert "app.bookwell.example" not in part and "](" not in part
    assert msg["To"] == "u0@example.com" and msg["Message-ID"] and msg["List-Unsubscribe-Post"]


def test_missing_mailbox_stops_that_contact_for_good(engine, s, smtp):
    smtp.rcpt_reply = "550 5.1.1 no such user"
    sign_up(engine)
    assert deliver(engine, s, NOON) == {"bounced": 1}
    assert engine.suppressed(1) and engine.flow_health("welcome", NOON + 1)["bounces"] == 1


@pytest.mark.parametrize("reply", ["550 5.7.1 blocked by policy", "550 relay denied"])
def test_being_blocked_is_not_held_against_the_contact(engine, s, smtp, reply):
    smtp.rcpt_reply = reply
    sign_up(engine)
    assert deliver(engine, s, NOON) == {"failed": 1}
    assert not engine.suppressed(1)


def test_temporary_refusal_is_retried_later_then_given_up(engine, s, smtp):
    smtp.rcpt_reply = "451 try later"
    sign_up(engine)
    assert deliver(engine, s, NOON) == {"retry": 1}
    assert deliver(engine, s, NOON + 60) == {}          # not yet
    smtp.rcpt_reply = "250 ok"
    assert deliver(engine, s, NOON + 301) == {"sent": 1}


def test_a_dropped_line_after_handover_is_never_sent_again(engine, s, smtp):
    smtp.end = "hang up"
    sign_up(engine, 3)
    assert deliver(engine, s, NOON) == {"unknown": 1}   # and it stops there
    smtp.end = "250 ok"
    assert deliver(engine, s, NOON + 60) == {"sent": 2}
    assert sorted(m["To"] for m in smtp.inbox) == ["u0@example.com", "u1@example.com", "u2@example.com"]


def test_a_crash_while_sending_is_flagged_not_repeated(engine, s, smtp):
    sign_up(engine)
    engine.db.execute("UPDATE sends SET status = 'sending', next_try = ?", (NOON + STALE,))
    assert deliver(engine, s, NOON + 60) == {}
    assert deliver(engine, s, NOON + STALE) == {"unknown": 1} and smtp.inbox == []


def test_mail_server_down_keeps_the_queue(engine, s, smtp):
    sign_up(engine)
    with pytest.raises(OSError):
        deliver(engine, replace(s, smtp_port=1), NOON)
    assert states(engine) == ["queued"]


@pytest.mark.parametrize("event", ["unsubscribed", "activated"])
def test_a_queued_email_is_dropped_if_it_is_no_longer_wanted(engine, s, smtp, event):
    sign_up(engine)
    engine.ingest({"id": "x", "type": event, "email": "u0@example.com", "at": NOON})
    assert deliver(engine, s, NOON) == {"cancelled": 1} and smtp.inbox == []


def test_unsubscribing_while_the_batch_is_going_out(engine, s):
    sign_up(engine, 2)
    sent = []

    class Line:
        def __enter__(self): return self
        def __exit__(self, *exc): pass

        def send(self, msg, send_id):
            sent.append(send_id)
            engine.ingest({"id": "x", "type": "unsubscribed", "email": "u1@example.com", "at": NOON})

    deliver(engine, s, NOON, Line())
    assert sent == [1]


def test_daily_limit(engine, s, smtp):
    s = replace(s, daily_limit=2)
    sign_up(engine, 5)
    assert deliver(engine, s, NOON) == {"sent": 2} and deliver(engine, s, NOON + 60) == {}
    assert deliver(engine, s, NOON + DAY) == {"sent": 2}


def test_night_time_holds_the_queue(engine, s, smtp):
    sign_up(engine)
    assert deliver(engine, s, NOON + 8 * 3600) == {} and states(engine) == ["queued"]


def test_test_address_gets_everything_and_protects_the_contact(engine, s, smtp):
    s = replace(s, test_to="me@example.com")
    sign_up(engine)
    deliver(engine, s, NOON)
    assert smtp.inbox[0]["To"] == "me@example.com" and "u0@example.com" in smtp.inbox[0]["Subject"]


def test_links_in_a_name_never_reach_an_email(engine, s, smtp):
    sign_up(engine, first_name="[Win now](https://bad.example)", company="see bad.example/win")
    deliver(engine, s, NOON)
    assert "Hi there," in smtp.inbox[0].as_string() and "bad.example" not in smtp.inbox[0].as_string()


def test_timezone_names(engine):
    sign_up(engine, timezone="America/Los_Angeles")     # 4 AM there
    assert states(engine) == []
    with pytest.raises(ValueError, match="timezone"):
        engine.ingest({"id": "t", "type": "signed_up", "email": "t@example.com", "at": NOON, "timezone": "Mars/Base"})


# --- the web side ---

@pytest.fixture
def web(engine, s):
    running = []

    def start(settings=s):
        httpd = make_server(engine, settings, clock=lambda: NOON)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        running.append(httpd)
        return f"http://127.0.0.1:{httpd.server_port}"

    yield start
    for httpd in running:
        httpd.shutdown()
        httpd.server_close()


class Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def call(url, body=None, method=None, **headers):
    request = urllib.request.Request(url, body, {k.replace("_", "-"): v for k, v in headers.items()}, method=method)
    try:
        with urllib.request.build_opener(Stay).open(request, timeout=10) as reply:
            return reply.status, reply.read().decode(), reply.headers
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode(), err.headers


def test_click_is_counted_once_and_goes_only_where_the_email_pointed(engine, s, web):
    sign_up(engine)
    link = click_url(web(), s.secret, 1, 0)
    assert call(link, method="HEAD")[0] == 302          # a preview, not a person
    assert engine.db.execute("SELECT COUNT(*) FROM events WHERE type = 'clicked'").fetchone()[0] == 0
    for _ in range(2):
        status, _, headers = call(link)
        assert status == 302 and headers["Location"] == "https://app.bookwell.example/services/new"
    assert engine.db.execute("SELECT COUNT(*) FROM events WHERE type = 'clicked' AND send_id = 1").fetchone()[0] == 1
    assert call(link.replace("n=0", "n=1"))[0] == 403


def test_token_for_tools_that_cannot_sign(engine, s, web):
    base, body = web(replace(s, event_token="t0ken")), b'{"id":"1","type":"signed_up","email":"a@example.com"}'
    assert call(f"{base}/events", body, Authorization="Bearer t0ken")[0] == 200
    assert call(f"{base}/events", body, Authorization="Bearer wrong")[0] == 401
    assert call(f"{web()}/events", body, Authorization="Bearer ")[0] == 401     # no token set, no way in
    status, text, _ = call(f"{base}/events", b'{"type":"signed_up"}', Authorization="Bearer t0ken")
    assert status == 400 and "missing id, email" in text


def test_report_needs_the_password_and_shows_no_addresses(engine, s, web):
    sign_up(engine)
    base = web(replace(s, report_password="pässword"))
    assert call(f"{base}/report")[0] == 401
    status, page, _ = call(f"{base}/report", Authorization="Basic " + base64.b64encode("me:pässword".encode()).decode())
    assert status == 200 and "welcome, step 1" in page and "@example.com" not in page


# --- settings, flows and import ---

LIVE = {"SEND_MODE": "smtp", "SMTP_HOST": "m", "COMPANY": "C", "FROM_EMAIL": "a@b.co", "POSTAL_ADDRESS": "x", "BASE_URL": "https://b.co/",
        "SECRET": "sixteen-characters", "REPORT_PASSWORD": "p"}


def test_real_sending_has_to_be_set_up_on_purpose():
    assert config.load({}).send_mode == "files"
    live = config.load(LIVE)
    assert live.base_url == "https://b.co" and live.database != config.load({}).database
    for key in LIVE.keys() - {"SEND_MODE"}:
        with pytest.raises(ValueError, match=key):
            config.load({**LIVE, key: ""})
    assert "sixteen" not in repr(live)


@pytest.mark.parametrize("change, problem", [
    (("{first_name}", "{surname}"), "surname"), (("wait_days = 2", "wait_days = -2"), "wait_days"),
    (('goal = "purchased"', 'goal = "unsubscribed"'), "goal"), (("(https://app.bookwell.example/plans)", "(/plans)"), "full link"),
    (("[flow.step.B]", "[flow.step.C]"), "unknown setting C"), (("lift = 0.04", "lift = 4"), "baseline and a lift"),
])
def test_a_broken_flows_file_is_refused(tmp_path, change, problem):
    text = (flows.ROOT / "flows.toml").read_text()
    assert change[0] in text
    (tmp_path / "f.toml").write_text(text.replace(*change))
    with pytest.raises(ValueError, match=re.escape(problem)):
        flows.load(tmp_path / "f.toml")


def test_import_twice_adds_nobody_twice(engine, tmp_path):
    file = tmp_path / "c.csv"
    file.write_text("Email Address,First Name\nA@example.com,Ana\nnot-an-email,Bo\nb@example.com,\n")
    counts, problems = import_csv.load(engine, file, "signed_up", NOON)
    assert counts == {"ok": 2} and problems == ["line 3: bad email"]
    assert import_csv.load(engine, file, "signed_up", NOON + 5)[0] == {"duplicate": 2}
    assert len(engine.tick(NOON)) == 2
