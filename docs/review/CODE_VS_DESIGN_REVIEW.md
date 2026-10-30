# 代码 vs 设计文档 复核报告（Review Only）

> 复核对象：`backend/app`、`frontend/src`
> 基准文档：`docs/PRD-AI商业网文共创平台.pdf`、`docs/M1-StateService接口与模块设计.pdf`、`docs/schema.sql`、`docs/architecture/*`、`docs/contracts/*`
> 复核方式：静态走查 + 运行验证（pytest / tsc / 迁移头）+ 6 个探针脚本打真实测试库验证状态内核不变量
> 本轮结论：**只出结论，未改动任何代码**

---

## 0. 运行基线（实测，非文档转述）

| 项 | 文档声称 | 实测 | 结论 |
|---|---|---|---|
| 后端测试 | `22 passed`（IMPLEMENTATION_PLAN.md:275） | **27 passed** | 文档滞后，非缺陷 |
| Alembic head | `0004` | `0001–0004`，head=`0004` | 一致 |
| 前端类型检查 | — | `tsc -b` exit 0 | 通过 |
| 状态对账 | 「回滚后重放对账为空」 | **简单 delta 场景为空；物品数量 / 目标状态 / 回滚越界场景均非空** | **不成立** |

结论先行：**功能面（API、页面、引导、导出、日志）完成度高；内核面（state 为唯一真相、重放 = 投影、回滚可恢复）存在 4 个 P0 级裂缝，当前不可判定为"已完全实现"。**

---

## 1. 总体判定

| 维度 | 文档要求 | 实现 | 判定 |
|---|---|---|---|
| 单一写路径（仅 StateService 写运行时表） | 强制 | 已遵守，`projector.py` 是唯一写入点 | ✅ |
| Delta 事件溯源 + 快照缓存 | 强制 | `state_deltas`/`delta_items` + `state_snapshots`（periodic/rollback/v0） | ✅ |
| 字段字典 / 10 类实体白名单 | 强制 | `field_dictionary.py` + `validate_shape` | ✅（有双份真相问题，见 P2-7） |
| CAS（`from_value`）+ 漂移 500 | 强制 | `StateDrift`，整事务回滚 | ✅ |
| 幂等键 + payload_hash | 强制 | `(project_id, idempotency_key)`，不匹配 409 | ✅ |
| 项目级写串行化 | 强制 | `pg_advisory_xact_lock` | ✅ |
| 回合级乐观锁 | 强制 | 服务端实现，**前端从不发送 `expected_state_version`** | ⚠️ 半实现 |
| 分支 / 回滚 = fork 新分支 | 强制 | 已实现 fork + supersede + 失效章节 | ⚠️ **边界未校验，见 P0-1** |
| 重放 `replay_current` / `replay_as_of` | 必须与投影一致 | 已实现，**3 处派生规则不一致** | ❌ 见 P0-2/P0-3 |
| 呈现三态 + 渲染门禁 | 强制 | `must_enact/may_mention/offstage` + `_render_gate` | ✅ 门禁对；**Spec 派生错，见 P1-1** |
| 章节状态机 | 7 态 + `goal_reached` | 6 态 + `published`，**无 `goal_reached`** | ❌ 见 P1-3 |
| 8 条硬规则 | 强制 | 6 条实装（缺 `character_knows` 强校验、`timeline_order` 仅 delta 内） | ⚠️ |
| 模型网关 + 计量 + 日志 | 强制 | 已实现 | ⚠️ `rerender_beat` 旁路，见 P1-5 |
| 引导 → 可玩 | 必须能进入 Director | 引导产物**无 chapter goal、无 spec、选项硬编码** | ❌ 见 P1-2 |
| 观测指标 `analytics_events` | PRD 1.5 度量基础 | 表存在，**全库零写入** | ❌ 见 P2-3 |

---

## 2. 已确认实现且与文档一致的部分

