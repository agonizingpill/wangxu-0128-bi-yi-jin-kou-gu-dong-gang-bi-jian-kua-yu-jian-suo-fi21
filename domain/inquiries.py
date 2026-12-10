"""Alias module for the antique inquiry list (:mod:`domain.desk`)."""
from domain.desk import (  # noqa: F401
    PENDING_ANSWER,
    PENDING_VERIFICATION,
    LABELS,
    DEFAULT_SCOPE,
    fetch_worklist,
    list_orders,
    list_inquiries,
    inquiry_list,
    list_desk,
    available,
    next_followup,
    select_candidate,
    reaffirm_translation,
    seed_scenario,
    seed_desk,
    seed_command,
    replay_story,
    meaning_key,
    normalize_state,
    scope_of,
)
from domain import followups  # noqa: F401

__all__ = [
    "list_orders", "list_inquiries", "inquiry_list", "list_desk",
    "available", "fetch_worklist", "next_followup", "select_candidate",
    "reaffirm_translation", "seed_scenario", "seed_desk", "seed_command",
    "replay_story", "meaning_key", "normalize_state", "scope_of",
    "followups", "PENDING_ANSWER", "PENDING_VERIFICATION", "LABELS",
    "DEFAULT_SCOPE",
]
