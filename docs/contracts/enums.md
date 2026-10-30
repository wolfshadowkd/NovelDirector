# 枚举清单

> 唯一来源：PostgreSQL 枚举（`docs/schema.sql` + `backend/app/db/contract_fixes.sql`）。
> Python 侧用 `Literal`/自由字符串校验，前端 `frontend/src/types.ts` 目前保留为 `string`；
> 新增枚举值必须先迁移、再补后端契约、最后补前端展示，不允许只改一层。

- 迁移 head：`0010`
- 公共 schema 表数：43 = 42 张设计表（含 `genres`/`platform_profiles`/`users` 种子表、
  `narrative_branches`）+ `alembic_version`
- 枚举总数：24（`choice_option_source` 是带 `CHECK` 的 `VARCHAR(20)`，不计入枚举数）
- 文档一致性由 `backend/tests/test_schema_doc_contract.py` 守着：
  `docs/schema.sql` 与迁移到 head 的真库逐表/逐列/逐类型/逐枚举比对

---

## 1. 状态与生命周期

| 枚举 | 值 | 使用位置 | 说明 |
|---|---|---|---|
| `chapter_status` | `outlined`, `directing`, `goal_reached`, `ready_to_render`, `rendered`, `reviewing`, `fixing`, `finalized`, `published`, `invalidated` | `chapters.status` | `goal_reached` 与 `ready_to_render` 是 v0.1 新增（迁移 0005 补入 `goal_reached`）；当前渲染门禁允许从 `directing` 直接渲染，`ready_to_render` 保留给后续异步渲染任务。`goal_reached` 由目标双达成写入，之后只能渲染/定稿/回滚。`invalidated` 只能由回滚写入。 |
| `project_status` | `planning`, `serializing`, `paused`, `finished`, `archived` | `projects.status` | 创建项目后进入 `serializing`；`archived_at` 为非空时对写接口不可见。 |
| `session_status` | `active`, `rendering`, `closed` | `director_sessions.status` | 选项确认并提交 Delta 后关闭。 |
| `turn_stage` | `options_generated`, `option_previewed`, `delta_validating`, `delta_confirmed`, `committed`, `rejected` | `director_turns.stage` | 一轮共创 = 一行 `director_turns`；`turn_no` 是生成批次（reroll 递增），`round_no` 是作者可见的推进轮次（只有 `committed`/`rejected` 才 +1，迁移 0009）。 |
| `render_job_status` | `queued`, `running`, `succeeded`, `failed`, `cancelled` | `render_jobs.status` | MVP 同步执行，任务从 `queued` 直接到 `succeeded`。 |
| `delta_status` | `proposed`, `previewed`, `confirmed`, `committed`, `rejected`, `superseded` | `state_deltas.status` | 只有 `committed` 进入当前态重放；`superseded` 保留在历史分支中。 |
| `delta_source` | `system_option`, `user_custom`, `system_auto`, `system_loop_reset`, `custom_input`, `review_fix`, `rollback` | `state_deltas.source` | 后三个由 v0.1 迁移新增。MVP 使用 `system_option` 与 `custom_input`。 |
| `goal_status` | `pending`, `active`, `achieved`, `failed`, `abandoned` | `goals.status` | 章节目标 `progress >= 100` 时自动进入 `achieved`。 |
| `thread_state` | `open`, `advancing`, `climax`, `closed`, `abandoned` | `plot_threads.state` | `closed`/`abandoned` 会被 `thread_open` 规则拒绝。 |
| `thread_type` | `main`, `sub`, `romance`, `mystery`, `growth` | `plot_threads.type` | 选项生成器取 `main` 作为主线。 |
| `foreshadow_state` | `planted`, `reinforced`, `misdirected`, `revealed`, `closed`, `abandoned` | `foreshadows.state` | Delta 只允许 `plant`/`reinforce`/`reveal`/`close` 四个动作。 |
| `character_status` | `alive`, `dead`, `missing`, `unknown` | `characters.status` | `character_alive` 规则只允许 `alive` 角色行动。 |

## 2. 角色、关系与目标

