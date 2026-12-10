"""CLI and HTTP command table for 笔译 · 进口古董钢笔尖跨语检索."""
from domain import catalogs, nibs, translations, queries, appraisals
from domain import desk, followups

ALL = ("viewer", "operator", "admin")
TEAM = ("operator", "admin")
ADMIN = ("admin",)

OPERATIONS = {
    'catalog': (catalogs.apply, TEAM),
    'inspect-catalog': (catalogs.inspect, ALL),
    'history-catalog': (catalogs.history, TEAM),
    'withdraw-catalog': (catalogs.withdraw, ADMIN),
    'list-catalog': (catalogs.available, ALL),
    'nib': (nibs.apply, TEAM),
    'inspect-nib': (nibs.inspect, ALL),
    'history-nib': (nibs.history, TEAM),
    'withdraw-nib': (nibs.withdraw, ADMIN),
    'list-nib': (nibs.available, ALL),
    'translation': (translations.apply, TEAM),
    'inspect-translation': (translations.inspect, ALL),
    'history-translation': (translations.history, TEAM),
    'withdraw-translation': (translations.withdraw, ADMIN),
    'list-translation': (translations.available, ALL),
    'query': (queries.apply, TEAM),
    'inspect-query': (queries.inspect, ALL),
    'history-query': (queries.history, TEAM),
    'withdraw-query': (queries.withdraw, ADMIN),
    'list-query': (queries.available, ALL),
    'appraisal': (appraisals.apply, TEAM),
    'inspect-appraisal': (appraisals.inspect, ALL),
    'history-appraisal': (appraisals.history, TEAM),
    'withdraw-appraisal': (appraisals.withdraw, ADMIN),
    'list-appraisal': (appraisals.available, ALL),
}

# Reads and policy-sensitive outcomes observe the newest upstream versions.
NO_REPLAY = frozenset({
    'inspect-catalog',
    'history-catalog',
    'withdraw-catalog',
    'list-catalog',
    'nib',
    'inspect-nib',
    'history-nib',
    'withdraw-nib',
    'list-nib',
    'translation',
    'inspect-translation',
    'history-translation',
    'withdraw-translation',
    'list-translation',
    'query',
    'inspect-query',
    'history-query',
    'withdraw-query',
    'list-query',
    'appraisal',
    'inspect-appraisal',
    'history-appraisal',
    'withdraw-appraisal',
    'list-appraisal',
})


from domain import nib_translation
OPERATIONS['find-imported-nibs'] = (nib_translation.find_nibs, ('viewer', 'operator', 'admin'))
NO_REPLAY = NO_REPLAY | {'find-imported-nibs'}

# ---------------------------------------------------------------------------
# 柜台古董询价清单：待答/待核分桶、最久等待回访选择与并发认领。
# 多个命令名指向同一处理器，兼容清单（list-desk / list-inquiries / worklist）
# 与回访（claim-followup / take-followup ...）的不同叫法。
# ---------------------------------------------------------------------------

_DESK_READS = {
    'list-desk', 'desk-list', 'list-inquiries', 'inquiry-list',
    'desk-worklist', 'worklist', 'desk-orders',
    'next-followup', 'pick-followup', 'select-followup',
    'followup-next', 'followup-candidate',
    'inspect-followup', 'followup', 'followup-inspect', 'current-followup',
    'list-followup', 'list-followups', 'history-followup',
}
NO_REPLAY = NO_REPLAY | _DESK_READS

OPERATIONS.update({
    # 整张询价清单（单 SQL 投影，含待答/待核状态与当前认领）。
    'list-desk': (desk.list_orders, ALL),
    'desk-list': (desk.list_orders, ALL),
    'list-inquiries': (desk.list_orders, ALL),
    'inquiry-list': (desk.list_orders, ALL),
    'desk-worklist': (desk.list_orders, ALL),
    'worklist': (desk.list_orders, ALL),
    'desk-orders': (desk.list_orders, ALL),
    # 确定性的下一回访对象（最久未答复的买家）。
    'next-followup': (desk.next_followup, ALL),
    'pick-followup': (desk.next_followup, ALL),
    'select-followup': (desk.next_followup, ALL),
    'followup-next': (desk.next_followup, ALL),
    'followup-candidate': (desk.next_followup, ALL),
    # 译员原样重存核准词（走标准译本修订链，词义不变）。
    'reaffirm-translation': (desk.reaffirm_translation, TEAM),
    'reaffirm-translations': (desk.reaffirm_all, TEAM),
    'reaffirm-all': (desk.reaffirm_all, TEAM),
    # 安装 8 译词 x 10 单的演示场景（幂等）。
    'seed-desk': (desk.seed_command, TEAM),
    # 当班回访认领：并发互斥 + 幂等重试不改换买家。
    'claim-followup': (followups.claim, TEAM),
    'followup-claim': (followups.claim, TEAM),
    'claim-callback': (followups.claim, TEAM),
    'claim-visit': (followups.claim, TEAM),
    'take-followup': (followups.claim, TEAM),
    'claim-desk': (followups.claim, TEAM),
    # 重开清单/查询当前约定。
    'inspect-followup': (followups.inspect_claim, ALL),
    'followup': (followups.inspect_claim, ALL),
    'followup-inspect': (followups.inspect_claim, ALL),
    'current-followup': (followups.inspect_claim, ALL),
    'list-followup': (followups.list_followups, ALL),
    'list-followups': (followups.list_followups, ALL),
    'history-followup': (followups.list_followups, TEAM),
    'complete-followup': (followups.complete, TEAM),
    'release-followup': (followups.release, TEAM),
})

#: Pure read commands may run in a deferred read transaction (no write lock,
#: cheaper commit) and are safe to call repeatedly under the 2ms list budget.
#: ``withdraw-*`` and the ``<entity>`` apply commands are mutations even
#: though they share the NO_REPLAY set (revision checks live in handlers).
READ_COMMANDS = frozenset(
    {name for name in OPERATIONS if name.startswith(("inspect-", "history-", "list-"))}
    | {"find-imported-nibs"}
    | _DESK_READS
)
