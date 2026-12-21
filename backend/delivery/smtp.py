"""SMTP fallback for email delivery, sent from the platform's own mailbox."""
from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from .. import config
from . import DeliveryError

_TIMEOUT = 60


def send_mail(*, to: list[str], cc: list[str], subject: str, body: str, name: str, report: bytes) -> list[str]:
    """Send the report as an attachment; returns the recipients the server refused."""
    message = EmailMessage()
    message["From"] = config.SMTP_FROM
    message["To"] = ", ".join(to)
    if cc:
        message["Cc"] = ", ".join(cc)
    message["Subject"] = subject
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid()
    message.set_content(body)
    message.add_attachment(report, maintype="text", subtype="html", filename=name, params={"charset": "utf-8"})

    context = ssl.create_default_context()
    try:
        if config.SMTP_SECURITY == "ssl":
            server = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, timeout=_TIMEOUT, context=context)
        else:
            server = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=_TIMEOUT)
        with server:
            if config.SMTP_SECURITY == "starttls":
                server.starttls(context=context)
            if config.SMTP_USER:
                server.login(config.SMTP_USER, config.SMTP_PASSWORD)
            return list(server.send_message(message))
    except smtplib.SMTPRecipientsRefused as exc:
        raise DeliveryError("The mail server refused every recipient") from exc
    except OSError as exc:  # Includes SMTPException and TLS errors.
        raise DeliveryError(f"The mail server failed: {exc}") from exc
