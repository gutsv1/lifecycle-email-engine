# Lifecycle email engine with A/B testing and SQL reports

Welcome and trial emails for a **made-up** booking software company: events come in by webhook, the
engine decides who gets which email now, and SQL reports show what happened.

This is a demo project in plain Python and SQLite, with no packages beyond pytest. **It sends no
real email**, has had no real users, and every number it prints comes from a simulation.

```
signed webhook -> events -> enrolments -> tick: due? allowed? -> sends -> .eml
                                                    |
                            suppression, daytime, one a day, flow health
```

## Rules that protect the sender

| Risk | What the engine does |
|---|---|
| Webhook delivered twice | The event id is a primary key, so the second copy does nothing |
| Job runs twice | One send per enrolment and step is enforced by the database |
| Someone unsubscribes, complains or hard bounces | Every flow stops and no new one can start |
| Person already did the thing | The flow ends, even if the events arrived out of order |
| Too much mail | One lifecycle email per contact per day, only 9 AM to 5 PM their time |
| A flow is hurting deliverability | It pauses above 2% bounces or 0.1% complaints over 7 days, once it has 200 sends |
| A model writes something made up | Its one line is dropped if it has numbers, links, offers or another company's name |
| Forged or replayed webhook | HMAC signature plus a 5 minute timestamp window |

Messages carry `List-Unsubscribe` and `List-Unsubscribe-Post` headers for one-click unsubscribe (RFC 8058).
Clicking the link in the email body opens a page with a confirm button. Opening it alone changes nothing,
because mail scanners open links.

## A/B testing

- The same contact always gets the same arm, from a hash of their address.
- The sample size is set **before** reading results, from the baseline and the smallest lift worth having. Until both arms reach it, the answer is "not enough data".
- It judges clicks, not opens, because mail privacy features open messages automatically.

## Run it

```bash
python -m lifecycle.simulate     # a month of made-up sign-ups, then the reports
python -m pytest -q
WEBHOOK_SECRET=change-me python -m lifecycle.server
```

The reports are plain SQL in [`sql/`](sql): a funnel per flow and step (window function), how each
enrolment ended, and the A/B counts.

In the simulation, version B was given a higher click rate on purpose. The test picking B shows that
the machinery works. It says nothing about which subject line is better with real people.

## Known limits

- One process and SQLite. More senders would need a queue and row locking.
- A send is recorded, not delivered. A real sender needs retry handling for the gap between the two.
- The unsubscribe link carries the email address. A random contact id would keep it out of server logs.
- The check on the model's line is a simple filter, not a fact checker. No model is wired in by default.
- Reading the A/B result again and again while it fills up still inflates false wins. Read it once, at the planned size.
