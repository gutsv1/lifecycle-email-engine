# Lifecycle email engine with A/B testing and SQL reports

Welcome and trial emails driven by what people do. Events come in by webhook or CSV, the engine decides
who gets which email now, sends it by SMTP, and SQL reports show what happened.

This is a demo project set up for a **made-up** booking software company. It has had no real users. It was
tested by sending over SMTP into a local inbox, not through a live email provider, and the numbers on the
report below come from a simulation.

```
webhook or CSV -> events -> flows -> due? allowed? -> queue -> SMTP or .eml files
                                          |                       |
          suppression, daytime, one a day, flow health      clicks, unsubscribes, bounces -> report
```

## Try it

```bash
docker compose up --build
```

This runs the app with a local inbox, so nothing leaves your machine. Add someone:

```bash
curl -X POST http://localhost:8000/events -H "Authorization: Bearer local-demo-token" \
  -d '{"id":"1","type":"signed_up","email":"sam@example.com","first_name":"Sam","company":"Northwind"}'
```

A few seconds later the email is in the inbox at http://localhost:8025. Click its link, then open the report at
http://localhost:8000/report (password `demo`).

![Welcome emails in the local inbox](docs/inbox.png)

Without Docker, with Python 3.11 or newer and no packages to install:

```bash
python -m lifecycle.app --demo    # the report page, filled by a simulated month
python -m lifecycle.preview       # every email on one page, to read before anything goes out
python -m lifecycle.app           # the app itself, writing emails to outbox/
```

## Use your own flows, contacts and mail server

- **Flows** are in [`flows.toml`](flows.toml): what starts a flow, what ends it, the waits, the subjects and the text. A file with an unknown field, a broken link or a bad wait is refused when the app starts.
- **Contacts**: `python -m lifecycle.import_csv contacts.csv --event signed_up`. Importing twice adds nobody twice. Import your opt-outs first with `--event unsubscribed`.
- **Events** from HubSpot, Zapier, Make, n8n or your own code go to `POST /events` as JSON with `id`, `type` and `email`, plus `first_name`, `company`, `about`, `timezone` and `at` if you have them. Use an `Authorization: Bearer` token, or sign the body (`X-Timestamp`, and `X-Signature` = HMAC-SHA256 of `timestamp.body`).
- **Bounces and complaints** that your email provider reports later go to the same address, as `hard_bounced` and `complained`. Add `send_id` to have them count against the flow. It is the first part of the Message-ID.
- **Real sending** is off until you set `SEND_MODE=smtp`. The app then refuses to start without a sender, a postal address, a mail server and your own secret. Set `TEST_TO` to have every email go to you first.

All settings are in [`.env.example`](.env.example).

## Rules that protect the sender

| Risk | What the engine does |
|---|---|
| Webhook delivered twice | The event id is a primary key, so the second copy does nothing |
| Job runs twice | One send per person, flow and step is enforced by the database |
| The line drops while an email is going out | It is marked "unknown" for a person to check. It is never sent again on a guess |
| Mail server says "later" | Four retries, from 5 minutes to 6 hours apart |
| Mail server says "no such mailbox" | That contact is never emailed again. A block or spam refusal is kept apart, because it is not the contact's fault |
| Someone unsubscribes, complains or hard bounces | Every flow stops, no new one can start, and emails already in the queue are dropped |
| Person already did the thing | The flow ends, even if the events arrived out of order |
| Too much mail | One email per contact per day, only 9 AM to 5 PM their time, and a daily limit for the whole app |
| A flow is hurting deliverability | It pauses above 2% bounces or 0.1% complaints over 7 days, once it has 200 sends |
| A spammer types a link as their name | The name is left out of the email |
| Forged webhook, changed link | Signature with a 5 minute window. Tracked links are signed and only go where the email pointed |

Each email has a text and an HTML part, the postal address, and one-click unsubscribe headers (RFC 8058).
The unsubscribe link in the email opens a page with a button. Opening it alone changes nothing, because mail scanners open links.

## An AI-written opening line, if you want one

Point `LLM_BASE_URL` at any service with an OpenAI-style API, or at a model on your own machine. It writes one line
from what the contact does. The line is dropped, and the template used, if it has numbers, links, offers, big
promises, another company's name, or a word on your own list.

Tested with Qwen3 4B on 4 CPU cores, about 2 seconds a line. The prompt was settled on 27 made-up businesses. On 20 others, run once, 19 lines
passed the check. Read one by one, they fit the business, though a few add a small detail, such as
"lens fittings" for an optician. The one that was dropped came from a contact whose description tried to give the model
orders. All lines are in [`evals/`](evals).

## A/B testing

- The same contact always gets the same version, from a hash of their address.
- The sample size is fixed **before** reading results, from the click rate you expect and the smallest lift worth having. Both go in `flows.toml`. Until both versions reach it, the answer is "not enough data".
- It judges clicks, not opens, because mail privacy features open messages automatically.

![Report page with simulated data](docs/report.png)

The tables come from plain SQL in [`sql/`](sql). In the simulation, version B was given a higher click rate on purpose.
The test picking B shows that the machinery works. It says nothing about which subject line is better with real people.

## Tests

```bash
pip install pytest
python -m pytest -q
```

The delivery tests hold real SMTP conversations with a small server that refuses, stalls and hangs up on purpose.

## Known limits

- One process and SQLite. More senders would need a shared queue.
- Security scanners at some companies click every link, which counts as a click.
- Reading the A/B result again and again while it fills up still inflates false wins. Read it once, at the planned size.
- The check on the model's line is a filter, not a fact checker.
- The report does not cover domain setup. SPF, DKIM and DMARC have to be right before real sending.
