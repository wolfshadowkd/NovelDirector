# NovelDirector 系统架构（v0.1 实现快照）

> 状态：**已实现并运行**（2026-10-26）。依据 PRD v1.2.1、`docs/schema.sql`
> v1.2.1、M1 设计 v1.0。
> 本文描述**当前实现**与保留的目标形态；与 PRD 冲突处以
> `docs/review/PRD_SCHEMA_REVIEW.md` 的结论和 `DECISIONS.md` 为准。
> 代码位置：`backend/app`、`frontend/src`；未实现部分在文中显式标注。

---

## 1. 架构原则

1. **状态优先于文本**：正文是叙事状态的渲染产物；状态库是唯一事实源。
2. **单一写入口**：当前状态表只能由 StateService/Projector 写入；LLM 与 API 层不得直接改状态。
3. **日志是事实源，快照是缓存**：回滚与审计依赖 Delta 日志；快照损坏不能影响恢复正确性。
4. **确定性与概率分离**：合法性、版本、幂等、金额、引用完整性用代码/数据库保证；语义质量用 LLM + 量表判断。
5. **先闭环，后扩展**：M1 只做状态内核；M2 接 Director；M3 接渲染/校审。没有 Fake LLM 闭环前不接真实模型。
6. **契约先于实现**：`entity_type × field`、枚举、状态机、版本语义必须先冻结，再生成模型与 handler。

---

## 2. 系统上下文

```text
作者（浏览器）
   │ REST / WebSocket
   ▼
React + TypeScript 前端
   │
   ▼
FastAPI 应用（模块化单体）
   ├─ AuthGuard（dev/prod 切换）
   ├─ Project / Bible / Planning
   ├─ Director（M2）
   ├─ StateService（M1 核心）
   ├─ Presentation / Spec
   ├─ Render / Review（M3）
   └─ ModelGateway
        │
        ├─ PostgreSQL 16 + pgvector（权威状态）
        ├─ Redis（Celery broker / 短缓存）
        └─ Celery workers（M3 渲染、校审、快照）
```

**部署形态**：模块化单体。MVP 的渲染/校审在 FastAPI 进程内同步执行，
Redis/Celery 未启用；`render_jobs` 已按队列语义建模，后续可替换为独立
worker。V0 不引入微服务、事件总线或独立向量数据库。

**实现状态（v0.1）**

| 模块 | 状态 |
|---|---|
| Project / Bible / Planning | 已实现（固定 Demo fixture，单章） |
| StateService | 已实现（提交/投影/重放/回滚/对账） |
| Presentation | 已实现（MVP 自动分配到 Scene 末尾 Beat） |
| Director | 已实现（Fake，4 个确定性选项） |
| Render / Review | 已实现（同步 + Fake） |
| ModelGateway | Fake；真实供应商未接入 |
| WebSocket | 未实现（使用 REST） |
| Export | 未实现 |

---

## 3. 模块职责与数据所有权