- **提交事务顺序**与 M1 §5 step 1–13 完全对齐：advisory lock → 幂等 → 项目行锁 + 版本校验 → 章节/场景校验 → 选项契约复验 → 字段字典/归属/自动 `from_value` → 规则校验 → 写 delta + items → 逐项 CAS 投影 → 版本自增 → 章节转 `directing` → 选项置选中 + 会话关闭 → 呈现分配 → 目标汇总 → 周期快照（`service.py:520-660`）。
- **投影器**每实体独立 CAS 写处理器，`power_state`/`secrets` JSON 合并、知识 upsert、伏笔状态映射、`truth_fragment` 等级单调、时间线插入、`plugin_state` 合并（`projector.py`）。
- **回滚语义**：fork `max(branch_no)+1`、标记 `superseded`、章节 `invalidated`、旧正文 `is_current=false`、`restore_runtime_state`、写回滚快照 + `rollback_records`（`rollback.py:96-302`）。
- **渲染/校审/定稿**：job + `chapter_versions` + 逐 Beat 调用 + `beat_render_runs` + `usage_records` + 幂等复用（`render.py:73-380`）。
- **前端**：Director 台、手稿台（版本切换/校审/定稿/重渲染）、状态面板（含 reconcile 按钮与差异展示）、回滚面板（预览 + 执行 + 失效章节提示）、引导向导、伏笔看板、导出、模型配置、日志查看器。`tsc -b` 通过。
- **错误码体系**：`NOT_FOUND/FORBIDDEN/CONFLICT/VERSION_CONFLICT/IDEMPOTENCY_MISMATCH/HARD_VALIDATION_FAILED/RULE_VIOLATION/STATE_DRIFT` 齐全（`core/errors.py`）。

---

## 3. P0 —— 破坏核心不变量，必须修

### P0-1 回滚可越过分支 fork 点，导致运行时状态被整体清空

**位置**：`backend/app/services/state/rollback.py:107`、`backend/app/services/state/replay.py:36-54`

`execute_rollback` 只校验 `0 <= target < current`，**不校验 target 是否真实存在于当前分支**。分支 #2 的 `fork_state_version=1`、`state_version=2`，回滚到 `0` 被接受；`replay_branch` 找不到 `state_version <= 0` 的快照，走 `state = empty_state(project_id)`（replay.py:52-54）**静默降级为空状态**，随后 `restore_runtime_state` 清空 knowledge/timeline、把角色/线索/世界置空。

**探针结果**：`reconcile` 报 characters、relationships、holdings、threads、foreshadows、truth_fragments、world、goal_progress 全部 diff。

**违反**：M1「回滚目标必须是当前分支上已存在的版本」+「回滚后重放对账为空」。

**建议**：
1. `preview_rollback` 与 `execute_rollback` 双处校验 `target >= branch.fork_state_version`，且该分支存在 `snapshot.state_version <= target` 或 delta 覆盖 `(fork, target]`；
2. `replay_branch` 在 `base_version == 0 && branch.fork_state_version > 0` 时抛 `HardValidationFailed`/`STATE_DRIFT`，**禁止**静默 `empty_state`；
3. 补回归测试：`rollback to fork-1 → 422`、`rollback to fork → reconcile 空`。

### P0-2 物品数量：投影与纯函数重放的缺省值不一致，对账永不为空

**位置**：`backend/app/services/state/projector.py:151` vs `backend/app/services/state/state_view.py:271`

```python
# projector.py:151
qty = int(payload.get("quantity", 1))                      # 缺省 1
# state_view.py:271
qty = int(payload.get("quantity", row.get("quantity", 1)))  # 缺省 = 当前数量
```

`use` 且 `to_value={}` 时：DB 走 3−1=2，重放走 3−3=0。

**探针结果**：`reconcile` 报 `holdings.quantity` diff。

**建议**：契约层强制 `use/lose/destroy/gain` 必填 `quantity`（`DeltaItemIn` 校验），投影与重放共用同一个 `_qty_delta(payload)` 纯函数，缺失即 `HARD_VALIDATION_FAILED`；同时统一 `transfer` 语义（projector 不改 quantity、state_view 只改 holder，需一致）。

### P0-3 目标 `status` 投影与重放分叉

**位置**：`projector.py` goal 处理器、`service.py:164-179`、`state_view.apply_item_pure`

DB 路径：`progress=100` 时置 `achieved` 且**不回退**；纯重放路径直接赋值 `progress`，`status` 由派生规则算得 `active`。

