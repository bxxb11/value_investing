"""Daily investment briefing generator and Email/Gmail delivery."""

from investment_agent.briefing.dashboard_sync import (
    DashboardPayload,
    DashboardWebhookConfig,
    build_dashboard_payload,
    push_dashboard_to_sheets,
)
from investment_agent.briefing.email_sender import EmailConfig, send_briefing_email
from investment_agent.briefing.generator import BriefingDocument, generate_daily_briefing

__all__ = [
    "BriefingDocument",
    "DashboardPayload",
    "DashboardWebhookConfig",
    "EmailConfig",
    "build_dashboard_payload",
    "generate_daily_briefing",
    "push_dashboard_to_sheets",
    "send_briefing_email",
]
