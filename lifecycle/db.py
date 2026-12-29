"""SQLite schema. The constraints do real work: they make retries and repeated runs harmless."""
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
  id INTEGER PRIMARY KEY,
  email TEXT NOT NULL UNIQUE,
  first_name TEXT NOT NULL DEFAULT '',
  company TEXT NOT NULL DEFAULT '',
  utc_offset INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
  event_id TEXT PRIMARY KEY,              -- the sender's id, so a redelivered webhook is ignored
  contact_id INTEGER NOT NULL REFERENCES contacts(id),
  type TEXT NOT NULL,
  send_id INTEGER REFERENCES sends(id),
  at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS suppressions (
  contact_id INTEGER PRIMARY KEY REFERENCES contacts(id),
  reason TEXT NOT NULL,
  at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS enrollments (
  id INTEGER PRIMARY KEY,
  contact_id INTEGER NOT NULL REFERENCES contacts(id),
  flow TEXT NOT NULL,
  step INTEGER NOT NULL DEFAULT 0,
  due_at INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'active',  -- active, finished, goal, suppressed
  UNIQUE (contact_id, flow)
);
CREATE TABLE IF NOT EXISTS sends (
  id INTEGER PRIMARY KEY,
  enrollment_id INTEGER NOT NULL REFERENCES enrollments(id),
  contact_id INTEGER NOT NULL REFERENCES contacts(id),
  flow TEXT NOT NULL,
  step INTEGER NOT NULL,
  variant TEXT NOT NULL,
  subject TEXT NOT NULL,
  body TEXT NOT NULL,
  at INTEGER NOT NULL,
  UNIQUE (enrollment_id, step)            -- one contact can never get the same step twice
);
CREATE INDEX IF NOT EXISTS sends_by_contact ON sends (contact_id, at);
CREATE INDEX IF NOT EXISTS events_by_send ON events (send_id, type);
"""


def connect(path: str = ":memory:") -> sqlite3.Connection:
    db = sqlite3.connect(path, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript(SCHEMA)
    return db
