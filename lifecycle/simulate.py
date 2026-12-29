"""python -m lifecycle.simulate    Runs a month of made-up sign-ups through the engine and prints the reports.

The click and purchase behaviour is invented. The output shows the system working, not how real email performs.
"""
import json
import random
from pathlib import Path

from . import abtest
from .db import connect
from .engine import Engine
from .flows import DAY

ROOT = Path(__file__).resolve().parent.parent
START = 1_800_000_000 // DAY * DAY  # a midnight, UTC


def run(contacts: int = 3000, seed: int = 7) -> Engine:
    rng = random.Random(seed)
    engine = Engine(connect())
    n = 0

    def event(kind, email, at, **extra):
        nonlocal n
        n += 1
        engine.ingest({"id": f"sim-{n}", "type": kind, "email": email, "at": at, **extra})

    for i in range(contacts):
        email, at = f"user{i}@example.com", START + rng.randrange(14 * DAY)
        event("signed_up", email, at, first_name=f"User{i}", company=f"Studio {chr(65 + i % 26)}", utc_offset=0)
        if rng.random() < 0.6:
            event("trial_started", email, at + 3600)
    for hour in range(40 * 24):
        now = START + hour * 3600
        for send_id in engine.tick(now):
            s = engine.db.execute(
                "SELECT s.*, c.email FROM sends s JOIN contacts c ON c.id = s.contact_id WHERE s.id = ?",
                (send_id,)).fetchone()
            roll = rng.random()
            click_rate = 0.16 if s["variant"] == "B" else 0.11
            if roll < click_rate:
                event("clicked", s["email"], now + 600, send_id=send_id)
                if rng.random() < 0.4:
                    event("activated" if s["flow"] == "welcome" else "purchased", s["email"], now + 1200, send_id=send_id)
            elif roll > 0.995:
                event("unsubscribed", s["email"], now + 600, send_id=send_id)
    return engine


def report(db, name: str) -> None:
    rows = db.execute((ROOT / "sql" / f"{name}.sql").read_text()).fetchall()
    print(f"\n{name}\n" + " | ".join(rows[0].keys()))
    for row in rows:
        print(" | ".join("" if v is None else str(v) for v in row))


if __name__ == "__main__":
    engine = run()
    report(engine.db, "flow_funnel")
    report(engine.db, "flow_goals")
    print("\nA/B test on the first welcome email (decide on clicks, baseline 11%, smallest lift worth having 4 points)")
    print(json.dumps(abtest.read(engine.db, "welcome", 0, baseline=0.11, lift=0.04), indent=2))
