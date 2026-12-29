"""Turns a send into a real .eml message with one-click unsubscribe headers (RFC 8058). Nothing is sent."""
from email.message import EmailMessage

from .server import unsubscribe_url


def build(send, email: str, base_url: str, secret: str) -> EmailMessage:
    link = unsubscribe_url(base_url, secret, email)
    msg = EmailMessage()
    msg["From"] = "Bookwell <hello@bookwell.example>"
    msg["To"] = email
    msg["Subject"] = send["subject"]
    msg["List-Unsubscribe"] = f"<{link}>"
    msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg.set_content(f"{send['body']}\n\nUnsubscribe: {link}\n")
    return msg
