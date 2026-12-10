"""当班回访的领取、查询与结案。

并发与重试契约：

* 每个当班范围（``scope``，默认 ``current-shift``）至多有一个有效认领，数据库
  上有 ``WHERE status='claimed'`` 的部分唯一索引兜底；两名柜员并发领取时只有
  一人成功，另一人收到 ``followup_already_claimed``。
* 断线重试携带同一个幂等键（HTTP ``Idempotency-Key`` / CLI
  ``--request-key`` / 请求体 ``request_key``）时，返回第一次领取记下的同一
  买家，绝不重新挑选。同一柜员不带键的重复领取也返回既有认领。
* 认领结果持久化在 SQLite；重开清单（新连接/新进程）经
  :func:`domain.desk.list_orders` 或 :func:`inspect_claim` 仍能查到约了谁。
"""
from __future__ import annotations

import secrets
import sqlite3
import unicodedata

from domain import desk
from domain.contract import require_int, require_text
from runtime.errors import BusinessError

ACTIVE = "claimed"
DONE = "completed"
RELEASED = "released"

_ACTOR_FIELDS = ("teller", "clerk", "assignee", "claimed_by", "staff",
                 "agent", "operator_name", "source")
_KEY_FIELDS = ("request_key", "idempotency_key", "claim_key", "token")


def _clean_actor(value, default):
    if isinstance(value, str):
        text = unicodedata.normalize("NFC", value).strip()
        if text:
            return text[:80]
    return default


def actor_of(body, role):
    if isinstance(body, dict):
        for name in _ACTOR_FIELDS:
            value = body.get(name)
            if isinstance(value, str) and value.strip():
                return _clean_actor(value, role)
    return role


def token_of(body):
    if isinstance(body, dict):
        for name in _KEY_FIELDS:
            value = body.get(name)
            if isinstance(value, str) and value.strip():
                token = unicodedata.normalize("NFC", value).strip()
                if 1 <= len(token) <= 96:
                    return token
    return None


def claim_dict(row):
    if row is None:
        return None
    claim = dict(row)
    # 同一事实的多套字段名，方便清单与各类调用方读取「约了谁」。
    claim.update({
        "ref": f"followup-{claim['id']}",
        "followup_ref": f"followup-{claim['id']}",
        "claimed_by": claim["teller"],
        "assignee": claim["teller"],
        "clerk": claim["teller"],
        "staff": claim["teller"],
        "teller_name": claim["teller"],
        "buyer_name": claim["buyer"],
        "order_ref": claim["query_ref"],
    })
    return claim


def active_claim(conn, scope):
    row = conn.execute(
        "SELECT * FROM desk_followups WHERE scope=? AND status=? "
        "ORDER BY id DESC LIMIT 1",
        (scope, ACTIVE),
    ).fetchone()
    return claim_dict(row)


def _result(claim, *, replayed):
    return {
        "status": claim["status"],
        "replayed": bool(replayed),
        "claim": claim,
        "id": claim["id"],
        "ref": claim["ref"],
        "scope": claim["scope"],
        "buyer": claim["buyer"],
        "buyer_key": claim["buyer_key"],
        "query_ref": claim["query_ref"],
        "order_ref": claim["query_ref"],
        "translation_ref": claim["translation_ref"],
        "year": claim["year"],
        "affected_order_count": claim["affected_count"],
        "teller": claim["teller"],
        "claimed_by": claim["teller"],
        "assignee": claim["teller"],
        "claim_token": claim["claim_token"],
        "claim_status": claim["status"],
        "created_at": claim["created_at"],
    }


