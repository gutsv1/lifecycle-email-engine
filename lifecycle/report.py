"""The report page: the same SQL as in sql/, as plain tables. It shows totals only, never an address."""
import html
from pathlib import Path

from . import abtest

ROOT = Path(__file__).resolve().parent.parent
STYLE = """body{font:15px/1.5 system-ui,sans-serif;max-width:860px;margin:32px auto;padding:0 16px;color:#1f2937}
h1{font-size:22px}h2{font-size:16px;margin-top:32px}table{border-collapse:collapse;width:100%}
th,td{padding:7px 10px;border-bottom:1px solid #e5e7eb;text-align:right;font-variant-numeric:tabular-nums}
th:first-child,td:first-child,td.t,th.t{text-align:left}th{color:#6b7280;font-weight:600;font-size:13px}
.note{background:#fef3c7;padding:8px 12px;border-radius:6px}p.s{color:#6b7280;margin:4px 0}"""
REASONS = {"queued": "waiting", "sending": "going out now", "sent": "accepted by the mail server", "bounced": "address does not exist",
           "failed": "refused by the mail server", "cancelled": "no longer needed",
           "unknown": "handed over but not confirmed, please check"}


def sql(db, name: str, **values) -> list:
    return db.execute((ROOT / "sql" / f"{name}.sql").read_text(), values).fetchall()


def table(head: list[str], rows: list) -> str:
    if not rows:
        return '<p class="s">Nothing yet.</p>'

    def cell(value):
        shown = "" if value is None else f"{value:,}" if isinstance(value, int) else str(value)
        return f'<td{" class=t" if isinstance(value, str) else ""}>{html.escape(shown)}</td>'

    text = [isinstance(v, str) for v in rows[0]]      # words to the left, numbers to the right
    titles = "".join(f'<th{" class=t" if t else ""}>{html.escape(h)}</th>' for h, t in zip(head, text))
    return ("<table><tr>" + titles + "</tr>"
            + "".join("<tr>" + "".join(cell(v) for v in row) + "</tr>" for row in rows) + "</table>")


def tests(engine) -> list:
    rows = []
    for name, flow in engine.flows.items():
        for number, step in enumerate(flow.steps):
            if len(step.variants) < 2:
                continue
            if not step.test:
                rows.append((f"{name}, step {number + 1}", "", "", "no test planned", "add test = {...} in flows.toml"))
                continue
            result = abtest.read(engine.db, name, number, **step.test)
            arms = [(f"{result['arms'][v][0]:,} of {result['arms'][v][1]:,}" if v in result["arms"] else "0 of 0") for v in "AB"]
            rows.append((f"{name}, step {number + 1}", *arms, abtest.plan(**step.test), result["verdict"]))
    return rows


def page(engine, company: str, now: int, banner: str = "") -> str:
    db = engine.db
    health = [(f, h["sends"], h["bounces"], h["complaints"], "PAUSED" if h["paused"] else "running")
              for f in engine.flows for h in [engine.flow_health(f, now)]]
    states = [(status, n, REASONS[status]) for status, n in
              db.execute("SELECT status, COUNT(*) FROM sends GROUP BY status ORDER BY status")]
    parts = [
        ("Emails", "", table(["State", "Emails", "Meaning"], states)),
        ("Flow health, last 7 days", "A flow pauses above 2% bounces or 0.1% complaints, once it has 200 sends.",
         table(["Flow", "Sent", "Bounced", "Complained", "State"], health)),
        ("Steps", "", table(["Flow", "Step", "Sent", "Clicked", "Unsubscribed", "Click %", "% of previous step"],
                            [tuple(r) for r in sql(db, "flow_funnel")])),
        ("Where people are in each flow", "", table(["Flow", "State", "People", "%"], [tuple(r) for r in sql(db, "flow_goals")])),
        ("A/B tests", "Clicks per version. No verdict is given before the planned size is reached.",
         table(["Test", "A", "B", "Planned size", "Verdict"], tests(engine))),
    ]
    note = f'<p class="note">{html.escape(banner)}</p>' if banner else ""
    return (f"<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            f"<title>Lifecycle email report</title><style>{STYLE}</style><h1>{html.escape(company)} lifecycle email</h1>{note}"
            + "".join(f"<h2>{t}</h2>" + (f'<p class="s">{n}</p>' if n else "") + body for t, n, body in parts))
