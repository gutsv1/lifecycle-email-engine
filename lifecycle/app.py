"""python -m lifecycle.app          the web server and the sender together
python -m lifecycle.app --demo   the report page filled by the simulation"""
import argparse
import sys
import threading
import time
from dataclasses import replace

from . import config, flows
from .content import llm_writer
from .db import connect
from .deliver import deliver
from .engine import Engine
from .server import make_server


def make_engine(s: config.Settings, with_model: bool = True) -> Engine:
    writer = llm_writer(s.llm_base_url, s.llm_model, s.llm_api_key, s.company, s.about) if s.llm_base_url and with_model else None
    return Engine(connect(s.database), writer=writer, flows=flows.load(s.flows_file), company=s.company,
                  hours=s.hours, avoid=s.avoid)


def run_once(engine: Engine, s: config.Settings, now: int) -> dict:
    engine.tick(now)
    return deliver(engine, s, now)


def loop(s: config.Settings, stop: threading.Event) -> None:
    engine = make_engine(s)             # its own database connection
    while not stop.is_set():
        try:
            done = run_once(engine, s, int(time.time()))
            if done:
                print("emails: " + ", ".join(f"{n} {state}" for state, n in done.items()), flush=True)
        except Exception as err:        # mail server down, wrong password: say so and try again next time
            print(f"sending stopped, will try again: {type(err).__name__}: {err}", file=sys.stderr, flush=True)
        stop.wait(s.check_every)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true", help="show the report with simulated data, send nothing")
    demo = parser.parse_args().demo
    try:
        s = config.load()
        if demo:
            from .simulate import run
            engine = run()
            end = engine.db.execute("SELECT MAX(at) FROM sends").fetchone()[0]
            server = make_server(engine, replace(s, company="Bookwell", report_password=""), clock=lambda: end,
                                 banner="Simulated data. No email was sent and none of these people exist.")
        else:
            server = make_server(make_engine(s, with_model=False), s)
    except ValueError as err:
        sys.exit(f"Settings problem: {err}")
    stop = threading.Event()
    if not demo:
        threading.Thread(target=loop, args=(s, stop), daemon=True).start()
        where = f"{s.smtp_host}, at most {s.daily_limit} a day" if s.send_mode == "smtp" else f"files in {s.outbox}/"
        print(f"Emails go to {where}" + (f", all redirected to {s.test_to}" if s.test_to else ""))
    print(f"Report: http://localhost:{s.port}/report", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        stop.set()


if __name__ == "__main__":
    main()
