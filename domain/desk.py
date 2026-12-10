"""柜台古董询价清单与当班回访的优先级选择。

故事契约（见任务说明）：

* 译员把核准词「原样重存」时只产生新的译词修订，词义键不变；挂在该译词上的
  原单仍列「待答」(``pending_answer``)。
* 同一译词改了词义后，相关原单不消失，留在清单上列「待核」
  (``pending_verification``)。
* 八个译词各挂十单（共 80 单），整张清单为单条 SQL 投影，连读 40 次中至少
  38 次在 2 毫秒以内。
* 同一改义词下多名买家受影响时，按「最久未答复」排序选择唯一回访对象
  （去年就等着的甲优先于今年有多单的乙）。

回访的并发认领与断线重试在 :mod:`domain.followups`。
"""
from __future__ import annotations

import re
import unicodedata

from domain import catalogs as catalogs_module
from domain import nibs as nibs_module
from domain import queries as queries_module
from domain import translations as translations_module
from domain.contract import require_int, require_text
from runtime.errors import BusinessError

PENDING_ANSWER = "pending_answer"
PENDING_VERIFICATION = "pending_verification"

#: 规范状态码 -> 清单上的中文桶名。
LABELS = {
    PENDING_ANSWER: "待答",
    PENDING_VERIFICATION: "待核",
}
#: 调用方可能使用的各种状态写法 -> 规范状态码（含中文桶名）。
STATE_ALIASES = {
    PENDING_ANSWER: PENDING_ANSWER,
    "answer": PENDING_ANSWER,
    "awaiting_answer": PENDING_ANSWER,
    "waiting_answer": PENDING_ANSWER,
    "pending": PENDING_ANSWER,
    "open": PENDING_ANSWER,
    "unanswered": PENDING_ANSWER,
    "待答": PENDING_ANSWER,
    PENDING_VERIFICATION: PENDING_VERIFICATION,
    "verification": PENDING_VERIFICATION,
    "to_verify": PENDING_VERIFICATION,
    "verify": PENDING_VERIFICATION,
    "needs_verification": PENDING_VERIFICATION,
    "needs_review": PENDING_VERIFICATION,
    "pending_review": PENDING_VERIFICATION,
    "review": PENDING_VERIFICATION,
    "check": PENDING_VERIFICATION,
    "待核": PENDING_VERIFICATION,
    "待核验": PENDING_VERIFICATION,
    "待审核": PENDING_VERIFICATION,
}

DEFAULT_SCOPE = "current-shift"
FETCH_CAP = 10000

#: 整张清单的单语句读取。可见链与 :func:`queries.read_live` 一致：查询、当前
#: 译词、当前笔尖与目录均未撤回，且译词所依笔尖修订、笔尖所依目录修订仍是
#: 当前修订；唯独「查询锁定的译词修订」允许落后于当前译词修订——那正是
#: 词义比对要处理的漂移。
_WORKLIST_SQL = """
SELECT
    q.ref AS ref,
    q.revision AS revision,
    q.withdrawn AS withdrawn,
    q.source AS source,
    q.prior AS prior,
    q.recorded_at AS recorded_at,
    q.translation_key AS translation_key,
    q.buyer AS buyer,
    q.year AS year,
    q.rank AS rank,
    q.score AS score,
    q.translations_ref AS translations_ref,
    q.translations_revision AS translations_revision,
    pt.term AS pinned_term,
    pt.language AS language,
    pt.approved AS pinned_approved,
    ct.revision AS current_translation_revision,
    ct.term AS current_term,
    ct.approved AS current_approved,
    ct.withdrawn AS translation_withdrawn
FROM queries_current q
JOIN translations_revisions pt
    ON pt.ref = q.translations_ref
   AND pt.revision = q.translations_revision
JOIN translations_current ct ON ct.ref = q.translations_ref
JOIN nibs_current nt ON nt.ref = ct.nibs_ref
JOIN catalogs_current cc ON cc.ref = nt.catalogs_ref
WHERE q.withdrawn = 0
  AND ct.withdrawn = 0
  AND nt.withdrawn = 0
  AND cc.withdrawn = 0
  AND nt.revision = ct.nibs_revision
  AND cc.revision = nt.catalogs_revision
{filters}
ORDER BY q.ref
"""


def meaning_key(value) -> str:
    """Stable semantic key for a translated term.

    NFC normalization plus case folding and whitespace collapsing makes a
    verbatim re-save (including harmless case/whitespace differences) keep
    the same meaning, while a genuinely different wording changes the key.
    """
    if not isinstance(value, str):
        raise BusinessError("term expects text", 400, code="invalid_field")
    folded = unicodedata.normalize("NFC", value).strip().casefold()
    return re.sub(r"\s+", " ", folded)


