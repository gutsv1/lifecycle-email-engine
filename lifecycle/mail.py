"""Turns a queued send into a real message: text and HTML, tracked links, one-click unsubscribe (RFC 8058)."""
import hashlib
import hmac
import html
from datetime import datetime, timezone
from email import policy
from email.message import EmailMessage
from email.utils import format_datetime, formataddr
from urllib.parse import urlencode

from .config import Settings
from .flows import LINK


def sign(secret: str, message: bytes) -> str:
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def unsubscribe_url(base: str, secret: str, contact_id: int) -> str:
    return f"{base}/unsubscribe?" + urlencode({"c": contact_id, "token": sign(secret, f"unsub:{contact_id}".encode())})


def click_url(base: str, secret: str, send_id: int, n: int) -> str:
    """Points at link number n of this email. The address itself is looked up, so the link can't be bent elsewhere."""
    return f"{base}/click?" + urlencode({"s": send_id, "n": n, "token": sign(secret, f"click:{send_id}:{n}".encode())})


def link_target(body: str, n: int) -> str | None:
    links = LINK.findall(body)
    return links[n][1] if 0 <= n < len(links) else None


def render(body: str, link_for) -> tuple[str, str]:
    """(plain text, HTML). link_for(n, url) gives the address to put in the email."""
    text, page, last = [], [], 0
    for n, match in enumerate(LINK.finditer(body)):
        before, url = body[last:match.start()], link_for(n, match[2])
        text += [before, f"{match[1]}: {url}"]
        page += [html.escape(before), f'<a href="{html.escape(url)}" style="color:#1a56db">{html.escape(match[1])}</a>']
        last = match.end()
    text.append(body[last:])
    page.append(html.escape(body[last:]))
    paragraphs = "".join(f'<p style="margin:0 0 16px">{p.replace(chr(10), "<br>")}</p>' for p in "".join(page).split("\n\n"))
    return "".join(text), paragraphs


def build(send, contact, settings: Settings, now: int) -> EmailMessage:
    base, secret = settings.base_url, settings.secret
    leave = unsubscribe_url(base, secret, contact["id"])
    text, page = render(send["body"], lambda n, url: click_url(base, secret, send["id"], n))
    msg = EmailMessage(policy=policy.SMTP.clone(cte_type="7bit"))
    msg["From"] = formataddr((settings.company, settings.from_email))
    msg["To"] = settings.test_to or contact["email"]
    msg["Subject"] = f"[test for {contact['email']}] {send['subject']}" if settings.test_to else send["subject"]
    msg["Date"] = format_datetime(datetime.fromtimestamp(now, timezone.utc))
    msg["Message-ID"] = f"<{send['id']}.{sign(secret, str(send['id']).encode())[:16]}@{settings.from_email.split('@')[-1]}>"
    msg["List-Unsubscribe"] = f"<{leave}>"
    msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    footer = f"{settings.company}, {settings.postal_address}"
    msg.set_content(f"{text}\n\n{footer}\nUnsubscribe: {leave}\n")
    msg.add_alternative(
        '<!doctype html><html><body style="margin:0;padding:24px;background:#fff">'
        '<div style="max-width:560px;margin:0 auto;font:16px/1.5 Arial,sans-serif;color:#1f2937">'
        f'{page}<p style="margin:32px 0 0;font-size:13px;color:#6b7280">{html.escape(footer)}<br>'
        f'<a href="{html.escape(leave)}" style="color:#6b7280">Unsubscribe</a></p></div></body></html>', subtype="html")
    return msg