**探针结果**：提交 `progress 100 → 40` 后，`reconcile` 报 3 条 `goal_progress.status` diff；另外 `structural_completion` 由 DB 路径写、纯重放不写。

**建议**：抽出 `derive_goal_status(progress, must_happen, ...)` 单一实现，projector 与 `apply_item_pure` 共用；明确定义进度回退时 status 是否回退（二选一，写进 `contracts/enums.md`）。

### P0-4 `review_chapter` 边遍历边 append → 死循环 / 无限重复插入

**位置**：`backend/app/services/render.py:581-600`

```python
for issue in issues:          # 581
    row = await fetch_one(... INSERT INTO review_issues ... RETURNING *)
    issues.append(row)        # 600  ← 迭代中扩容，迭代器永不结束
```

每轮追加一个 DB 行（含 `dimension/severity/evidence/fix_instruction` 键），循环永不退出。

**为何测试没暴露**：`fake_llm.review_scores` 返回 `water=68`、`hook=7.2`，`if dims["water"] < 60` / `hook < 7` 均不成立，`issues` 为空，循环体不执行。真实模型一旦给出 `water<60` 或 `hook<7`，即触发。

**建议**：`for issue in list(issues)` 或先插入后 `issues.extend(rows)`；并把「待插结构」与「DB 行」分成两个变量，避免同名混用。

---

## 4. P1 —— 功能语义与文档冲突

### P1-1 `beat_render_specs` 不累积，且所有 `must_enact` 挤到同一个 Beat

**位置**：`backend/app/services/state/service.py:220-350`（选 Beat：243-258；旧 spec 置非当前：281-285；只装本 delta 事实：287-324）

每次 commit 都为同一 Beat **新建一个只含本次 delta 事实的 spec**，并把旧 spec `is_current=false`。

**探针结果**：连续 3 次 commit 后，`spec_version=3` 的 `facts_to_present` 只剩最后一个 delta 的 `current_goal`，前两次的必须呈现事实全部消失；`beat_delta_items` 累积到 3 行。

**后果**：渲染只看到最后一条事实，前面的 `must_enact` 实际上没有被写出来，而 `_render_gate` 仍判通过（它只数 `beat_delta_items.is_primary`，不看 spec 内容）。

**违反**：schema 注释「BeatRenderSpec：当前 Beat 到底写什么（渲染的唯一输入契约）」+ PRD FR-DIR-12「从 Delta 明细派生」。

**建议**：spec 改为**按章聚合**——每次 commit 重算「该章所有 committed delta 的 must_enact/may_mention」生成 `spec_version+1`；分配支持按 item 指定 beat，而非统一塞最后一个 Beat。另：spec 结构缺 `actions / dialogue_intents / emotion_turn / must_include / must_not_include / pov / location`（DDL 注释已定义，实现只写 `facts_to_present`）。

### P1-2 引导产出的项目无法被 Director 正常驱动（"引导完不能玩"）

**位置**：`backend/app/services/onboarding.py:798-876`、`backend/app/services/director.py:91-260`

- 引导只建 **volume goal**，章节 `INSERT` 不含 `goal_id`（onboarding.py:856-875），`chapters.word_count/state_version_before/after` 全 0；
- `_recompute_goals` 因 `chapter.goal_id` 为空直接 `return None, False`（service.py:151-153）→ **目标永不推进、`structural_completion` 永远拿不到**；
- `_option_specs` 硬编码 demo 文案与实体（林昭 / 苏晚 / 陈默 / 老周、`story_time_sort=5000`、固定 thread/foreshadow id），对引导生成的书只拼出 2 个选项且引用不存在的实体。

**探针结果**：`option count: 2`，`structural None`，`chapter goal_id: None`；选中即 commit 失败。

**建议**：
1. 引导补 chapter / volume / book 三级 goal 并回填 `chapters.goal_id`；
2. `_option_specs` 改为基于 StateView + ActionContract 生成（规则模板或模型产出），demo 内容下沉到 fake fixture；
3. 引导完成时把 `projects.status` 从 `planning` 推到 `serializing`（demo 的 `create_project` 已这么做，onboarding.py:684 没有）。

### P1-3 章节状态机缺 `goal_reached`；目标达成后仍接受新 commit