| 模块 | 职责 | 权威数据 | 输入 | 输出 | 失败行为 |
|---|---|---|---|---|---|
| ProjectService | 项目创建/归档、所有权、平台/题材 | `projects`, `users` | 用户请求 | 项目 | 拒绝跨用户访问；归档不硬删 |
| ShelfService（`services/projects.py`） | 书架列表（筛选/排序/派生卡片字段）、重命名、状态流转、归档恢复、`setup_state`、继续写作定位 | `projects`, `chapters`, `foreshadows` | 用户请求 | 书架行 + resume 目标 | 非法状态迁移 409；归档书不可写 |
| BibleService | 世界圣经版本、确认、影响报告 | `world_bibles`, `world_bible_versions` | 冷启动草稿、作者编辑 | 圣经版本 | 未确认的圣经不能生成规划 |
| PlanningService | Goal 树、章纲、Scene/Beat、规划版本 | `plan_versions`, `goals`, `chapters`, `scenes`, `beats` | 圣经、作者确认 | 规划版本 + 结构行 | 规划失败保留上一版 |
| StateService | Delta 校验、提交、投影、快照、重放、回滚 | `state_deltas`, `delta_items`, 当前状态表 | DeltaDraft、expected version | CommitResult | 单事务全成/全败；冲突返回 409 |
| PresentationService | DeltaItem → Beat 的呈现分配、Spec 派生（`services/state/presentation.py`） | `beat_render_specs`, `beat_delta_items` | 已提交 Delta、当前 Beat 计划 | Spec + 分配 | 未分配则阻止章渲染 |
| DirectorService (M2) | 会话、轮次、选项、试演、自定义输入 | `director_sessions`, `director_turns`, `choice_options` | 当前状态、章节目标 | 3–4 个候选选项 | 生成失败不改变状态 |
| RenderService (M3) | 逐 Beat 渲染、任务恢复、正文版本 | `render_jobs`, `beat_render_runs`, `chapter_versions` | Spec、Fake/真实模型 | 正文版本 | 任务可重抢；不写状态 |
| ReviewService (M3) | 硬校验、文本检查、量表、问题单 | `review_reports`, `review_issues` | 正文版本、平台快照 | 报告/问题单 | 报告失败不自动定稿 |
| ModelGateway | 供应商路由、结构化输出、降级、记账 | `usage_records` | 节点请求 | 结构化/文本结果 | 重试/降级；记录失败 |
| ExportService | 定稿导出、留痕导出 | 建议新增 `exports` | 定稿版本 | txt/docx | 不改变状态 |

**边界规则**

- `PlanningService` 不写运行时状态；`StateService` 不改规划结构。
- `PresentationService` 只写 Spec/分配，不改状态表。
- `RenderService` 只读状态与 Spec，只写正文/任务。
- `ReviewService` 只读正文与平台配置，只写报告/问题。
- `ModelGateway` 不写业务表，只写 `usage_records`。

### 3.1 项目生命周期（PRD v1.3 §15.4）

`projects.status` 不是装饰字段，书架的状态徽标、可执行操作、工作台入口都由它决定：

```text
planning ──(向导完成)──▶ serializing ──▶ paused ──▶ serializing
    │                        │              │
    │                        └──▶ finished ◀┘
    └──────────── archived ◀──────────────┘   (任何状态 → 归档)
                     │
                     └──(恢复)──▶ 有规划 ? serializing : planning
```

- 迁移矩阵在 `services/projects.py::STATUS_TRANSITIONS`，非法迁移 409（带 `from`/`to`）。
- `archived` 只能经 `PATCH status=archived` 或 `POST /restore` 进入/离开；`get_project` 仍拒绝归档书，
  因此工作台不会被旧标签页写入。
- 归档只写 `archived_at`，不删任何行（v1.2.1 删除政策的界面落点）。
- `projects.setup_state` 只允许 `planning` 项目写；完成向导后清空，避免残留草稿被误读。

---

## 4. 核心数据流

```text
Project + Bible + Plan
        │
        ▼
ChoiceOption + ActionContract        (M2)
        │ 用户选择 / 自定义
        ▼
DeltaDraft
        │ StateService.commit_delta
        ▼
state_deltas + delta_items           (append-only)
        │ Projector（唯一写状态表）
        ▼
当前状态表（characters / knowledge / holdings / threads / foreshadows / timeline / world）
        │
        ├─ ChapterGoal 结构完成度
        └─ PresentationService
                │
                ▼
beat_render_specs + beat_delta_items
        │ RenderJob
        ▼
beat_render_runs → chapter_versions
        │ Review
        ▼
review_reports + review_issues
        │ 定稿
        ▼
state_snapshots + recap + export
```

**关键不变量**

1. 正文渲染不改变权威状态。
2. 正文版本回退与剧情状态回滚是两个独立操作。
3. 校审报告必须绑定具体正文版本；正文版本必须能追溯到状态版本。
4. 任务必须有持久化状态和幂等键。
5. 回滚不删除旧正文；旧版本 `is_current=false`，后续章节 `invalidated`。

---

## 5. 提交事务（已实现）

