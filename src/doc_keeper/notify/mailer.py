"""Send email through Gmail SMTP (app password). The only code in Keeper that sends mail."""

from __future__ import annotations

import smtplib
from collections.abc import Callable
from dataclasses import dataclass
from email.message import EmailMessage

from doc_keeper.config import Settings


@dataclass(frozen=True)
class Mail:
    subject: str
    text: str
    html: str


class MailNotConfigured(Exception):
    pass


SmtpFactory = Callable[[str, int], smtplib.SMTP]


def configured(settings: Settings) -> bool:
    return bool(
        settings.smtp_user and settings.smtp_password.get_secret_value() and settings.mail_to
    )


def send(settings: Settings, mail: Mail, smtp: SmtpFactory = smtplib.SMTP) -> None:
    if not configured(settings):
        raise MailNotConfigured("set DK_SMTP_USER, DK_SMTP_PASSWORD and DK_MAIL_TO")
    message = EmailMessage()
    message["Subject"] = mail.subject
    message["From"] = f"Doc Keeper <{settings.smtp_user}>"
    message["To"] = settings.mail_to
    message.set_content(mail.text)
    message.add_alternative(mail.html, subtype="html")
    with smtp(settings.smtp_host, settings.smtp_port) as server:
        server.starttls()
        server.login(settings.smtp_user, settings.smtp_password.get_secret_value())
        server.send_message(message)