| 枚举 | 值 | 使用位置 |
|---|---|---|
| `character_role` | `protagonist`, `deuteragonist`, `antagonist`, `supporting`, `minor` | `characters.role`；导演选项按主角/对手取人 |
| `goal_level` | `book`, `volume`, `chapter`, `scene` | `goals.level`；MVP 自动汇总 chapter → volume/book |
| `retention_scope` | `global`, `persistent_across_loops`, `per_loop` | `character_knowledge.retention`、`truth_fragments.retention_scope` |
| `scene_outcome` | `win`, `lose`, `win_at_cost`, `revelation`, `draw` | `scenes.outcome` |

## 3. Delta、呈现与校审

| 枚举 | 值 | 使用位置 |
|---|---|---|
| `delta_item_entity` | `character`, `relationship`, `item_holding`, `knowledge`, `thread`, `foreshadow`, `timeline`, `truth_fragment`, `world`, `goal` | `delta_items.entity_type` |
| `item_action` | `gain`, `lose`, `use`, `destroy`, `transfer` | `delta_items.field` 的持有物动作；历史兼容用 |
| `presentation_requirement` | `must_enact`, `may_mention`, `offstage` | v0.1 新增；`delta_items.presentation_requirement` |
| `presentation_state` | `pending`, `assigned`, `offstage` | v0.1 新增；`delta_items.presentation_state` |
| `presentation_mode` | `enact`, `mention`, `consequence`, `offstage` | `beat_delta_items.mode`；MVP 只用 `enact`/`mention` |
| `option_type` | `advance_main`, `character_growth`, `conflict_escalation`, `foreshadow`, `relief_humor`, `reversal` | `choice_options.type`；PRD 15.6 一轮出 3 个：`advance_main`、`character_growth`、`conflict_escalation` |
| `review_dimension` | `hook`, `emotion_fit`, `pacing`, `payoff_density`, `ooc`, `water`, `pov`, `other` | `review_reports.dimensions` / `review_issues.dimension` |
| `issue_severity` | `low`, `medium`, `high` | `review_issues.severity` |
| `length_preset` | `compact`, `standard`, `rich` | `chapters.length_preset`（v1.3.2 FR-ONB-08）。**不是**枚举类型，是带 `CHECK` 的 `VARCHAR(10)`；取值只决定平台区间内的目标点，不改变硬校验区间 |
| `chapter_version_source` | `render`, `rerender`, `polish`, `rollback` | `chapter_versions.source`（v1.3.2 FR-REN-05）。`polish` = 作者直改（`render_params.source` 记 `manual_edit`）；`rollback` 目前保留未用（回滚只失效章节，不生成版本） |
| `choice_option_source` | `llm`, `rule_template`, `custom` | `choice_options.source`（迁移 0009）。`llm` = 模型生成；`rule_template` = 模型不可用时的规则兜底，前端必须显式标注；`custom` = 作者自定义输入经 DeltaExtractor 落成的选项。**不是**枚举类型，是带 `CHECK` 的 `VARCHAR(20)` |
| `analytics_event_type` | `round_started`, `option_shown`, `option_previewed`, `option_chosen`, `option_rerolled`, `round_committed`, `custom_input`, `chapter_finalized`, `rollback_executed`, `drift_hint_shown`, `drift_hint_ignored` | `analytics_events.event_type`。`round_started`/`round_committed` 标记一轮共创的起止，`option_previewed` 记试演（含 `latency_ms`）；后两个是 FR-DIR-14 偏航提示的留痕。与 `services/analytics.py::EVENT_TYPES` 保持一致 |

---

## 4. 命名与兼容

- 数据库枚举值使用 `snake_case`，API/JSON 原样返回，不做 camelCase 转换。
- `delta_source` 同时接受设计值与实现扩展值；`Literal` 定义在
  `backend/app/schemas/contracts.py::DeltaSource`。
- `EntityType` 的 `Literal` 与 `delta_item_entity` 一一对应；契约测试
  `backend/tests/test_contracts.py` 会对比数据库枚举与 Python 定义。
- `chapter_status` 的枚举顺序不代表状态机；合法迁移见
  `docs/contracts/chapter_state_machine.md`。