```text
BEGIN
  1. pg_advisory_xact_lock(hashtext(project_id))         -- 同项目串行
  2. 幂等检查 (project_id, idempotency_key) + payload hash
  3. 锁项目行；校验 expected_state_version == projects.state_version
  4. 章节/Scene 归属；finalized/published 拒绝写入
  5. 若来自选项：重新校验 ActionContract
  6. 结构校验：field dictionary → entity_id 归属 → from_value 补齐
  7. 规则校验：8 类确定性判定器
  8. 写 state_deltas + delta_items（committed）
  9. 投影：按 seq 应用 handler；CAS 断言失败 → STATE_DRIFT 并整体回滚
 10. projects.state_version += 1；回填 delta.state_version
 11. 章节 -> directing；目标进度汇总
 12. Spec 派生 + Beat 分配（must_enact/may_mention）
 13. 周期快照（state_version % snapshot_every_versions == 0）
COMMIT
```

**异常语义**：任一步失败整体回滚；Delta 不留 `proposed` 残行；重试安全靠
幂等键 + payload hash。

**与早期提案的差异**：呈现分配在提交事务内完成（MVP 自动分配），但
「每条 must_enact 恰一个 primary」的最终门禁仍在章渲染前重新执行，避免
后续重排/回滚导致的不一致。

---

## 6. 版本、分支与回滚（已实现）

### 6.1 版本

- `state_deltas.seq`：全局提交序号，跨项目单调递增，只用于稳定排序。
- `projects.state_version` / `state_deltas.state_version`：**项目 + 分支本地**
  逻辑版本；提交 +1，回滚时重置到目标版本。
- `narrative_branches`：`branch_no`、`parent_branch_id`、
  `fork_state_version`、`reason`；新项目为 `#1`，回滚 fork `max+1`。
- `state_snapshots`：`(project_id, branch_no, state_version)` 唯一，带
  schema version/checksum。
- `plan_versions`：独立规划版本；通过 `plan_version_id` 关联
  goals/chapters/scenes/beats/snapshots/chapter_versions。
- `chapter_versions.version`：章内递增；单章单 `is_current`。

### 6.2 分支与重放

```text
replay_current = replay_branch(current_branch, state_version)
replay_as_of(version, branch_no?) =
    校验 version ∈ [0, max(version|snapshot) on branch]
    → 取 ≤ version 的最新快照
    → 按 seq 应用 (snapshot_version, version] 的 Delta
```

- 回滚目标必须是**当前分支上已存在**的版本；跨分支 fork 未开放。
- 旧分支 Delta 标 `superseded`，但 `replay_as_of(..., branch_no)` 仍可读取。
- 重放默认包含 `superseded`，用于历史检查；当前分支不会看到旧分支数据。

### 6.3 回滚执行

```text
1. 校验目标版本；重放目标状态
2. 新建 narrative_branches 行（parent=当前分支，fork=target）
3. state_version > target 的 committed Delta 置 superseded，写 superseded_by
4. 受影响章节 invalidated；正文版本 is_current=false（保留行）
5. 失效由被回滚 Delta 派生的 beat_render_specs
6. projects 切到新分支，state_version=target
7. 写新分支 baseline 快照
8. 运行时状态表恢复为目标状态
9. 写 rollback_records（来源/目标分支、章节、Delta 数、原因）
```

> 早期 M1 用 `seq > target_version` 筛选，已改为按分支上的
> `state_version` 比较；实现见 `services/state/rollback.py`。

---

## 7. 呈现与渲染

### 7.1 呈现分配

- 每个 DeltaItem 有呈现要求：`must_enact | may_mention | offstage`。
- `offstage` 不进入 Spec，状态照常生效。
- `must_enact` 最终必须恰有一个 primary `enact`；允许在章渲染前仍为 pending。
- 分配完成门禁在章渲染前，不在 Delta 提交事务内。

### 7.2 Spec

MVP 的 `beat_render_specs.spec` 实际包含：

```json
{
  "beat_id": "",
  "chapter_id": "",
  "scene_id": "",
  "state_version": 1,
  "delta_id": "",
  "facts_to_present": [
    {
      "entity_type": "thread",
      "entity_id": "",
      "field": "progress",
      "from_value": 0.2,
      "to_value": 0.3,
      "reason": "",
      "presentation": "must_enact"
    }
  ]
}
```

