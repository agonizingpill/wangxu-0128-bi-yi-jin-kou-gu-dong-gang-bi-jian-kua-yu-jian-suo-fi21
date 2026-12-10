"""Alias module for the counter desk workflow (:mod:`domain.desk`)."""
from domain.desk import *  # noqa: F401,F403
from domain.desk import (  # noqa: F401
    list_orders,
    available,
    fetch_worklist,
    select_candidate,
    next_followup,
    claim_followup,
    inspect_followup,
    seed_scenario,
    seed_desk,
    replay_story,
)
from domain import followups  # noqa: F401
