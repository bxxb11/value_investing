"""Daily investment briefing generator and Email/Gmail delivery."""

from investment_agent.briefing.email_sender import EmailConfig, send_briefing_email
from investment_agent.briefing.generator import BriefingDocument, generate_daily_briefing

__all__ = [
    "BriefingDocument",
    "EmailConfig",
    "generate_daily_briefing",
    "send_briefing_email",
]
