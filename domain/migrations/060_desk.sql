-- 柜台古董询价清单：当班回访认领持久化与清单读取索引。
-- 词义是否改变由「下单时锁定的译词修订」与「当前核准译词」的词义键比较得出，
-- 不依赖修订号是否前进：原样重存只产生新修订，词义不变，原单仍列待答。

CREATE TABLE IF NOT EXISTS desk_followups (
    id INTEGER PRIMARY KEY,
    scope TEXT NOT NULL CHECK(length(scope) BETWEEN 1 AND 80),
    buyer TEXT NOT NULL CHECK(length(buyer) BETWEEN 1 AND 400),
    buyer_key TEXT NOT NULL CHECK(length(buyer_key) BETWEEN 1 AND 120),
    query_ref TEXT NOT NULL CHECK(length(query_ref) BETWEEN 1 AND 80),
    translation_ref TEXT NOT NULL CHECK(length(translation_ref) BETWEEN 1 AND 80),
    year INTEGER NOT NULL CHECK(year BETWEEN 1800 AND 2100),
    affected_count INTEGER NOT NULL DEFAULT 1 CHECK(affected_count >= 1),
    priority_key TEXT NOT NULL,
    teller TEXT NOT NULL CHECK(length(teller) BETWEEN 1 AND 80),
    claim_token TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'claimed' CHECK(status IN ('claimed','completed','released')),
    note TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TEXT
);

-- 每个当班范围至多有一个有效回访认领：两名柜员并发领取时由数据库兜底互斥。
CREATE UNIQUE INDEX IF NOT EXISTS desk_active_followup_scope
    ON desk_followups(scope) WHERE status = 'claimed';
CREATE INDEX IF NOT EXISTS desk_followups_buyer ON desk_followups(buyer_key);
CREATE INDEX IF NOT EXISTS desk_followups_scope_time ON desk_followups(scope, created_at DESC);
CREATE INDEX IF NOT EXISTS queries_revisions_buyer_year ON queries_revisions(buyer, year);
CREATE INDEX IF NOT EXISTS queries_revisions_translation
    ON queries_revisions(translations_ref, translations_revision);

-- 整张询价清单的单语句投影：可见链完整（撤回的上游仍隐藏），
-- 但允许译词修订前进，并按词义是否变化分桶 待答 / 待核。
CREATE VIEW IF NOT EXISTS desk_orders AS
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
    CASE WHEN lower(trim(pt.term)) = lower(trim(ct.term))
         THEN 'pending_answer' ELSE 'pending_verification' END AS state,
    CASE WHEN lower(trim(pt.term)) = lower(trim(ct.term))
         THEN '待答' ELSE '待核' END AS state_label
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
  AND cc.revision = nt.catalogs_revision;

-- Read-only compatibility aliases for the claim table.
CREATE VIEW IF NOT EXISTS followups AS
SELECT * FROM desk_followups;
CREATE VIEW IF NOT EXISTS desk_claims AS
SELECT * FROM desk_followups;
