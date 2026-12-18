"""Minimalist Compound Knowledge module: Dossiers + Overrides (PRD v1.6)."""

from investment_agent.knowledge.context import build_knowledge_context
from investment_agent.knowledge.models import (
    DossierSummary,
    IndustryTrackSummary,
    InvalidationTriggers,
    KnowledgeContext,
    OverrideEvaluation,
    OverrideScope,
    OverrideStatus,
    RejectionCategory,
    ReviewTrigger,
    ScopedOverride,
    UnfreezeCondition,
)
from investment_agent.knowledge.overrides import (
    evaluate_override_for_recommendation,
    validate_override_ttl,
)
from investment_agent.knowledge.store import KnowledgeStore

__all__ = [
    "DossierSummary",
    "IndustryTrackSummary",
    "InvalidationTriggers",
    "KnowledgeContext",
    "KnowledgeStore",
    "OverrideEvaluation",
    "OverrideScope",
    "OverrideStatus",
    "RejectionCategory",
    "ReviewTrigger",
    "ScopedOverride",
    "UnfreezeCondition",
    "build_knowledge_context",
    "evaluate_override_for_recommendation",
    "validate_override_ttl",
]
