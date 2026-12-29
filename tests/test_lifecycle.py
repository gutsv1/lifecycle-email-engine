import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from lifecycle import abtest, mail
from lifecycle.content import FALLBACK, opening_line
from lifecycle.db import connect
from lifecycle.engine import Engine
from lifecycle.flows import DAY
from lifecycle.config import Settings
from lifecycle.mail import sign, unsubscribe_url
from lifecycle.server import make_server
from lifecycle.simulate import run

NOON = 1_800_000_000 // DAY * DAY + 12 * 3600
EMAIL = "sam@example.com"
SETTINGS = Settings(secret="s3cret", port=0, base_url="https://mail.example")
CONTACT = {"first_name": "Sam", "company": "Northwind", "about": "a dance school"}


def ev(engine, kind, at=NOON, email=EMAIL, key=None, **extra):
    return engine.ingest({"id": key or f"{kind}-{email}-{at}", "type": kind, "email": email, "at": at, **extra})


def send_due(engine, now=NOON):
    """Queue what is due and count it as sent."""
    sent = engine.tick(now)
    for send_id in sent:
        engine.mark(send_id, "sent", now)
    return sent


@pytest.fixture
def engine():
    return Engine(connect())


def test_welcome_goes_out_once_however_often_the_job_runs(engine):
    ev(engine, "signed_up", **CONTACT)
    assert len(send_due(engine, NOON)) == 1
    assert send_due(engine, NOON) == [] and send_due(engine, NOON + 3600) == []


def test_redelivered_webhook_is_ignored(engine):
    assert ev(engine, "signed_up", key="abc") == "ok"
    assert ev(engine, "signed_up", key="abc") == "duplicate"
    assert len(send_due(engine, NOON)) == 1


def test_no_email_outside_the_contacts_daytime(engine):
    ev(engine, "signed_up", utc_offset=-8)          # noon UTC is 4 AM for them
    assert send_due(engine, NOON) == []
    assert len(send_due(engine, NOON + 6 * 3600)) == 1


def test_at_most_one_email_a_day_across_flows(engine):
    ev(engine, "signed_up")
    send_due(engine, NOON)
    ev(engine, "trial_started", at=NOON - 7 * DAY)  # already due
    assert send_due(engine, NOON + 3600) == []
    assert len(send_due(engine, NOON + DAY)) == 1


@pytest.mark.parametrize("stop", ["unsubscribed", "complained", "hard_bounced"])
def test_stop_events_end_every_flow_and_block_new_ones(engine, stop):
    ev(engine, "signed_up")
    ev(engine, stop, at=NOON + 1)
    ev(engine, "trial_started", at=NOON + 2)
    assert send_due(engine, NOON + 30 * DAY) == []


def test_reaching_the_goal_ends_the_flow(engine):
    ev(engine, "signed_up")
    send_due(engine, NOON)
    ev(engine, "activated", at=NOON + 60)
    assert send_due(engine, NOON + 3 * DAY) == []


def test_goal_arriving_before_the_signup_still_counts(engine):
    ev(engine, "activated", at=NOON)
    ev(engine, "signed_up", at=NOON - 60)
    assert send_due(engine, NOON) == []


def test_high_complaint_rate_pauses_the_flow():
    engine = Engine(connect(), health={"min_sends": 4, "max_complaint": 0.2})
    for i in range(4):
        ev(engine, "signed_up", email=f"u{i}@example.com")
    sent = send_due(engine, NOON)
    for send_id, i in zip(sent[:2], range(2)):
        ev(engine, "complained", at=NOON + 1, email=f"u{i}@example.com", send_id=send_id)
    ev(engine, "signed_up", at=NOON + 2, email="new@example.com")
    assert engine.flow_health("welcome", NOON + 3600)["paused"]
    assert send_due(engine, NOON + 3600) == []