**位置**：`service.py:599-614`、`schema_v1_2_1.sql:33`

`commit_delta` 无条件把章节置 `directing`，不看目标是否达成；`chapter_status` 枚举里也没有 `goal_reached`（M1 §5 step 11 明确要求 `goals.progress >= 100 → chapters.status = goal_reached`）。

**探针结果**：目标 100% 后章节仍 `directing`，第二次 commit 依然被接受（返回 version 2）。

**建议**：枚举补 `goal_reached`（迁移）；`_recompute_goals` 返回 `reached=True` 时置该状态；commit 前置校验 status 不在 `{goal_reached, finalized, invalidated}`。

### P1-4 `structural_completion` 只按 `progress/100`，缺 PRD 双达成

**位置**：`service.py:183`

PRD / M1 要求「结构性 0.7 + 情绪 0.2 + 伏笔 0.1」的加权达成度与 `completion_detail`，实现只有单一比例，且 `must_happen` 项是否被 enact 完全不参与计算。

**建议**：实现 `completion_detail` 分项计算；`must_happen` 未全部 enact 时不得置 `achieved`。

### P1-5 `rerender_beat` 绕过版本、计量与门禁

**位置**：`backend/app/services/render.py:781-930`

- 不调用 `_render_gate`，不校验章节 `finalized/invalidated`；
- `chat_completion` 未传 `session/project_id/user_id`（:854）→ **不写 `usage_records`**，日志无项目归属；
- 翻转全章 `beat_render_runs.is_current`（:886-887），但**不新建 `chapter_version`、不更新 `state_version`**，`_rebuild_chapter_content` 只改当前版本行内容。

**后果**：定稿章节可被静默改写；「每次渲染都保留版本」被破坏；重渲染成本不可见。

**建议**：重渲染产出新 `chapter_version`（或在 `beat_render_runs` 上记录 `chapter_version_id` 并重建版本），补 usage 记录，补状态门禁。

### P1-6 伏笔统计枚举值与 schema 枚举不匹配 → 统计恒为 0

**位置**：`backend/app/services/foreshadow.py:68,70,77`

代码比较 `resolved` / `partially_revealed` / `broken`，schema 枚举是 `planted/reinforced/misdirected/revealed/closed/abandoned`。

**后果**：`resolved_count`、`partial_count` 恒为 0；逾期判定把 `revealed` 当"未解决"，已揭示伏笔长期报逾期；`alert_level` 只读不写（schema 有列、无写入路径）。

**建议**：`resolved = {revealed, closed}`，逾期集合 = `{planted, reinforced, misdirected}`；补 `alert_level` 写入。

### P1-7 `RuleViolation` 从不抛出 + 违规归属错误

**位置**：`backend/app/services/state/rules.py:97-123`、`core/errors.py:48`

`target_entities` 不存在、`rule_refs` 未知类型，都被记成 `rule: "character_alive"`（语义完全错位）；`RuleViolation` 类定义了但**全仓库零处 raise**，实际走 `HardValidationFailed`。

**后果**：M1 §11 的 `RULE_VIOLATION 422` 语义未落地；前端/调用方无法按 rule 分流。

**建议**：新增 `entity_ref` / `contract` 两个 rule 标识；`validate_action_contract` 抛 `RuleViolation`；违规项带 `entity_type/entity_id/field` 精确定位。

---

## 5. P2 —— 一致性 / 可维护性 / 观测

