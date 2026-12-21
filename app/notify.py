"""Outgoing email over your own SMTP account."""
import smtplib
import ssl
from email.message import EmailMessage

from . import config

DOCX = ("application", "vnd.openxmlformats-officedocument.wordprocessingml.document")


def enabled():
    return bool(config.text("SMTP_HOST") and config.text("MAIL_FROM"))


def send(subject, body, to=None, attachments=(), reply_to=None):
    """Send one message. Raises smtplib.SMTPException or OSError if it fails."""
    message = EmailMessage()
    message["Subject"] = " ".join(subject.split())
    message["From"] = config.text("MAIL_FROM")
    message["To"] = to or config.text("NOTIFY_EMAIL") or config.text("MAIL_FROM")
    if reply_to:
        message["Reply-To"] = reply_to
    message.set_content(body)
    for name, data in attachments:
        message.add_attachment(data, maintype=DOCX[0], subtype=DOCX[1], filename=name)
    host, port, mode = config.text("SMTP_HOST"), config.integer("SMTP_PORT", 587), config.text("SMTP_SECURITY", "starttls")
    context = ssl.create_default_context()
    with (smtplib.SMTP_SSL(host, port, timeout=30, context=context) if mode == "ssl" else smtplib.SMTP(host, port, timeout=30)) as smtp:
        if mode == "starttls":
            smtp.starttls(context=context)
        if config.text("SMTP_USER"):
            smtp.login(config.text("SMTP_USER"), config.text("SMTP_PASSWORD"))
        smtp.send_message(message)
