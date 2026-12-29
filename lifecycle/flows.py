"""The lifecycle flows. A step is (days after the previous step, {variant: (subject, body)})."""
from dataclasses import dataclass

DAY = 86_400


@dataclass(frozen=True)
class Flow:
    starts_on: str
    goal: str                     # this event ends the flow: no more emails once they have done it
    steps: tuple


WELCOME = Flow("signed_up", "activated", (
    (0, {"A": ("Welcome to Bookwell", "Hi {first_name},\n\n{opening}\n\nSet up your first service and your booking page is live."),
         "B": ("Your booking page is one step away", "Hi {first_name},\n\n{opening}\n\nAdd one service and you can share your page today.")}),
    (2, {"A": ("Add your first service", "Hi {first_name},\n\nIt takes about two minutes. Reply if you get stuck.")}),
    (4, {"A": ("Need a hand setting up?", "Hi {first_name},\n\nTell us what is in the way and we will help.")}),
))

TRIAL = Flow("trial_started", "purchased", (
    (7, {"A": ("Halfway through your trial", "Hi {first_name},\n\nHere is what paying teams switch on first: reminders and deposits.")}),
    (5, {"A": ("Your trial ends in two days", "Hi {first_name},\n\nPick a plan to keep your booking page open.")}),
))

FLOWS = {"welcome": WELCOME, "trial": TRIAL}