def test_one_persons_click_cannot_be_credited_to_anothers_email(engine):
    ev(engine, "signed_up")
    send_id = send_due(engine, NOON)[0]
    ev(engine, "clicked", email="other@example.com", send_id=send_id)
    assert engine.db.execute("SELECT COUNT(*) FROM events WHERE send_id IS NOT NULL").fetchone()[0] == 0


@pytest.mark.parametrize("line", [
    "Loved your 40% growth last year.", "Get a free month at https://x.example",
    "Great work you do at Globex Holdings.", "Hi", "Nice to meet you {first_name}",
])
def test_bad_model_lines_fall_back_to_the_template(line):
    assert opening_line(CONTACT, lambda c: line) == FALLBACK


def test_model_failure_does_not_stop_the_email():
    def broken(contact):
        raise TimeoutError

    assert opening_line(CONTACT, broken) == FALLBACK
    assert "Northwind" in opening_line({**CONTACT, "about": ""}, broken)  # nothing to go on, so the model is not asked
    assert opening_line(CONTACT, lambda c: "Glad the Northwind team is here.") == "Glad the Northwind team is here."


def test_ab_test_waits_for_the_planned_sample():
    small = run(contacts=300)
    assert abtest.read(small.db, "welcome", 0, 0.11, 0.04)["verdict"] == "not enough data"


def test_ab_maths():
    assert abtest.sample_size(0.10, 0.05) == 686
    assert abtest.p_value(100, 1000, 100, 1000) == 1.0
    assert abtest.p_value(100, 1000, 150, 1000) == pytest.approx(0.000726, abs=1e-5)


def test_message_has_one_click_unsubscribe_headers(engine):
    ev(engine, "signed_up", **CONTACT)
    send_due(engine, NOON)
    send = engine.db.execute("SELECT * FROM sends").fetchone()
    contact = engine.db.execute("SELECT * FROM contacts").fetchone()
    msg = mail.build(send, contact, SETTINGS, NOON)
    assert msg["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click" and "token=" in msg["List-Unsubscribe"]


@pytest.fixture
def server(engine):
    httpd = make_server(engine, SETTINGS)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield engine, f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


def post(url, body=b"", headers=None):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=body, headers=headers or {}), timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as err:
        return err.code


def signed(body, stamp, secret="s3cret"):
    return {"X-Timestamp": stamp, "X-Signature": sign(secret, f"{stamp}.".encode() + body)}


def test_webhook_accepts_only_fresh_signed_events(server):
    _, base = server
    body = json.dumps({"id": "1", "type": "signed_up", "email": EMAIL, "at": NOON}).encode()
    now = str(int(time.time()))
    old = str(int(time.time()) - 3600)
    assert post(f"{base}/events", body, signed(body, now, "wrong")) == 401
    assert post(f"{base}/events", body, signed(body, old)) == 401
    assert post(f"{base}/events", body, signed(body, now)) == 200
    assert post(f"{base}/events", b"not json", signed(b"not json", now)) == 400


def test_one_click_unsubscribe(server):
    engine, base = server
    ev(engine, "signed_up")
    good = unsubscribe_url(base, "s3cret", 1)
    assert "example.com" not in good  # no address in the link, so none in anyone's logs
    assert post(good.replace("c=1", "c=2"), b"x") == 403
    assert post(good, b"List-Unsubscribe=One-Click") == 200
    assert send_due(engine, NOON) == []


def test_opening_the_unsubscribe_link_shows_a_button_and_changes_nothing(server):
    engine, base = server
    ev(engine, "signed_up")
    with urllib.request.urlopen(unsubscribe_url(base, "s3cret", 1)) as page:
        assert page.status == 200 and b"<form method=post>" in page.read()
    with pytest.raises(urllib.error.HTTPError) as bad:
        urllib.request.urlopen(f"{base}/unsubscribe?c=1&token=nope")
    assert bad.value.code == 403
    assert send_due(engine, NOON)  # still subscribed