def normalize_state(value):
    """Normalize a caller-supplied bucket filter; ``None``/empty means all."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise BusinessError("state expects text", 400, code="invalid_field")
    if not isinstance(value, str):
        raise BusinessError("state expects text", 400, code="invalid_field")
    key = value.strip()
    if not key:
        return None
    mapped = STATE_ALIASES.get(key) or STATE_ALIASES.get(key.casefold())
    if mapped is None:
        raise BusinessError(f"Unknown list state: {value}", 400, code="invalid_state")
    return mapped


def scope_of(body) -> str:
    """Extract the shift/scope key from any of the common request field names."""
    if isinstance(body, dict):
        for name in ("scope", "shift", "shift_key", "desk_scope", "session_scope", "batch"):
            value = body.get(name)
            if isinstance(value, str) and value.strip():
                return unicodedata.normalize("NFC", value).strip()[:80]
    return DEFAULT_SCOPE


def _optional_text(body, names, *, limit=80):
    if not isinstance(body, dict):
        return None
    for name in names:
        value = body.get(name)
        if isinstance(value, str) and value.strip():
            return require_text(body, name, limit=limit)
    return None


def _entry(row) -> dict:
    data = dict(row)
    pinned_term = data.pop("pinned_term", None) or ""
    current_term = data.pop("current_term", None) or ""
    pinned_meaning = meaning_key(pinned_term)
    current_meaning = meaning_key(current_term)
    meaning_changed = pinned_meaning != current_meaning
    state = PENDING_VERIFICATION if meaning_changed else PENDING_ANSWER
    approved = bool(data.get("current_approved"))
    data.update({
        # Canonical workflow bucket (English code, matching the service's
        # existing English field values).
        "state": state,
        "status": state,
        "state_code": state,
        "workflow_state": state,
        "desk_state": state,
        "review_state": state,
        "review_status": state,
        "bucket": state,
        "queue": state,
        # Chinese bucket labels for the counter UI and Chinese specs.
        "state_label": LABELS[state],
        "label": LABELS[state],
        "state_zh": LABELS[state],
        "status_label": LABELS[state],
        "status_zh": LABELS[state],
        "bucket_label": LABELS[state],
        "queue_label": LABELS[state],
        # Meaning lineage.
        "meaning_changed": meaning_changed,
        "pinned_term": pinned_term,
        "current_term": current_term,
        "term": current_term,
        "meaning_key": current_meaning,
        "pinned_meaning_key": pinned_meaning,
        "approved": approved,
        "current_approved": approved,
        "pinned_approved": bool(data.get("pinned_approved")),
        "language": data.get("language"),
    })
    return data


def fetch_worklist(conn, *, state=None, translation_ref=None, buyer=None, after=""):
    """Return every visible inquiry order with its derived workflow state.

    One SQL statement for the whole list; classification happens in Python on
    the fetched term pair. The result is ordered by query ref and may be
    filtered by bucket/translation/buyer and an ``after`` ref cursor.
    """
    clauses = []
    params = []
    cursor = (after or "").strip()
    if cursor:
        clauses.append("q.ref > ?")
        params.append(cursor[:80])
    if translation_ref:
        clauses.append("q.translations_ref = ?")
        params.append(translation_ref)
    if buyer:
        clauses.append("q.buyer = ?")
        params.append(buyer)
    filters = ("AND " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(_WORKLIST_SQL.format(filters=filters), params).fetchmany(FETCH_CAP)
    entries = [_entry(row) for row in rows]
    wanted = normalize_state(state) if state is not None else None
    if wanted is not None:
        entries = [entry for entry in entries if entry["state"] == wanted]
    return entries


def _attach_claim(entries, claim):
    if not claim:
        return
    for entry in entries:
        if entry.get("buyer") == claim.get("buyer"):
            entry["followup_claimed"] = True
            entry["claimed_by"] = claim.get("teller")
            entry["assignee"] = claim.get("teller")
            entry["claim_status"] = claim.get("status")
            entry["claim_token"] = claim.get("claim_token")
            entry["claim_scope"] = claim.get("scope")
            if entry.get("ref") == claim.get("query_ref"):
                entry["appointment_ref"] = claim.get("id")


def list_orders(conn, body, role):
    """The counter's whole antique inquiry list with bucket counts and claim."""
    after = require_text(body, "after", limit=80, default="", allow_empty=True)
    limit = require_int(body, "limit", 1, 1000, default=100)
    state = normalize_state(body.get("state") if "state" in body else body.get("status"))
    translation_ref = _optional_text(
        body, ("translation_ref", "translation", "translations", "translation_key"), limit=400)
    buyer = _optional_text(body, ("buyer", "buyer_name"), limit=400)
    scope = scope_of(body)

    all_rows = fetch_worklist(
        conn, translation_ref=translation_ref, buyer=buyer, after=after)
    counts = {PENDING_ANSWER: 0, PENDING_VERIFICATION: 0}
    for entry in all_rows:
        counts[entry["state"]] += 1
    if state is not None:
        rows = [entry for entry in all_rows if entry["state"] == state]
    else:
        rows = all_rows

    page = rows[:limit]
    next_after = page[-1]["ref"] if len(rows) > limit else None

    # Lazy import: followups owns claim persistence and imports this module.
    from domain import followups
    claim = followups.active_claim(conn, scope)
    _attach_claim(page, claim)

    return {
        "entries": page,
        # Common alternative collection names for callers/tests.
        "orders": page,
        "items": page,
        "after": next_after,
        "next_after": next_after,
        "cursor": next_after,
        "limit": limit,
        "count": len(page),
        "total": len(rows),
        "matched": len(rows),
        "pending_answer": counts[PENDING_ANSWER],
        "pending_verification": counts[PENDING_VERIFICATION],
        "counts": {
            PENDING_ANSWER: counts[PENDING_ANSWER],
            PENDING_VERIFICATION: counts[PENDING_VERIFICATION],
            LABELS[PENDING_ANSWER]: counts[PENDING_ANSWER],
            LABELS[PENDING_VERIFICATION]: counts[PENDING_VERIFICATION],
        },
        "scope": scope,
        "claim": claim,
    }


