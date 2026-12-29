"""Takes events in, decides who gets which email now, and puts it in the queue for deliver.py."""
import hashlib
import re
import sqlite3
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import flows as flow_file
from .content import Writer, clean, opening_line
from .flows import DAY, STOP_EVENTS

SEND_HOURS = range(9, 17)                    # in the contact's own time
MIN_GAP = DAY                                # at most one lifecycle email per contact per day
ADDRESS = re.compile(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@(?:[a-z0-9-]{1,63}\.)+[a-z]{2,63}")
HEALTH = {"window": 7 * DAY, "min_sends": 200, "max_bounce": 0.02, "max_complaint": 0.001}


def variant_for(email: str, flow: str, step: int, variants) -> str:
    """Stable split: the same person always lands in the same arm of the same test."""
    digest = hashlib.sha256(f"{flow}:{step}:{email}".encode()).digest()
    return sorted(variants)[digest[0] % len(variants)]


def when(value) -> int:
    """A Unix time or an ISO date such as 2027-01-05T10:00:00Z."""
    if isinstance(value, str) and not value.strip().isdigit():
        moment = datetime.fromisoformat(value.strip())
        return int((moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).timestamp())
    return int(value)


def local_hour(contact, now: int) -> int:
    if contact["timezone"]:
        return datetime.fromtimestamp(now, ZoneInfo(contact["timezone"])).hour
    return (now // 3600 + contact["utc_offset"]) % 24


def profile(event: dict) -> dict:
    """The contact fields an event carries, checked before anything is stored."""
    fields = {k: str(event[k]).strip()[:200] for k in ("first_name", "company", "about") if event.get(k) is not None}
    if event.get("timezone"):
        try:
            ZoneInfo(event["timezone"])
        except Exception:
            raise ValueError("unknown timezone, use a name such as Europe/London") from None
        fields["timezone"] = event["timezone"]
    if event.get("utc_offset") is not None:
        fields["utc_offset"] = int(event["utc_offset"])
        if not -12 <= fields["utc_offset"] <= 14:
            raise ValueError("utc_offset must be from -12 to 14")
    return fields


class Engine:
    def __init__(self, db: sqlite3.Connection, writer: Writer | None = None, health: dict | None = None,
                 flows: dict | None = None, company: str = "Bookwell", hours: range = SEND_HOURS,
                 avoid: tuple = ()):
        self.db = db
        self.writer = writer
        self.health = {**HEALTH, **(health or {})}
        self.flows = flows or flow_file.load()
        self.company = company
        self.hours = hours
        self.avoid = avoid

    def ingest(self, event: dict) -> str:
        """event: {id, type, email, at, [first_name, company, about, timezone, utc_offset, send_id]}"""
        missing = [k for k in ("id", "type", "email", "at") if event.get(k) in (None, "")]
        if missing:
            raise ValueError("missing " + ", ".join(missing))
        email = str(event["email"]).strip().lower()
        kind, at, fields = str(event["type"]), when(event["at"]), profile(event)
        if not ADDRESS.fullmatch(email):
            raise ValueError("bad email")
        with self.db:  # one transaction: an event is either fully applied or not at all
            self.db.execute("INSERT INTO contacts (email) VALUES (?) ON CONFLICT DO NOTHING", (email,))
            for field, value in fields.items():
                self.db.execute(f"UPDATE contacts SET {field} = ? WHERE email = ?", (value, email))
            cid = self.db.execute("SELECT id FROM contacts WHERE email = ?", (email,)).fetchone()[0]
            send_id = event.get("send_id")
            if send_id is not None and not self.db.execute(
                    "SELECT 1 FROM sends WHERE id = ? AND contact_id = ?", (send_id, cid)).fetchone():
                send_id = None  # never credit one person's click to another person's email
            new = self.db.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?) ON CONFLICT (event_id) DO NOTHING",
                (str(event["id"]), cid, kind, send_id, at)).rowcount
            if not new:
                return "duplicate"
            if kind in STOP_EVENTS:
                self.db.execute("INSERT INTO suppressions VALUES (?, ?, ?) ON CONFLICT DO NOTHING", (cid, kind, at))
                self.db.execute("UPDATE enrollments SET status = 'suppressed' WHERE contact_id = ? AND status = 'active'", (cid,))
            for name, flow in self.flows.items():
                if kind == flow.goal:
                    self.db.execute("UPDATE enrollments SET status = 'goal' WHERE contact_id = ? AND flow = ? AND status = 'active'", (cid, name))
                # webhooks can arrive out of order: do not start a flow whose goal is already met
                if kind == flow.starts_on and not self.suppressed(cid) and not self.reached_goal(cid, name):
                    self.db.execute(
                        "INSERT INTO enrollments (contact_id, flow, due_at) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                        (cid, name, at + int(flow.steps[0].wait_days * DAY)))
        return "ok"

    def suppressed(self, contact_id: int) -> bool:
        return bool(self.db.execute("SELECT 1 FROM suppressions WHERE contact_id = ?", (contact_id,)).fetchone())

    def reached_goal(self, contact_id: int, flow: str) -> bool:
        return bool(self.db.execute("SELECT 1 FROM events WHERE contact_id = ? AND type = ?",
                                    (contact_id, self.flows[flow].goal)).fetchone())

    def flow_health(self, flow: str, now: int) -> dict:
        row = self.db.execute(
            """SELECT COUNT(DISTINCT s.id) AS sends,
                      COUNT(DISTINCT CASE WHEN e.type = 'hard_bounced' THEN s.id END) AS bounces,
                      COUNT(DISTINCT CASE WHEN e.type = 'complained' THEN s.id END) AS complaints
               FROM sends s LEFT JOIN events e ON e.send_id = s.id
               WHERE s.flow = ? AND s.at > ? AND s.status IN ('sent', 'bounced')""",
            (flow, now - self.health["window"])).fetchone()
        sends = row["sends"]
        paused = sends >= self.health["min_sends"] and (
            row["bounces"] / sends > self.health["max_bounce"]
            or row["complaints"] / sends > self.health["max_complaint"])
        return {"sends": sends, "bounces": row["bounces"], "complaints": row["complaints"], "paused": paused}

    def paused(self, now: int) -> set[str]:
        return {f for f in self.flows if self.flow_health(f, now)["paused"]}

    def tick(self, now: int) -> list[int]:
        """Queue everything that is due. Safe to run as often as you like."""
        paused = self.paused(now)
        due = self.db.execute(
            """SELECT en.id AS eid, en.flow, en.step, c.*
               FROM enrollments en JOIN contacts c ON c.id = en.contact_id
               WHERE en.status = 'active' AND en.due_at <= ?
               ORDER BY en.due_at, en.id""", (now,)).fetchall()
        queued = []
        for row in due:
            flow = self.flows.get(row["flow"])   # a flow taken out of flows.toml stops here
            if flow is None or row["flow"] in paused or local_hour(row, now) not in self.hours:
                continue
            if row["step"] >= len(flow.steps):   # the flow was shortened while they were in it
                with self.db:
                    self.db.execute("UPDATE enrollments SET status = 'finished' WHERE id = ?", (row["eid"],))
                continue
            if self.db.execute(
                    """SELECT 1 FROM sends WHERE contact_id = ? AND (status IN ('queued', 'sending')
                       OR (at > ? AND status NOT IN ('failed', 'cancelled')))""", (row["id"], now - MIN_GAP)).fetchone():
                continue
            variants = flow.steps[row["step"]].variants
            variant = variant_for(row["email"], row["flow"], row["step"], variants)
            subject, template = variants[variant]
            contact = dict(row)
            # The model can take seconds, so its line is written before the database is locked.
            values = {"first_name": clean(contact["first_name"]) or "there",
                      "company": clean(contact["company"]) or "your business",
                      "opening": opening_line(contact, self.writer, self.company, self.avoid) if "{opening}" in template else ""}
            with self.db:
                cursor = self.db.execute(
                    """INSERT INTO sends (enrollment_id, contact_id, flow, step, variant, subject, body, at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (enrollment_id, step) DO NOTHING""",
                    (row["eid"], row["id"], row["flow"], row["step"], variant,
                     subject.format(**values), template.format(**values), now))
                if not cursor.rowcount:
                    continue
                queued.append(cursor.lastrowid)
                following = row["step"] + 1
                if following >= len(flow.steps):
                    self.db.execute("UPDATE enrollments SET status = 'finished' WHERE id = ? AND status = 'active'", (row["eid"],))
                else:
                    self.db.execute("UPDATE enrollments SET step = ?, due_at = ? WHERE id = ?",
                                    (following, now + int(flow.steps[following].wait_days * DAY), row["eid"]))
        return queued

    def mark(self, send_id: int, status: str, now: int, error: str = "") -> None:
        with self.db:
            self.db.execute("UPDATE sends SET status = ?, at = ?, error = ? WHERE id = ?", (status, now, error[:300], send_id))
