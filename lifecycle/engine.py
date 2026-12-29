"""Takes events in, decides who gets which email now. Nothing here talks to a real mail server."""
import hashlib
import sqlite3

from .content import Writer, opening_line
from .flows import DAY, FLOWS

STOP_EVENTS = {"unsubscribed", "complained", "hard_bounced"}
TRACKED = {"delivered", "opened", "clicked", "converted"}
SEND_HOURS = range(9, 17)                    # in the contact's own time
MIN_GAP = DAY                                # at most one lifecycle email per contact per day
HEALTH = {"window": 7 * DAY, "min_sends": 200, "max_bounce": 0.02, "max_complaint": 0.001}


def variant_for(email: str, flow: str, step: int, variants) -> str:
    """Stable split: the same person always lands in the same arm of the same test."""
    digest = hashlib.sha256(f"{flow}:{step}:{email}".encode()).digest()
    return sorted(variants)[digest[0] % len(variants)]


class Engine:
    def __init__(self, db: sqlite3.Connection, writer: Writer | None = None, health: dict | None = None):
        self.db = db
        self.writer = writer
        self.health = {**HEALTH, **(health or {})}

    def ingest(self, event: dict) -> str:
        """event: {id, type, email, at, [first_name, company, utc_offset, send_id]}"""
        email = event["email"].strip().lower()
        kind, at = event["type"], int(event["at"])
        if "@" not in email or any(ch.isspace() for ch in email):
            raise ValueError("bad email")
        with self.db:  # one transaction: an event is either fully applied or not at all
            self.db.execute("INSERT INTO contacts (email) VALUES (?) ON CONFLICT DO NOTHING", (email,))
            for field in ("first_name", "company", "utc_offset"):
                if event.get(field) is not None:
                    self.db.execute(f"UPDATE contacts SET {field} = ? WHERE email = ?", (event[field], email))
            cid = self.db.execute("SELECT id FROM contacts WHERE email = ?", (email,)).fetchone()[0]
            send_id = event.get("send_id")
            if send_id is not None and not self.db.execute(
                    "SELECT 1 FROM sends WHERE id = ? AND contact_id = ?", (send_id, cid)).fetchone():
                send_id = None  # never credit one person's click to another person's email
            new = self.db.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?) ON CONFLICT (event_id) DO NOTHING",
                (event["id"], cid, kind, send_id, at)).rowcount
            if not new:
                return "duplicate"
            if kind in STOP_EVENTS:
                self.db.execute("INSERT INTO suppressions VALUES (?, ?, ?) ON CONFLICT DO NOTHING", (cid, kind, at))
                self.db.execute("UPDATE enrollments SET status = 'suppressed' WHERE contact_id = ? AND status = 'active'", (cid,))
            for name, flow in FLOWS.items():
                if kind == flow.goal:
                    self.db.execute("UPDATE enrollments SET status = 'goal' WHERE contact_id = ? AND flow = ? AND status = 'active'", (cid, name))
                # webhooks can arrive out of order: do not start a flow whose goal is already met
                if (kind == flow.starts_on and not self.suppressed(cid) and not self.db.execute(
                        "SELECT 1 FROM events WHERE contact_id = ? AND type = ?", (cid, flow.goal)).fetchone()):
                    self.db.execute(
                        "INSERT INTO enrollments (contact_id, flow, due_at) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                        (cid, name, at + flow.steps[0][0] * DAY))
        return "ok"

    def suppressed(self, contact_id: int) -> bool:
        return bool(self.db.execute("SELECT 1 FROM suppressions WHERE contact_id = ?", (contact_id,)).fetchone())

    def flow_health(self, flow: str, now: int) -> dict:
        row = self.db.execute(
            """SELECT COUNT(DISTINCT s.id) AS sends,
                      COUNT(DISTINCT CASE WHEN e.type = 'hard_bounced' THEN s.id END) AS bounces,
                      COUNT(DISTINCT CASE WHEN e.type = 'complained' THEN s.id END) AS complaints
               FROM sends s LEFT JOIN events e ON e.send_id = s.id
               WHERE s.flow = ? AND s.at > ?""", (flow, now - self.health["window"])).fetchone()
        sends = row["sends"]
        paused = sends >= self.health["min_sends"] and (
            row["bounces"] / sends > self.health["max_bounce"]
            or row["complaints"] / sends > self.health["max_complaint"])
        return {"sends": sends, "bounces": row["bounces"], "complaints": row["complaints"], "paused": paused}

    def tick(self, now: int) -> list[int]:
        """Send everything that is due. Safe to run as often as you like."""
        paused = {f for f in FLOWS if self.flow_health(f, now)["paused"]}
        due = self.db.execute(
            """SELECT en.id AS eid, en.flow, en.step, c.*
               FROM enrollments en JOIN contacts c ON c.id = en.contact_id
               WHERE en.status = 'active' AND en.due_at <= ?
               ORDER BY en.due_at, en.id""", (now,)).fetchall()
        sent = []
        for row in due:
            if row["flow"] in paused or (now // 3600 + row["utc_offset"]) % 24 not in SEND_HOURS:
                continue
            with self.db:
                if self.db.execute("SELECT 1 FROM sends WHERE contact_id = ? AND at > ?",
                                   (row["id"], now - MIN_GAP)).fetchone():
                    continue
                steps = FLOWS[row["flow"]].steps
                variants = steps[row["step"]][1]
                variant = variant_for(row["email"], row["flow"], row["step"], variants)
                subject, template = variants[variant]
                contact = dict(row)
                body = template.format(first_name=contact["first_name"] or "there",
                                       opening=opening_line(contact, self.writer) if "{opening}" in template else "")
                cursor = self.db.execute(
                    """INSERT INTO sends (enrollment_id, contact_id, flow, step, variant, subject, body, at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (enrollment_id, step) DO NOTHING""",
                    (row["eid"], row["id"], row["flow"], row["step"], variant, subject, body, now))
                if not cursor.rowcount:
                    continue
                sent.append(cursor.lastrowid)
                following = row["step"] + 1
                if following >= len(steps):
                    self.db.execute("UPDATE enrollments SET status = 'finished' WHERE id = ?", (row["eid"],))
                else:
                    self.db.execute("UPDATE enrollments SET step = ?, due_at = ? WHERE id = ?",
                                    (following, now + steps[following][0] * DAY, row["eid"]))
        return sent