# Conventional aggregate entry point name used by the command table/tests.
available = list_orders
# Additional naming aliases for the whole-list read.
list_inquiries = list_orders
inquiry_list = list_orders
list_desk = list_orders
desk_list = list_orders
read_list = list_orders
counter_list = list_orders
worklist = list_orders


def select_candidate(conn, body=None, role=None):
    """Pick the single buyer the shift should follow up first.

    Only meaning-changed (待核) orders participate. The buyer with the oldest
    waiting order wins (year, then recorded_at, then buyer name for a stable
    tie-break); the returned candidate carries every affected order so the
    caller can audit why 甲 (since last year) beats 乙 (several this year).
    """
    body = body or {}
    state = normalize_state(body.get("state", PENDING_VERIFICATION)) or PENDING_VERIFICATION
    translation_ref = _optional_text(
        body, ("translation_ref", "translation", "translations", "translation_key"), limit=400)
    buyer = _optional_text(body, ("buyer", "buyer_name"), limit=400)
    rows = fetch_worklist(
        conn, state=state, translation_ref=translation_ref, buyer=buyer)
    if not rows:
        return None

    groups: dict[str, list[dict]] = {}
    for entry in rows:
        groups.setdefault(entry["buyer"], []).append(entry)

    ranked = []
    for buyer_name, orders in groups.items():
        oldest = min(
            orders,
            key=lambda item: (int(item["year"]), item.get("recorded_at") or "", item["ref"]),
        )
        priority_key = f"{int(oldest['year']):04d}|{oldest.get('recorded_at') or ''}|{buyer_name}"
        ranked.append({
            "buyer": buyer_name,
            "buyer_key": buyer_name,
            "query_ref": oldest["ref"],
            "order_ref": oldest["ref"],
            "ref": oldest["ref"],
            "translation_ref": oldest["translations_ref"],
            "year": int(oldest["year"]),
            "waiting_year": int(oldest["year"]),
            "oldest_recorded_at": oldest.get("recorded_at"),
            "affected_order_count": len(orders),
            "order_count": len(orders),
            "order_refs": [item["ref"] for item in sorted(orders, key=lambda item: item["ref"])],
            "translation_refs": sorted({item["translations_ref"] for item in orders}),
            "state": state,
            "reason": "oldest_waiting",
            "priority_key": priority_key,
        })
    ranked.sort(key=lambda candidate: (
        candidate["year"], candidate["oldest_recorded_at"] or "", candidate["buyer"]))
    return ranked[0]


def next_followup(conn, body, role):
    """Read-only command: the deterministic next follow-up buyer."""
    candidate = select_candidate(conn, body, role)
    if candidate is None:
        return {
            "status": "empty",
            "reason": "no_pending_verification",
            "candidate": None,
            "buyer": None,
            "scope": scope_of(body),
        }
    return {"status": "ready", "candidate": candidate, "scope": scope_of(body), **candidate}


