"""The one personalised line, and the check it has to pass before it can be sent.

A model may write the line. It is used only if it passes; otherwise the plain template is used.
"""
import json
import re
import urllib.request
from typing import Callable

FALLBACK = "Thanks for signing up."
BANNED = re.compile(r"https?://|www\.|\bfree\b|\bguarantee|\bdiscount|\bwelcome to\b|\bnever\b|\balways\b|\binstant|\d|[!{}<>\[\]]|\u2014|\u2013", re.I)
UNSAFE = re.compile(r"[\[\]<>{}\r\n]|://|www\.|\.[a-z]{2,}/", re.I)

Writer = Callable[[dict], str]


def clean(value: str, longest: int = 60) -> str:
    """Names come from sign-up forms, where spammers type links. Such a value is left out."""
    value = str(value or "").strip()
    return "" if len(value) > longest or UNSAFE.search(value) else value


def check_line(line: str, contact: dict, sender: str = "Bookwell", avoid: tuple = ()) -> bool:
    line = line.strip()
    if not 10 <= len(line) <= 140 or "\n" in line or BANNED.search(line):
        return False
    # Features the product does not have, or claims you never make: LLM_AVOID in the settings.
    if any(re.search(rf"\b{re.escape(word)}", line, re.I) for word in avoid):
        return False
    # A line that names a company must name this contact's company and no other made-up one.
    named = re.findall(r"\b(?:at|for|with) ([A-Z][\w&'-]+(?: [A-Z][\w&'-]+)*)", line)
    return all(n in contact.get("company", "") or n == sender for n in named)


def opening_line(contact: dict, writer: Writer | None = None, sender: str = "Bookwell",
                 avoid: tuple = ()) -> str:
    about = clean(contact.get("about", ""), 200)
    if writer and about:   # with nothing known about them, a model can only make something up
        try:
            line = writer({"company": clean(contact.get("company", "")), "about": about})
            if check_line(line, contact, sender, avoid):
                return line.strip()
        except Exception:  # model down or slow: the email still goes, with the template line
            pass
        return FALLBACK
    if clean(contact.get("company", "")):
        line = f"Good to have the team at {clean(contact['company'])} on board."
        if check_line(line, contact, sender):
            return line
    return FALLBACK


def llm_writer(base_url: str, model: str, api_key: str, sender: str, about: str, timeout: int = 60) -> Writer:
    """Any service with an OpenAI-style chat endpoint, including a model on your own machine."""
    rules = (f"You write one sentence that opens a welcome email from {sender}, {about}. "
             "You get what the new customer does. Say in plain words what that kind of business can now do with "
             "the product. Mention only what the product is described as doing, no other feature. 8 to 18 words. Do not name the customer or their company, do not write 'welcome to', "
             "and do not add facts, praise, promises, numbers, links, dashes or exclamation marks. "
             "Reply with the sentence only.")
    examples = [("nail studio run by one person", "Your nail clients can now pick a time themselves, even while you are busy with someone."),
                ("driving school", "Learners can now book their next driving lesson without calling you first.")]
    shots = [m for does, line in examples for m in ({"role": "user", "content": does}, {"role": "assistant", "content": line})]

    def write(contact: dict) -> str:
        body = {"model": model, "temperature": 0.3, "max_tokens": 60, "messages": [
            {"role": "system", "content": rules}, *shots, {"role": "user", "content": contact["about"]}]}
        request = urllib.request.Request(base_url.rstrip("/") + "/chat/completions", json.dumps(body).encode(), {
            "Content-Type": "application/json", **({"Authorization": f"Bearer {api_key}"} if api_key else {})})
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            return json.load(reply)["choices"][0]["message"]["content"].strip().strip('"')

    return write