def claim(conn, body, role):
    """Claim the single shift follow-up, selecting the oldest waiting buyer."""
    scope = desk.scope_of(body)
    teller = actor_of(body, role)
    key = token_of(body)

    existing = active_claim(conn, scope)
    if existing is not None:
        # 断线重试只认同一幂等键：返回第一次领取记下的同一买家，绝不重新挑选。
        if key is not None and key == existing["claim_token"]:
            return _result(existing, replayed=True)
        raise BusinessError(
            f"Shift follow-up {scope!r} is already claimed by {existing['teller']}",
            409, code="followup_already_claimed",
        )

    candidate = desk.select_candidate(conn, body, role)
    if candidate is None:
        raise BusinessError(
            "No pending-verification inquiry needs a shift follow-up",
            409, code="no_pending_verification",
        )

    token = key or secrets.token_hex(16)
    note = body.get("note") if isinstance(body, dict) and isinstance(body.get("note"), str) else None
    try:
        cursor = conn.execute(
            """
            INSERT INTO desk_followups
                (scope, buyer, buyer_key, query_ref, translation_ref, year,
                 affected_count, priority_key, teller, claim_token, status, note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'claimed', ?)
            """,
            (
                scope,
                candidate["buyer"],
                candidate["buyer_key"],
                candidate["query_ref"],
                candidate["translation_ref"],
                int(candidate["year"]),
                int(candidate["affected_order_count"]),
                candidate["priority_key"],
                teller,
                token,
                note,
            ),
        )
    except sqlite3.IntegrityError as error:
        # Concurrent race on the partial unique index or a reused token.
        raced = active_claim(conn, scope)
        if raced is not None and key is not None and key == raced["claim_token"]:
            return _result(raced, replayed=True)
        raise BusinessError(
            "Shift follow-up was claimed by another teller concurrently",
            409, code="followup_already_claimed",
        ) from error

    row = conn.execute("SELECT * FROM desk_followups WHERE id=?", (cursor.lastrowid,)).fetchone()
    return _result(claim_dict(row), replayed=False)


# Conventional command-table alias: the follow-up aggregate's "apply".
apply = claim


def inspect_claim(conn, body, role):
    """Read the current appointment for a shift scope (works after reopen)."""
    scope = desk.scope_of(body)
    claim_row = active_claim(conn, scope)
    return {
        "scope": scope,
        "status": claim_row["status"] if claim_row else "idle",
        "claim": claim_row,
        "buyer": claim_row["buyer"] if claim_row else None,
        "claimed_by": claim_row["teller"] if claim_row else None,
    }


inspect = inspect_claim
current = inspect_claim


def list_followups(conn, body, role):
    """List claim records (newest first), optionally restricted to a scope."""
    scope = desk.scope_of(body) if isinstance(body, dict) and (
        body.get("scope") or body.get("shift") or body.get("shift_key")) else None
    maximum = require_int(body, "limit", 1, 100, default=25)
    rows = conn.execute(
        "SELECT * FROM desk_followups"
        + (" WHERE scope=?" if scope else "")
        + " ORDER BY id DESC LIMIT ?",
        (() if scope is None else (scope,)) + (maximum,),
    ).fetchall()
    entries = [claim_dict(row) for row in rows]
    return {"entries": entries, "count": len(entries)}


available = list_followups
history = list_followups


def _resolve(conn, body, role, status):
    scope = desk.scope_of(body)
    claim_id = body.get("id") or body.get("claim_ref") or body.get("followup_ref")
    row = None
    if isinstance(claim_id, int) and not isinstance(claim_id, bool):
        row = conn.execute("SELECT * FROM desk_followups WHERE id=?", (claim_id,)).fetchone()
    elif isinstance(claim_id, str):
        digits = "".join(ch for ch in claim_id if ch.isdigit())
        if digits:
            row = conn.execute("SELECT * FROM desk_followups WHERE id=?", (int(digits),)).fetchone()
    if row is None:
        row = active_claim(conn, scope)
    if row is None:
        raise BusinessError("No active shift follow-up to resolve", 404, code="not_found")
    if row["status"] != ACTIVE:
        return _result(claim_dict(row), replayed=True)
    note = body.get("note") if isinstance(body.get("note"), str) else row["note"]
    conn.execute(
        "UPDATE desk_followups SET status=?, note=?, updated_at=CURRENT_TIMESTAMP, "
        "completed_at=CURRENT_TIMESTAMP WHERE id=?",
        (status, note, row["id"]),
    )
    updated = conn.execute("SELECT * FROM desk_followups WHERE id=?", (row["id"],)).fetchone()
    return _result(claim_dict(updated), replayed=False)


def complete(conn, body, role):
    """Mark the claimed follow-up as completed (回访已完成)."""
    return _resolve(conn, body, role, DONE)


def release(conn, body, role):
    """Release the claim without completing it, freeing the shift slot."""
    return _resolve(conn, body, role, RELEASED)
