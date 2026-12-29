"""python -m lifecycle.import_csv contacts.csv --event signed_up

Only for people who asked for these emails. Importing the same file twice changes nothing.
Use --event unsubscribed to bring over the people who opted out somewhere else. Do that first.
"""
import argparse
import csv
import sys
import time

from . import config
from .app import make_engine

NAMES = {"email": "email", "email_address": "email", "e_mail": "email", "first_name": "first_name", "firstname": "first_name",
         "company": "company", "company_name": "company", "about": "about", "timezone": "timezone", "time_zone": "timezone",
         "utc_offset": "utc_offset"}


def load(engine, path: str, event: str, now: int) -> tuple[dict, list[str]]:
    counts, problems = {}, []
    with open(path, newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        columns = {c: NAMES.get(c.strip().lower().replace(" ", "_").replace("-", "_")) for c in reader.fieldnames or []}
        if "email" not in columns.values():
            raise ValueError("the file needs an email column")
        for row in reader:
            fields = {field: row[c].strip() for c, field in columns.items() if field and (row.get(c) or "").strip()}
            email = fields.get("email", "").lower()
            try:
                result = engine.ingest({**fields, "id": f"import:{event}:{email}", "type": event, "at": now})
                counts[result] = counts.get(result, 0) + 1
            except ValueError as err:
                problems.append(f"line {reader.line_num}: {err}")
    return counts, problems


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file")
    parser.add_argument("--event", required=True)
    args = parser.parse_args()
    try:
        engine = make_engine(config.load(), with_model=False)
        known = {e for f in engine.flows.values() for e in (f.starts_on, f.goal)} | {"unsubscribed", "complained", "hard_bounced"}
        if args.event not in known:
            raise ValueError(f"--event must be one of {', '.join(sorted(known))}")
        counts, problems = load(engine, args.file, args.event, int(time.time()))
    except (ValueError, OSError) as err:
        sys.exit(str(err))
    print(f"{counts.get('ok', 0)} added, {counts.get('duplicate', 0)} already there, {len(problems)} skipped")
    print("\n".join(problems))