| # | 问题 | 位置 | 影响 |
|---|---|---|---|
| P2-1 | 错误响应为 `{"detail": {code,message,details}}`，M1 约定 `{data}`/`{error:{...}}` | `core/errors.py:58-61` | 契约不一致；改动需前后端同步（`errorText` 已按 detail 解析） |
| P2-2 | 重 roll 预算/成本熔断未实现：`max_render_rounds` 未使用、`chapters/scenes.reroll_count` 从不写、PRD「>4 次重渲染熔断」无实现 | `core/config.py:29`、schema:386/412 | PRD 成本护栏缺失 |
| P2-3 | `analytics_events` 零写入 | 仅 DDL（schema:781） | PRD 1.5 留存/采纳率/重roll率无法度量 |
| P2-4 | `validate_action_contract` 逐 actor/knowledge/thread/target 单独 fetch（N+1） | `rules.py:30-125` | M1 §7 要求批量预载；章节内多 actor 时明显变慢 |
| P2-5 | `director._option_specs` 硬编码中文 demo 文案 | `director.py:91-260` | 与 P1-2 同源 |
| P2-6 | `create_project` 固定 `tags=["冷峻","悬疑","时间循环"]`，`genre_plugin` 仅支持 apocalypse | `projects.py:245` | 任意项目元数据失真 |
| P2-7 | 实体表双份真相：`service._owned_entity` / `ENTITY_LOOKUP` vs `field_dictionary.ENTITY_TABLE` | `service.py`、`field_dictionary.py` | 加实体时易漏改 |
| P2-8 | `replay_branch` 默认 `include_superseded=True`，`replay_current` 复用同函数 | `replay.py:28,56` | 当前分支会重放同分支已 superseded 的 delta，与 versioning.md「当前分支只见 fork 后事实」表述需对齐（改实现或改文档） |
| P2-9 | 前端 `render` 按钮只按 `finalized` 禁用，`invalidated` 仍可点；`rerender` 完全不看章节状态 | `Manuscript.tsx:212,307` | 失效章节可触发渲染（后端门禁会拦一部分，但状态语义不对） |
| P2-10 | 前端从不发送 `expected_state_version` | 全仓库无命中 | 乐观锁退化为「会话基准版本」，陈旧会话仍能提交 |
| P2-11 | 分支历史 / `replay_as_of` 无独立浏览入口 | 仅回滚面板 | M1 的「历史可检视」只在 API 层成立 |
| P2-12 | 文档漂移：`22 passed` 实为 27；`chapter_status` 文档含 `goal_reached`/`ready_to_render`，schema 无 | `IMPLEMENTATION_PLAN.md:275`、schema:33 | 维护者误导 |
| P2-13 | `chapter_versions` 无 `branch_no`，回滚按 `state_version > target` 全量失效 | `rollback.py:57-61,169-196` | **不是 bug**（与「不支持跨分支并存正文」的已声明偏差一致），但需在文档中写明该限制 |

---

## 6. 属于「已声明偏差」、不计为缺陷的项

`docs/architecture/DECISIONS.md` 已显式记录，实现与之一致，只需保持文档同步：

- 同步渲染（无 Celery/Redis）、fake LLM 兜底；
- `goal_progress` 放进 StateView（非独立表投影）；
- `ready_to_render` 未启用；
- 无快照 checksum 降级 / `SNAPSHOT_CORRUPT`；
- 不支持跨分支 fork 与跨分支正文并存；
- 无 WebSocket、无真实鉴权（`auth_mode` 仅 dev）。

---

## 7. 建议修复顺序

**批次 A（P0，先止血，建议 1–2 天）**
1. P0-4 review 死循环（改 2 行 + 加用例）
2. P0-1 回滚 fork 边界 + `replay_branch` 禁止静默空态
3. P0-2 数量缺省统一 + 契约必填
4. P0-3 目标状态派生单点化

**批次 B（P1 内核，3–5 天）**
5. P1-1 spec 按章聚合 + 按 item 分配
6. P1-3 `goal_reached` 枚举与门禁
7. P1-4 双达成 + `completion_detail`
8. P1-6 伏笔枚举对齐

**批次 C（P1 产品可用性）**
9. P1-2 引导补 goal + 选项去硬编码（决定"引导完能不能玩"）
10. P1-5 rerender 走版本化 + 补 usage
11. P1-7 `RuleViolation` 落地

**批次 D（P2 观测与一致性）**
12. P2-3 analytics 埋点、P2-2 预算熔断、P2-4 批量预载、P2-1 错误封装统一、P2-7 实体表单点化

---

## 8. 建议补的回归测试（当前 27 个用例未覆盖）