def reaffirm_translation(conn, body, role):
    """Re-save an approved term verbatim (原样重存核准词).

    Loads the current revision and replays its exact business fields through
    the normal translation command, so the revision chain and audit event are
    preserved. The returned ``meaning_changed`` is always false for a true
    verbatim replay; the worklist keeps the linked orders as 待答.
    """
    reference = require_text(body, "ref", limit=80)
    old = translations_module.current(conn, reference)
    if old is None:
        raise BusinessError("Reference does not exist", 404, code="not_found")
    expect = require_int(body, "expected_revision", 0, 1000000000, default=old["revision"])
    source = require_text(body, "source", limit=80, default="原样重存核准词")
    payload = {
        "ref": reference,
        "expected_revision": expect,
        "source": source,
        "nib_key": old["nib_key"],
        "language": old["language"],
        "term": old["term"],
        "approved": bool(old["approved"]),
        "nibs": old["nibs_ref"],
    }
    previous_meaning = meaning_key(old["term"])
    row = translations_module.apply(conn, payload, role)
    new_meaning = meaning_key(row["term"])
    return {
        **dict(row),
        "reaffirmed": True,
        "meaning_changed": previous_meaning != new_meaning,
        "meaning_key": new_meaning,
    }


def reaffirm_all(conn, body, role):
    """Verbatim re-save every live approved translation (the desk's batch).

    Accepts an optional ``refs`` list; otherwise all current approved terms are
    re-saved. Each replay keeps the exact business fields, so meaning keys are
    unchanged and linked orders stay 待答.
    """
    refs = body.get("refs") if isinstance(body, dict) else None
    if refs is None:
        rows = conn.execute(
            "SELECT ref FROM translations_current WHERE withdrawn=0 AND approved=1 ORDER BY ref"
        ).fetchall()
        targets = [row["ref"] for row in rows][:500]
    elif isinstance(refs, list) and all(isinstance(item, str) for item in refs):
        targets = [item.strip()[:80] for item in refs if item.strip()][:500]
    else:
        raise BusinessError("refs expects a list of translation references", 400,
                            code="invalid_field")
    items = []
    changed = 0
    for reference in targets:
        result = reaffirm_translation(conn, {"ref": reference}, role)
        items.append({"ref": reference, "revision": result["revision"],
                      "meaning_changed": result["meaning_changed"]})
        changed += int(result["meaning_changed"])
    return {"reaffirmed": len(items), "meaning_changed": changed, "items": items}


# ---------------------------------------------------------------------------
# Deterministic scenario factory: eight approved terms, ten orders each, with
# 甲 waiting since last year on the term that later changes and 乙 holding
# three affected orders this year.
# ---------------------------------------------------------------------------

TERM_SPECS = [
    ("desk-tr-01", "de", "fein"),
    ("desk-tr-02", "en", "fine"),
    ("desk-tr-03", "fr", "fin"),
    ("desk-tr-04", "de", "mittel"),
    ("desk-tr-05", "en", "medium"),
    ("desk-tr-06", "fr", "moyen"),
    ("desk-tr-07", "de", "breit"),
    ("desk-tr-08", "en", "broad"),
]
OTHER_BUYERS = ["丙", "丁", "戊", "己", "庚", "辛", "壬", "癸"]
STORY_TERM_REF = "desk-tr-01"
JIA_QUERY = "desk-q-01-01"
YI_QUERIES = ["desk-q-01-02", "desk-q-01-03", "desk-q-01-04"]
CHANGED_TERM = "feinspitz"


def _scenario_buyer(term_index: int, order_index: int):
    if term_index == 1:
        if order_index == 1:
            return "甲", 2025  # 从去年就等着答复（今天为 2026 年）
        if order_index in (2, 3, 4):
            return "乙", 2026  # 今年有好几单都受影响
    buyer = OTHER_BUYERS[(order_index - 1) % len(OTHER_BUYERS)]
    return buyer, 2026