spec 现已包含 `pov`、`location`、`emotion_turn{conflict,outcome}`、`actions`、
`dialogue_intents`、`facts_to_present`、`must_include`、`must_not_include`；
Fake 渲染器消费 `facts_to_present` 与 Beat/Scene 字段。

**Spec 按章累积**（ADR-012）：每次 commit 重算「该章当前分支所有 committed
Delta 的非 `offstage` 事实」，而不是只装本次 Delta 的事实；事实集合未变则不
产生新 `spec_version`。每个 Beat 都有当前 spec（空 spec 也带场景框架），
回滚后按目标版本重新派生。

Narrator **只读 Spec**，不读 Delta；这是防止 offstage/mention 被写实的关键。

### 7.3 渲染

- 一章一个 `render_jobs`；每个 Beat 一个 `beat_render_runs`。
- `beat_render_runs.chapter_version_id` 已实现；同一章版本内每个 Beat
  至多一个 current run。
- MVP 同步渲染，不跳过/重抢；断点续渲留待异步 worker。
- 组装 `chapter_versions` 后，才能进入校审。
- 重渲染只改正文，不改状态；单 Beat 重渲染同样产出新的 `chapter_versions`
  版本，并写 `usage_records`。
- 章节状态机含 `goal_reached`：目标双达成（`structural_completion ≥ 0.9` 且
  `must_happen` 全覆盖）后只允许渲染/定稿/回滚，Director 与 commit 返回 409。

---

## 8. LLM 边界与契约

| 节点 | 输入 | 输出 | 是否写库 | 校验 |
|---|---|---|---|---|
| Analyzer | 创意 | 结构化解析 | 否 | JSON Schema |
| MarketFit | 解析 + 对标白名单 | 卖点/对标 | 否 | 只能引用 `benchmark_works.id` |
| WorldBuilder | 解析 + 问答 | WorldBibleDraft | 否 | 硬规则必须映射到 8 类 |
| Planner | 圣经 + 目标 | Goal/章纲 | 否（由 PlanningService 落库） | Schema + 层级校验 |
| Director | 状态 + 目标 + 伏笔 | 3–4 个 ChoiceOption | 否 | ActionContract + 规则过滤 |
| Actor | 选项 | ≤120 字试演 | 否 | 文本契约 |
| DeltaExtractor | 自定义输入 | DeltaDraft | 否 | 结构/白名单/规则 |
| Narrator | BeatRenderSpec | 200–400 字 | 否 | 只呈现 Spec facts |
| Reviewer | 正文 + 量表 | 报告/问题 | 否（由 ReviewService 落库） | Schema + 阈值 |
| FixDirector | 单条 issue | 一句修改指令 | 否 | 文本契约 |
| RecapGen | 已公开信息 | ≤200 字提要 | 否 | 不得含未揭示事实 |

**统一要求**：模型、Prompt 模板/版本、参数、Token、成本、延迟、Schema 校验结果写入 `usage_records`；Prompt 不线上热改。

---

## 9. 安全与多租户

- 所有业务表带 `user_id`/`project_id` 归属；查询强制带项目授权。
- `AUTH_MODE=dev|prod`：dev 注入固定种子用户；prod 走真实登录；禁止业务代码绕过 AuthGuard。
- 关键实体使用组合外键；跨项目引用由数据库拒绝。
- 审计表 append-only；`projects/users` 只归档不硬删。
- 日志脱敏：不记录完整正文、密钥、手机号/邮箱。
- 导出必须带项目归属校验与留痕选项。

> P0-05 的跨项目缺口已通过迁移 0002 的归属列、复合外键与 0003/0004 的
> 触发器修正补齐；`tests/test_state_kernel.py` 覆盖跨项目实体拒绝。

---

## 10. 可观测性与成本

