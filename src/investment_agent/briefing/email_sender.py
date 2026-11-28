"""Email / Gmail SMTP delivery helper with dry-run support."""

from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage

from pydantic import BaseModel

from investment_agent.briefing.generator import BriefingDocument


class EmailConfig(BaseModel):
    """SMTP configuration loaded from environment variables."""

    to_address: str | None = None
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    username: str | None = None
    password: str | None = None

    @classmethod
    def from_env(cls) -> EmailConfig:
        return cls(
            to_address=os.environ.get("BRIEFING_EMAIL_TO"),
            smtp_host=os.environ.get("SMTP_HOST", "smtp.gmail.com"),
            smtp_port=int(os.environ.get("SMTP_PORT", "587")),
            username=os.environ.get("SMTP_USERNAME"),
            password=os.environ.get("SMTP_PASSWORD"),
        )

    @property
    def is_configured(self) -> bool:
        return bool(self.to_address and self.username and self.password)


def send_briefing_email(
    briefing: BriefingDocument,
    config: EmailConfig,
    *,
    dry_run: bool = False,
) -> bool:
    """Send the daily briefing email via SMTP STARTTLS, or return False in dry-run mode."""
    if dry_run:
        return False
    if not config.is_configured:
        raise ValueError(
            "EmailConfig is incomplete; set BRIEFING_EMAIL_TO, SMTP_USERNAME, and SMTP_PASSWORD."
        )

    msg = EmailMessage()
    msg["Subject"] = briefing.subject
    msg["From"] = config.username
    msg["To"] = config.to_address
    msg.set_content(briefing.text_body)
    msg.add_alternative(briefing.html_body, subtype="html")

    with smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=20) as server:
        server.starttls()
        assert config.username is not None and config.password is not None
        server.login(config.username, config.password)
        server.send_message(msg)
    return True
