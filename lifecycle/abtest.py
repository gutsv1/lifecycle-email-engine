"""Reads an A/B test without fooling yourself: fix the sample size first, decide once."""
import math
import sqlite3
from pathlib import Path

SQL = (Path(__file__).resolve().parent.parent / "sql" / "ab_results.sql").read_text()


def sample_size(baseline: float, lift: float, z_alpha: float = 1.959964, z_power: float = 0.841621) -> int:
    """Contacts needed per arm to detect baseline -> baseline + lift (two-sided 5%, 80% power)."""
    p1, p2 = baseline, baseline + lift
    pooled = (p1 + p2) / 2
    top = z_alpha * math.sqrt(2 * pooled * (1 - pooled)) + z_power * math.sqrt(p1 * (1 - p1) + p2 * (1 - p2))
    return math.ceil((top / lift) ** 2)


def p_value(x1: int, n1: int, x2: int, n2: int) -> float:
    pooled = (x1 + x2) / (n1 + n2)
    se = math.sqrt(pooled * (1 - pooled) * (1 / n1 + 1 / n2))
    return 1.0 if se == 0 else math.erfc(abs(x1 / n1 - x2 / n2) / se / math.sqrt(2))


def plan(baseline: float, lift: float) -> str:
    return f"{sample_size(baseline, lift):,} per version to see {baseline:.0%} become {baseline + lift:.0%}"


def read(db: sqlite3.Connection, flow: str, step: int, baseline: float, lift: float) -> dict:
    arms = {r["variant"]: (r["clicked"], r["sent"]) for r in db.execute(SQL, {"flow": flow, "step": step})}
    needed = sample_size(baseline, lift)
    out = {"needed_per_arm": needed, "arms": arms}
    if set(arms) != {"A", "B"} or min(n for _, n in arms.values()) < needed:
        return {**out, "verdict": "not enough data"}
    (xa, na), (xb, nb) = arms["A"], arms["B"]
    out["p_value"] = round(p_value(xa, na, xb, nb), 4)
    if out["p_value"] >= 0.05:
        return {**out, "verdict": "no clear difference"}
    return {**out, "verdict": "B wins" if xb / nb > xa / na else "A wins"}