- 每次模型调用：`node/model/provider/request_id/prompt_template/prompt_version/input_tokens/output_tokens/cost_micros/latency_ms/schema_ok`。
  导演台相关的调用（`director` / `actor` / `delta_extract`）额外写 `round_no`，
  一「轮」共创内的多次调用（出选项 → 试演 → 抽取 Delta）因此能按轮汇总成本；
  轮次口径是 session 内自增，换会话重新从 1 开始。
  开书向导的四次调用（`analyze` / `market_fit` / `bible` / `plan`）记为
  `node="onboarding"`，且**必须在调用后显式 commit** —— 路由的 `get_session`
  不提交，未提交的写入会在会话关闭时回滚（这曾导致向导成本完全没入账）。
- 每个渲染任务：`render_jobs.status/attempt/last_error/locked_at`。
- 每个章版本：`state_version`、`render_params`、Beat 级 run。
- 指标事件：`analytics_events`（`round_started` / `option_shown` /
  `option_previewed` / `option_chosen` / `option_rerolled` / `round_committed` /
  `custom_input` / `chapter_finalized` / `rollback_executed` /
  `drift_hint_shown` / `drift_hint_ignored`），与业务同事务写入
  （`services/analytics.py`，ADR-013）。`round_started`/`round_committed` 标出
  一轮共创的起止，`option_previewed` 带 `latency_ms`，因此「一轮里试演了几次、
  各花了多久」可直接统计。后两个事件是 FR-DIR-14 偏航软提示的留痕：提示本身
  不拦截，但「提示过几次、被忽略几次」必须可统计（ADR-017）。
- 成本护栏：`MAX_RENDER_ROUNDS`（单 Beat 额外 take，默认 2）、
  `MAX_CHAPTER_RERENDERS`（单章重渲染轮次，默认 4）、
  `MAX_REROLLS_PER_CHAPTER`（默认 5，FR-DIR-06）、`MAX_REROLLS_PER_SCENE`（默认 2）；
  计数落在 `chapters/scenes.reroll_count`，挂章挂场不挂会话。超限返回 HTTP 409，
  业务码 `4001`（`RerollBudgetExhausted`），`details` 带 `scope/reroll_count/limit/remaining`，
  前端据此显示「本章还剩 N 次」而不是一句泛化的冲突。
- 错误响应统一为 `{"error": {code, message, details}}`（M1 §11）；
  请求体校验失败为 `VALIDATION_ERROR`。
- LLM 调用日志三写：内存环形缓冲（`MAX_LLM_BUFFER_SIZE=300`）、人类可读
  `logs/llm.log`、结构化 `logs/llm.jsonl`。`GET /api/logs/llm` **合并**
  缓冲区与 `llm.jsonl` 尾部并按 `id` 去重、保持写入顺序（不按秒级时间戳
  重排）：缓冲只是缓存，`uvicorn --reload` 每次改动都会重启 worker 清空内存，
  只读缓冲会让日志面板显示为空，而文件里其实有完整记录。
- 空输出不再伪装成成功：`provider=fake` 且调用方未传 `fallback_fn` 时，
  日志状态记为 `EMPTY` 并在 `error` 中说明原因（前端状态筛选同名列）。
  测试通过 `LOG_DIR` 指向临时目录，避免污染开发者的 `logs/`。

---

## 11. 非目标（V0）

- 微服务、事件溯源框架、独立向量数据库。
- 通用硬规则表达式 DSL。
- 真实计费/支付。
- 多用户协作/团队版。
- 每轮时间循环多分支正文。
- 自动全书生成。

---

## 12. 已决事项与遗留问题

D1–D6 的结论见 `docs/architecture/DECISIONS.md` 的「待决事项（v0.1 结论）」。
当前遗留项：

- D4 的 Scene/Beat 时间循环维度尚未建模，只有 `timeline_events.loop_iteration`。
- 真实 ModelGateway 的 JSON Schema、Prompt 版本、重试与成本控制未接入。
- Celery/Redis 异步渲染、断点续渲、故障注入未实现。
- 跨分支回滚、快照 checksum 降级、导出/发布未实现。
- 真实鉴权与多租户授权未实现（当前仅 dev 固定用户）。
