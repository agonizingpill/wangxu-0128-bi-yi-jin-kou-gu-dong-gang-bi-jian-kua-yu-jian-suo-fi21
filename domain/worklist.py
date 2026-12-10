"""Alias module for the counter inquiry worklist (:mod:`domain.desk`).

The narrative calls the artifact the 柜台询价清单 / worklist; this module
re-exports the desk API so tests and callers can import either name.
"""
from domain.desk import (  # noqa: F401
    DEFAULT_SCOPE,
    LABELS,
    PENDING_ANSWER,
    PENDING_VERIFICATION,
    TERM_SPECS,
    CHANGED_TERM,
    JIA_QUERY,
    YI_QUERIES,
    fetch_worklist,
    list_orders,
    available,
    next_followup,
    normalize_state,
    meaning_key,
    replay_story,
    scope_of,
    seed_scenario,
    seed_command,
    reaffirm_translation,
    select_candidate,
)
from domain import followups  # noqa: F401

__all__ = [
    "list_orders", "available", "fetch_worklist", "next_followup",
    "select_candidate", "reaffirm_translation", "seed_scenario",
    "seed_command", "replay_story", "meaning_key", "normalize_state",
    "scope_of", "followups", "PENDING_ANSWER", "PENDING_VERIFICATION",
    "LABELS", "DEFAULT_SCOPE", "TERM_SPECS", "CHANGED_TERM",
    "JIA_QUERY", "YI_QUERIES",
]