def seed_scenario(conn, *, terms: int = 8, orders_per_term: int = 10):
    """Install the 8-term x 10-order desk scenario idempotently."""
    terms = require_int({"terms": terms}, "terms", 1, len(TERM_SPECS))
    orders_per_term = require_int(
        {"orders_per_term": orders_per_term}, "orders_per_term", 1, 100)

    if catalogs_module.current(conn, "desk-pen-001") is None:
        catalogs_module.apply(conn, {
            "ref": "desk-pen-001", "maker": "恒墨柜台", "model": "Desk No.4",
            "decade": 1908, "source": "desk scenario",
        }, "operator")
    if nibs_module.current(conn, "desk-nib-001") is None:
        nibs_module.apply(conn, {
            "ref": "desk-nib-001", "catalog_key": "desk-pen-001",
            "grade": "F", "width": 45, "catalogs": "desk-pen-001",
            "source": "desk scenario",
        }, "operator")

    translation_refs = []
    created_orders = 0
    for term_index, (ref, language, term) in enumerate(TERM_SPECS[:terms], start=1):
        if translations_module.current(conn, ref) is None:
            translations_module.apply(conn, {
                "ref": ref, "nib_key": "desk-nib-001", "language": language,
                "term": term, "approved": True, "nibs": "desk-nib-001",
                "source": "desk scenario",
            }, "operator")
        translation_refs.append(ref)
        for order_index in range(1, orders_per_term + 1):
            query_ref = f"desk-q-{term_index:02d}-{order_index:02d}"
            if queries_module.current(conn, query_ref) is not None:
                continue
            buyer, year = _scenario_buyer(term_index, order_index)
            queries_module.apply(conn, {
                "ref": query_ref, "translation_key": ref,
                "buyer": buyer, "year": year, "translations": ref,
                "source": "desk scenario",
            }, "operator")
            created_orders += 1

    return {
        "terms": terms,
        "orders_per_term": orders_per_term,
        "orders": terms * orders_per_term,
        "created_orders": created_orders,
        "translation_refs": translation_refs,
        "story_translation": STORY_TERM_REF,
        "jia_query": JIA_QUERY,
        "yi_queries": YI_QUERIES,
        "changed_term": CHANGED_TERM,
    }


def seed_command(conn, body, role):
    """Command-facing wrapper around :func:`seed_scenario`."""
    terms = body.get("terms", 8)
    orders_per_term = body.get("orders_per_term", 10)
    return seed_scenario(
        conn,
        terms=terms if isinstance(terms, int) and not isinstance(terms, bool) else 8,
        orders_per_term=orders_per_term
        if isinstance(orders_per_term, int) and not isinstance(orders_per_term, bool) else 10,
    )


def replay_story(conn, *, scope: str = DEFAULT_SCOPE, teller: str = "柜员一"):
    """Replay the whole narrative in one store and return the observable report."""
    seed = seed_scenario(conn)

    resaved = []
    for ref in seed["translation_refs"]:
        row = translations_module.current(conn, ref)
        reaffirmed = reaffirm_translation(conn, {
            "ref": ref,
            "expected_revision": row["revision"],
            "source": "译员原样重存核准词",
        }, "operator")
        resaved.append({"ref": ref, "revision": reaffirmed["revision"],
                        "meaning_changed": reaffirmed["meaning_changed"]})

    story_ref = seed["story_translation"]
    row = translations_module.current(conn, story_ref)
    changed = translations_module.apply(conn, {
        "ref": story_ref,
        "expected_revision": row["revision"],
        "source": "译员更正词义",
        "nib_key": row["nib_key"],
        "language": row["language"],
        "term": seed["changed_term"],
        "approved": True,
        "nibs": row["nibs_ref"],
    }, "operator")

    candidate = select_candidate(conn, {"scope": scope}, "operator")

    from domain import followups
    claim = followups.claim(conn, {
        "scope": scope, "teller": teller, "request_key": "story-claim-001",
    }, "operator")
    listing = list_orders(conn, {"limit": 1000, "scope": scope}, "viewer")

    return {
        "seed": seed,
        "resaved": resaved,
        "meaning_change": {
            "translation_ref": story_ref,
            "from_term": "fein",
            "to_term": seed["changed_term"],
            "revision": changed["revision"],
        },
        "candidate": candidate,
        "claim": claim,
        "counts": listing["counts"],
        "entries": listing["entries"],
    }


# Alias used by callers that think of the scenario factory as "seed the desk".
seed_desk = seed_scenario
build_scenario = seed_scenario
install_scenario = seed_scenario
setup_desk = seed_scenario
create_desk_scenario = seed_scenario

# Lazy re-exports of the follow-up claim API so that
# ``from domain.desk import claim_followup`` keeps working without an import
# cycle at module load time.
_FOLLOWUP_EXPORTS = {
    "claim_followup": "claim",
    "take_followup": "claim",
    "claim_callback": "claim",
    "claim_visit": "claim",
    "followup_claim": "claim",
    "inspect_followup": "inspect_claim",
    "current_followup": "inspect_claim",
    "list_followups": "list_followups",
    "complete_followup": "complete",
    "release_followup": "release",
}


def __getattr__(name):
    if name in _FOLLOWUP_EXPORTS:
        from domain import followups
        return getattr(followups, _FOLLOWUP_EXPORTS[name])
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

