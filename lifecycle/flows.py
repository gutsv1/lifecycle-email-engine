"""Reads flows.toml and refuses a file that would send something broken."""
import re
import string
import tomllib
from dataclasses import dataclass
from pathlib import Path

DAY = 86_400
ROOT = Path(__file__).resolve().parent.parent
STOP_EVENTS = {"unsubscribed", "complained", "hard_bounced"}
RESERVED = STOP_EVENTS | {"clicked"}
FIELDS = {"first_name", "company", "opening"}
LINK = re.compile(r"\[([^\[\]\n]+)\]\((\S+?)\)")


@dataclass(frozen=True)
class Step:
    wait_days: float
    variants: dict                # {"A": (subject, body), "B": (subject, body)}
    test: dict | None = None      # {"baseline": 0.11, "lift": 0.04}


@dataclass(frozen=True)
class Flow:
    starts_on: str
    goal: str                     # this event ends the flow: no more emails once they have done it
    steps: tuple


def _version(where: str, raw) -> tuple[str, str]:
    if not isinstance(raw, dict) or not all(isinstance(raw.get(k), str) and raw[k].strip() for k in ("subject", "body")):
        raise ValueError(f"{where} needs a subject and a body")
    subject, body = raw["subject"].strip(), raw["body"].strip()
    if "\n" in subject:
        raise ValueError(f"{where}: the subject must be one line")
    for text in (subject, body):
        try:
            used = {name for _, name, _, _ in string.Formatter().parse(text) if name is not None}
        except ValueError as err:
            raise ValueError(f"{where}: {err}") from None
        if used - FIELDS:
            raise ValueError(f"{where}: unknown field {{{sorted(used - FIELDS)[0]}}}, use {', '.join(sorted(FIELDS))}")
    for _, url in LINK.findall(body):
        if not re.match(r"https?://[^\s{}]+$", url):
            raise ValueError(f"{where}: {url} is not a full link")
    return subject, body


def _step(where: str, raw: dict) -> Step:
    wait = raw.get("wait_days")
    if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not 0 <= wait <= 365:
        raise ValueError(f"{where}: wait_days must be a number from 0 to 365")
    extra = set(raw) - {"wait_days", "test", "A", "B"}
    if extra or "A" not in raw:
        raise ValueError(f"{where}: " + (f"unknown setting {sorted(extra)[0]}" if extra else "version A is missing"))
    test = raw.get("test")
    if test is not None and not (isinstance(test, dict) and set(test) == {"baseline", "lift"}
                                 and all(isinstance(v, float) and v > 0 for v in test.values())
                                 and sum(test.values()) < 1):
        raise ValueError(f"{where}: test needs a baseline and a lift, such as 0.11 and 0.04")
    return Step(wait, {v: _version(f"{where} version {v}", raw[v]) for v in ("A", "B") if v in raw}, test)


def load(path: Path | str = ROOT / "flows.toml") -> dict[str, Flow]:
    try:
        raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as err:
        raise ValueError(f"{path}: {err}") from None
    flows = {}
    for item in raw.get("flow", []):
        name = item.get("name")
        if not name or name in flows:
            raise ValueError(f"{path}: every flow needs its own name")
        for key in ("starts_on", "goal"):
            if not isinstance(item.get(key), str) or not item[key] or item[key] in RESERVED:
                raise ValueError(f"{path}: flow {name} needs a {key} event that is not {', '.join(sorted(RESERVED))}")
        if not item.get("step"):
            raise ValueError(f"{path}: flow {name} has no steps")
        flows[name] = Flow(item["starts_on"], item["goal"], tuple(
            _step(f"{path}: flow {name}, step {i}", s) for i, s in enumerate(item["step"], 1)))
    if not flows:
        raise ValueError(f"{path}: no flows found")
    return flows
