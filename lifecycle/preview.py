"""python -m lifecycle.preview    Writes every email in flows.toml to outbox/preview/index.html, to read before anything goes out."""
import html
import sys
from pathlib import Path

from . import config, flows
from .content import opening_line
from .mail import render


def write(s: config.Settings) -> Path:
    contact = {"first_name": "Sam", "company": "Northwind"}
    values = {**contact, "opening": opening_line(contact, sender=s.company)}
    parts = [f"<!doctype html><meta charset=utf-8><title>Email preview</title>"
             "<body style='font:16px/1.5 Arial,sans-serif;max-width:640px;margin:32px auto;padding:0 16px;color:#1f2937'>"]
    for name, flow in flows.load(s.flows_file).items():
        parts.append(f"<h1 style='font-size:20px'>{html.escape(name)}: from {html.escape(flow.starts_on)} until {html.escape(flow.goal)}</h1>")
        for number, step in enumerate(flow.steps, 1):
            for version, (subject, body) in step.variants.items():
                label = f"Step {number}, {step.wait_days:g} days later" + (f", version {version}" if len(step.variants) > 1 else "")
                parts.append(f"<section style='border:1px solid #e5e7eb;border-radius:8px;padding:16px 20px;margin:16px 0'>"
                             f"<small style='color:#6b7280'>{label}</small><h2 style='font-size:16px'>{html.escape(subject.format(**values))}</h2>"
                             f"{render(body.format(**values), lambda n, url: url)[1]}</section>")
    target = Path(s.outbox) / "preview" / "index.html"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("".join(parts), encoding="utf-8")
    return target


if __name__ == "__main__":
    try:
        print(f"Open {write(config.load())}")
    except ValueError as err:
        sys.exit(f"Settings problem: {err}")