1. `test_rollback_rejects_target_before_fork` —— 越过 fork 点必须 422
2. `test_rollback_to_fork_reconcile_empty` —— 回滚到 fork 后 `diffs == []`
3. `test_item_use_quantity_reconcile` —— `use` 后 `reconcile` 空
4. `test_goal_progress_rollback_reconcile` —— 100→40 后 `reconcile` 空
5. `test_review_issues_terminates` —— 构造 `water<60`，断言插入行数 == 期望数（防死循环）
6. `test_spec_accumulates_across_deltas` —— 两次 commit 后 `facts_to_present` 含前一次事实
7. `test_goal_reached_blocks_commit` —— 目标达成后 commit 422
8. `test_onboarding_project_can_run_director` —— 引导项目能产出 ≥3 个契约合法的选项并成功 commit
9. `test_rerender_creates_new_chapter_version` —— 重渲染后版本数 +1 且 usage 有记录

---

## 9. 一句话总结

**骨架和"面子"都做完了：状态机、回滚分支、渲染校审定稿、引导、导出、日志、前端八个面板一应俱全，测试也全绿。但"里子"有三处裂缝——回滚能越过分支起点把世界清空、物品数量和目标状态在投影与重放之间算法不一致、渲染规格不累积导致必须呈现的事实在后续 delta 后丢失——再加一个只在真实模型下才会炸的 review 死循环。这四条修完，"state 是唯一真相"才算真正成立；再补上引导项目的 goal 链路，产品才从"demo 能跑"变成"任意新书能玩"。**

---

## 10. 修复状态（2026-10-26）

批次 A–D 已按第 7 节顺序落地，`backend` 测试 58 passed、前端 `npm run build` 通过、
Alembic head `0006`。

| 编号 | 状态 | 落地位置 |
|---|---|---|
| P0-1 | 已修复 | `state/rollback.py`（fork 下界）、`state/replay.py`（禁止静默空态） |
| P0-2 | 已修复 | `state/state_view.py::quantity_delta`，投影与重放共用 |
| P0-3 | 已修复 | `structural_for` / `goal_status_for` 单点化，`normalize_state` 剔除 plan 派生字段 |
| P0-4 | 已修复 | `render.review_chapter` 先收集再插入 |
| P1-1 | 已修复 | 新增 `state/presentation.py`，Spec 按章累积、每个 Beat 都有 spec |
| P1-2 | 已修复 | 引导补三级 goal + `chapters.goal_id` + `serializing`；`_option_specs` 全状态驱动 |
| P1-3 | 已修复 | 迁移 0005 加 `goal_reached`，commit/Director 门禁 |
| P1-4 | 已修复 | PRD 7.4 加权达成度 + `goals.completion_detail` |
| P1-5 | 已修复 | `rerender_beat` 门禁 + 新章版本 + `usage_records` |
| P1-6 | 已修复 | 伏笔统计改用真实枚举，补 `alert_level` |
| P1-7 | 已修复 | `RuleViolation` 抛出，`entity_ref` / `contract` 标识 |
| P2-1 | 已修复 | `{"error": {code, message, details}}` + 前端兼容读取 |
| P2-2 | 已修复 | 四个预算参数 + `reroll_count` 累加 + 409 熔断 |
| P2-3 | 已修复 | `services/analytics.py`，六类事件同事务写入 |
| P2-4 | 已修复 | `validate_action_contract` 批量预载 |
| P2-5 | 已修复 | 随 P1-2 一并消除硬编码 |
| P2-6 | 已修复 | `genre_tags` / `genre_plugin` 取自 `genres` 分类表 |
| P2-7 | 已修复 | `field_dictionary.ENTITY_TABLE` 单一真相 |
| P2-8 | 待定 | 需产品决策：改实现（当前分支只看 fork 后）或改文档表述 |
| P2-9 | 已修复 | 前端 `invalidated` 统一按 `immutable` 禁用 |
| P2-10 | 已修复 | 前端发送 `expected_state_version`，漂移时禁用提交并提示 |
| P2-11 | 未做 | 分支历史/`replay_as_of` 仍只有 API，无独立浏览入口 |
| P2-12 | 已修复 | 文档同步（测试数、迁移 head、`goal_reached`、新模块） |
| P2-13 | 已记录 | `DECISIONS.md` 偏离项 5「回滚只支持当前分支上的目标版本」 |

新增回归用例：`tests/test_state_integrity.py`（14 例）、`tests/test_observability.py`（9 例）、
`tests/test_llm_log_viewer.py`（8 例，日志面板跨进程重启可读 + `EMPTY` 空输出）。
