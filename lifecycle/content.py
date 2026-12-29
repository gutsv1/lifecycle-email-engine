"""The one personalised line, and the check it has to pass before it can be sent.

A model may write the line. It is used only if it passes; otherwise the plain template is used.
"""
import re
from typing import Callable

FALLBACK = "Thanks for signing up."
BANNED = re.compile(r"https?://|www\.|\bfree\b|\bguarantee|\d|[!{}<>\[\]]", re.I)

Writer = Callable[[dict], str]


def check_line(line: str, contact: dict) -> bool:
    line = line.strip()
    if not 10 <= len(line) <= 140 or "\n" in line or BANNED.search(line):
        return False
    # A line that names a company must name this contact's company and no other made-up one.
    named = re.findall(r"\b(?:at|for|with) ([A-Z][\w&'-]+(?: [A-Z][\w&'-]+)*)", line)
    return all(n in contact.get("company", "") or n == "Bookwell" for n in named)


def opening_line(contact: dict, writer: Writer | None = None) -> str:
    if writer:
        try:
            line = writer({"first_name": contact["first_name"], "company": contact["company"]})
            if check_line(line, contact):
                return line.strip()
        except Exception:  # model down or slow: the email still goes, with the template line
            pass
    elif contact.get("company"):
        line = f"Good to have the team at {contact['company']} on board."
        if check_line(line, contact):
            return line
    return FALLBACK
