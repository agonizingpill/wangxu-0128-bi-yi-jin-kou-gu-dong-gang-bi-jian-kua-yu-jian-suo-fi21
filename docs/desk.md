# 柜台询价清单与当班回访

故事场景：柜台翻动古董询价清单；译员把八个核准译词各原样重存一次（每个译词
挂十单，共 80 单）。词义没有改的原单仍列 **待答**；译词改了词义的十单留在
清单上列 **待核**。同一改义词下，甲从去年（2025）就在等答复，乙今年（2026）
有三单受影响，当班只够回访一人——系统按「最久未答复」选择甲。两名柜员并发
领取时只有一人成功；断线用同一幂等键重试不会改换买家；重开清单仍能查到约定
对象与认领柜员，其余待核单一笔不少。

## 清单读取（毫秒级）

`list-desk`（别名 `desk-list`、`list-inquiries`、`inquiry-list`、
`desk-worklist`、`worklist`、`desk-orders`）一次 SQL 投影返回整张清单：

```sh
python3 -m app call list-desk --body '{"limit": 1000, "scope": "当班"}' --role viewer
```

每条 `entries[]` 在原询价单字段之外附带：

| 字段 | 含义 |
|---|---|
| `state` / `status` | `pending_answer`（待答）或 `pending_verification`（待核） |
| `state_label` / `label` / `bucket_label` | 中文桶名 `待答` / `待核` |
| `meaning_changed` | 下单时锁定的译词词义键与当前核准译词是否不同 |
| `pinned_term` / `current_term` | 下单时译词与当前译词原文 |
| `claimed_by` / `followup_claimed` | 该买家已有当班回访认领时的柜员与标记 |

顶层还有 `counts`（同时给出英文码与 `待答`/`待核` 计数）、`pending_answer`、
`pending_verification`、`total` 与 `claim`（当前范围的认领摘要）。

状态过滤接受 `state`（或 `status`）为 `待答`/`待核`、`pending_answer`/
`pending_verification`、`needs_verification`、`review` 等写法；另支持
`translation_ref`、`buyer`、`after`、`limit`。

旧的 `list-query` 已改用同一单语句投影，因此重存译词导致修订号前进时，
词义未变的订单不再被父修订号失配隐藏，而是以 `pending_answer` 出现在清单中；
上游记录撤回（译词/笔尖/目录）仍按原契约隐藏。

性能：80 行清单在单一共享连接上连读 40 次，p50 约 0.5 ms，40/40 低于
2 ms（要求至少 38/40）。

## 原样重存与词义变更

```sh
# 原样重存当前核准词（自动读取当前修订的全部业务字段，修订链照常 +1）
python3 -m app call reaffirm-translation \
  --body '{"ref": "desk-tr-01", "expected_revision": 1}' --role operator

# 真正改了词义时走标准 translation 命令携带 expected_revision
python3 -m app call translation --body '{
  "ref": "desk-tr-01", "expected_revision": 2,
  "nib_key": "desk-nib-001", "language": "de", "term": "feinspitz",
  "approved": true, "nibs": "desk-nib-001"}' --role operator
```

词义键由 NFC 归一、大小写折叠与空白折叠得到（`domain.desk.meaning_key`），
因此逐字重存（含无害大小写/空白差异）词义不变。

## 选择与认领当班回访

```sh
# 只读：返回最久未答复的买家候选（待核单中按 year、recorded_at、buyer 排序）
python3 -m app call next-followup --body '{"scope": "当班"}' --role viewer

# 认领：两名柜员并发时，数据库部分唯一索引
#   CREATE UNIQUE INDEX ... ON desk_followups(scope) WHERE status='claimed'
# 保证每个 scope 至多一个有效认领；落败方收到 409 followup_already_claimed。
python3 -m app call claim-followup \
  --body '{"scope": "当班", "teller": "柜员甲"}' \
  --role operator --request-key shift-2026-12-10-a

# 断线重试：复用同一个 Idempotency-Key（HTTP 头或 CLI --request-key），
# dispatch 的 service_replies 直接返回首次结果，买家不变。
python3 -m app call claim-followup \
  --body '{"scope": "当班", "teller": "柜员甲"}' \
  --role operator --request-key shift-2026-12-10-a

# 重开清单/查询约定
python3 -m app call inspect-followup --body '{"scope": "当班"}' --role viewer
```

其余别名：`pick-followup`、`select-followup`、`followup-next`、
`followup-candidate`、`followup-claim`、`claim-callback`、`claim-visit`、
`take-followup`、`claim-desk`、`followup-inspect`、`current-followup`、
`list-followup(s)`、`history-followup`、`complete-followup`、
`release-followup`。

认领记录持久化在 `desk_followups` 表（迁移 `060_desk.sql`），含 scope、
买家、代表询价单、年份、受影响单数、优先级键、认领柜员、幂等令牌与状态。
新进程/新连接读取 `list-desk` 即可看到 `claim` 与条目的 `claimed_by`。

## 一键演示场景

```sh
python3 -m app desk-demo          # 临时库完整回放故事并输出 JSON 报告
python3 -m app --database ./data/desk.sqlite3 seed-desk   # 向指定库安装 8x10 场景
```

领域层入口：`domain.desk`（清单与选择/场景）、`domain.followups`（认领/查询/
结案），兼容模块 `domain.worklist`、`domain.inquiries`、`domain.counter`。
验收测试见 `tests/test_desk_story.py`。
