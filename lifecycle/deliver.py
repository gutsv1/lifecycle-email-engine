"""Hands queued emails to a mail server, or writes them to files.

The one thing a sender must never do is send twice. An email is marked "sending" before it goes out. If the
line drops after the message was handed over, nobody can know if it arrived, so it is marked "unknown" and
left for a person instead of being sent again.
"""
import re
import smtplib
import ssl
from pathlib import Path

from .config import Settings
from .engine import Engine, local_hour
from .flows import DAY
from .mail import build

RETRY = (300, 1800, 7200, 6 * 3600)      # after a temporary refusal
STALE = 900                              # a "sending" older than this was interrupted


class Temporary(Exception):
    """Refused for now, try again later."""


class LineDropped(Temporary):
    """The connection went away before this message was sent. No point trying the rest now."""


class Rejected(Exception):
    """Refused for good, for a reason that is not the address."""


class NoSuchAddress(Exception):
    """The address does not exist."""


class Unknown(Exception):
    """The message was handed over but never confirmed."""


def refusal(code: int, text: bytes | str) -> Exception:
    text = text.decode("utf-8", "replace") if isinstance(text, bytes) else str(text)
    message = f"{code} {text}"
    if 400 <= code < 500:
        return Temporary(message)
    detail = re.match(r"(5\.\d+\.\d+)", text)
    policy = re.search(r"relay|spam|policy|blocked|denied|authenticat|blacklist", text, re.I)
    # "550" is used for missing mailboxes and for blocks. Only the first kind says anything about the contact.
    if detail[1].startswith("5.1.") if detail else code in (550, 551, 553) and not policy:
        return NoSuchAddress(message)
    return Rejected(message)


class Smtp:
    def __init__(self, s: Settings):
        self.s, self.client = s, None

    def __enter__(self):
        s, tls = self.s, ssl.create_default_context()
        if s.smtp_security == "ssl":
            self.client = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=30, context=tls)
        else:
            self.client = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=30)
            if s.smtp_security == "starttls":
                self.client.starttls(context=tls)
        if s.smtp_user:
            self.client.login(s.smtp_user, s.smtp_password)
        self.client.ehlo_or_helo_if_needed()
        return self

    def __exit__(self, *exc):
        try:
            self.client.quit()
        except (OSError, smtplib.SMTPException):
            pass

    def send(self, msg, send_id: int) -> None:
        client = self.client
        try:
            for code, text in (client.mail(self.s.from_email), client.rcpt(msg["To"])):
                if code >= 400:
                    client.rset()
                    raise refusal(code, text)
        except (OSError, smtplib.SMTPException) as err:   # the message itself was never sent
            raise LineDropped(str(err)) from None
        try:
            code, text = client.data(msg.as_bytes())
        except smtplib.SMTPDataError as err:              # refused before the message was sent
            raise refusal(err.smtp_code, err.smtp_error) from None
        except (OSError, smtplib.SMTPException) as err:
            raise Unknown(str(err)) from None
        if code >= 400:
            raise refusal(code, text)


class Files:
    """The default: each email becomes an .eml file that any mail app can open."""

    def __init__(self, s: Settings):
        self.folder = Path(s.outbox)

    def __enter__(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        return self

    def __exit__(self, *exc):
        pass

    def send(self, msg, send_id: int) -> None:
        (self.folder / f"{send_id:05d}.eml").write_bytes(msg.as_bytes())


def deliver(engine: Engine, settings: Settings, now: int, transport=None) -> dict:
    """Send what is queued and allowed right now. Returns how many ended in each state."""
    db, done = engine.db, {}

    def finish(send_id, status, error=""):
        engine.mark(send_id, status, now, error)
        done[status] = done.get(status, 0) + 1

    for row in db.execute("SELECT id FROM sends WHERE status = 'sending' AND next_try <= ?", (now,)).fetchall():
        finish(row["id"], "unknown", "interrupted while sending")
    room = settings.daily_limit - db.execute(
        "SELECT COUNT(*) FROM sends WHERE at > ? AND status IN ('sent', 'bounced', 'unknown')", (now - DAY,)).fetchone()[0]
    queue = db.execute(
        """SELECT s.*, c.timezone, c.utc_offset FROM sends s JOIN contacts c ON c.id = s.contact_id
           WHERE s.status = 'queued' AND s.next_try <= ? ORDER BY s.id""", (now,)).fetchall()
    paused, ready = engine.paused(now), []
    for send in queue:
        # Things may have changed since it was queued.
        if (send["flow"] not in engine.flows or engine.suppressed(send["contact_id"])
                or engine.reached_goal(send["contact_id"], send["flow"])):
            finish(send["id"], "cancelled")
        elif send["flow"] not in paused and local_hour(send, now) in engine.hours:
            ready.append(send)
    if room <= 0 or not ready:
        return done

    with transport or (Smtp if settings.send_mode == "smtp" else Files)(settings) as line:
        for send in ready[:room]:
            contact = db.execute("SELECT * FROM contacts WHERE id = ?", (send["contact_id"],)).fetchone()
            message = build(send, contact, settings, now)
            with db:  # claim it, unless someone unsubscribed while the ones before it were going out
                claimed = db.execute(
                    """UPDATE sends SET status = 'sending', attempts = attempts + 1, next_try = ? WHERE id = ?
                       AND status = 'queued' AND contact_id NOT IN (SELECT contact_id FROM suppressions)""",
                    (now + STALE, send["id"])).rowcount
            if not claimed:
                continue
            try:
                line.send(message, send["id"])
            except Temporary as err:
                if send["attempts"] >= len(RETRY):
                    finish(send["id"], "failed", str(err))
                else:
                    with db:
                        db.execute("UPDATE sends SET status = 'queued', next_try = ?, error = ? WHERE id = ?",
                                   (now + RETRY[send["attempts"]], str(err)[:300], send["id"]))
                    done["retry"] = done.get("retry", 0) + 1
                if isinstance(err, LineDropped):
                    break
            except NoSuchAddress as err:
                finish(send["id"], "failed" if settings.test_to else "bounced", str(err))
                if not settings.test_to:  # with TEST_TO the refused address is yours, not the contact's
                    engine.ingest({"id": f"bounce:{send['id']}", "type": "hard_bounced", "email": contact["email"],
                                   "at": now, "send_id": send["id"]})
            except Rejected as err:
                finish(send["id"], "failed", str(err))
            except Unknown as err:
                finish(send["id"], "unknown", str(err))
                break
            else:
                finish(send["id"], "sent")
    return done
