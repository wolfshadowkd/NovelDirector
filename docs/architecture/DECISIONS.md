# 架构决策记录（ADR）

> 状态：**已实施（v0.1 MVP，2026-10-26）**。本文件记录基于 v1.2.1 文档的取舍与待决事项。
> 状态取值：`accepted`（沿用 PRD 已定稿或已实现）、`proposed`（建议，未获确认）、`pending`（仍需产品/架构决策）、`superseded`。
> 实现偏离统一记录在文末「实现结果与偏离」；历史理由不直接改写。
> 运行环境：Python 3.12、PostgreSQL 16.15 + pgvector 0.8.0、Redis 未安装（MVP 同步渲染）。

---

## ADR-001 技术栈：Python 3.12 + FastAPI + Pydantic v2 + SQLAlchemy 2.0 + Alembic + Celery/Redis + PostgreSQL 16 + React/TS

- **状态**：accepted（PRD 6.1.1 定稿）
- **背景**：LLM 节点全部使用 JSON Schema；需要中文 NLP、向量、各家模型 SDK；耗时任务需独立队列。
- **决定**：沿用 PRD 选型，不切换。模块化单体 + 独立 worker。
- **后果**：
  - Pydantic 同时充当 API 校验、LLM 结构化输出校验、领域契约。
  - SQLAlchemy 模型必须与 DDL 枚举保持一致；需要契约测试防漂移。
  - 本机已补齐 Python 3.12.15、PostgreSQL 16.15、pgvector 0.8.0；Redis/Celery 仍未安装。
- **实现注记**：MVP 没有引入 Celery worker；渲染、校审在 FastAPI 请求内同步执行。
  `render_jobs` 仍按队列语义建模，后续可无痛替换为独立 worker。
- **备选**：NestJS 全栈（仅当团队无 Python 能力时；本仓库不采用）。

---

## ADR-002 状态优先于文本

- **状态**：accepted（PRD 核心原则）
- **决定**：正文是叙事状态的渲染结果；改剧情先改状态再重渲染。
- **后果**：
  - 所有正文必须能追溯到 `state_version` 与 `BeatRenderSpec`。
  - 正文编辑不得反向修改权威状态；如需改剧情，走新的 Delta。

---

## ADR-003 Delta 日志是事实源，快照是缓存

- **状态**：accepted（PRD FR-ST-01/5.6；D1 已落地）
- **决定**：已提交 Delta 日志是恢复与审计的事实源；`state_snapshots` 只加速。
- **后果**：
  - `state_deltas`/`delta_items` append-only；快照损坏可全量重放。
  - 被回滚的 Delta 标记为 `superseded`，不删除；`replay_as_of` 显式按分支
    读取历史，历史版本仍可检查。
- **实现注记**：`replay_branch` 默认 `include_superseded=true`；当前分支重放
  只取新分支数据。详见 `docs/contracts/versioning.md`。
- **相关评审**：P0-01。

---

## ADR-004 规划工件与运行时状态分离

- **状态**：accepted（D2 已落地，MVP 有一处受控偏离）
- **背景**：PRD 引入 `plan_versions`，但 `goals/chapters/scenes/beats` 没有 `plan_version_id`；M1 的 `StateView` 又包含 `goal_progress`。
- **决定**：
  - 规划工件由 `plan_versions` 独立版本化，不进入 Delta 日志。
  - baseline 记录 `plan_version_id`；replan 生成新 plan version，旧 Scene/Beat 标记 superseded。
  - `goals/chapters/scenes/beats/state_snapshots/chapter_versions` 增加
    `plan_version_id` 血缘。
- **实现偏离**：MVP 的 `StateView` 仍包含只读的 `goal_progress` 数组。
  理由是章节/卷/书目标进度是状态推进的直接结果，导演台与回滚预览需要
  同一份视图；规划标题、Scene/Beat 结构仍不进入 `StateView`。
  后续若拆出 PlanningService，可把 `goal_progress` 移到独立端点。
- **后果**：`reconcile` 分为「运行时表 + goal 汇总」与「规划表」两段；
  `ensure_baseline` 在创建项目时写入 `plan_version_id`。
- **相关评审**：P0-03。

---

## ADR-005 有限硬规则包，不做通用 DSL

- **状态**：accepted（PRD 7.7）
- **决定**：MVP 只支持 8 类规则：`character_alive`、`character_knows`、`thread_open`、`item_available`、`timeline_order`、`ability_ceiling`、`resource_conservation`、`foreshadow_window`。
- **约束**：每条 hard 规则必须映射到 `rule_type + params`；映射不了则降为软设定，不得标 hard。
- **后果**：
  - 规则在 `backend/app/services/state/rules.py` 中以独立判定器实现；MVP
    实际覆盖 `character_alive`、`character_knows`、`thread_open`、
    `item_available`、`timeline_order`、`ability_ceiling`、
    `resource_conservation`、`foreshadow_window`。
  - `action_contract.rule_refs` 只允许上述 8 类；未知类型在选项生成阶段被
    硬过滤。
  - `world_bibles.rules` 仍保存自然语言硬设定，但 Delta 校验不解析自然语言。
- **相关评审**：P1-01。

---

## ADR-006 同项目咨询锁 + 轮次级乐观锁 + 幂等键

- **状态**：accepted（MVP 已实现）
- **决定**：
  - `pg_advisory_xact_lock(hashtext(project_id))` 串行化同项目写。
  - `director_turns.expected_state_version` 做轮次级乐观锁。
  - `(project_id, idempotency_key)` 做提交幂等。
- **实现注记**：
  - `commit_delta` 先查幂等键，再锁项目行；同键同 payload 返回首次结果，
    同键不同 payload 返回 409。
  - `expected_state_version` 由导演 `select/custom` 透传；手工 `/deltas`
    可选。
  - 测试覆盖同键重复提交与版本冲突（`tests/test_state_kernel.py`）。
- **理由**：状态正确性优先；V0 单项目并发低，串行化换确定性。
- **后果**：
  - 同项目吞吐受限；尚未做 500ms 基准测试。
  - 异键并发基于同一版本会冲突，测试计划不期望「全落」。
- **相关评审**：P1-05。

---

## ADR-007 呈现分配延迟到章渲染前

- **状态**：accepted（D5 已落地）
- **背景**：PRD 要求每条 DeltaItem 有且仅有一个 enact 主呈现，但 `offstage` 不进入 Spec，主呈现 Beat 可以晚于状态生效。
- **决定**：
  - Delta 提交时只记录呈现要求（must_enact/may_mention/offstage）。
  - 提交事务内做 MVP 自动分配：`must_enact`/`may_mention` 落到该章
    Scene 的最后一个 Beat（无 Scene 时落到第一个 Beat），并派生
    `beat_render_specs`。
  - 章渲染前重新校验：当前分支所有 `must_enact` 恰有一个 primary enact；
    `offstage` 不进入 Spec。
- **后果**：
  - M1 步骤 9 的「本事务内恰一个」被拆成「提交内分配 + 渲染前门禁」。
  - 未来接入导演重排时，可把自动分配替换为人工/模型分配，门禁不变。
- **相关评审**：P0-04。

---

## ADR-008 回滚采用分支谱系，不用「删除/覆盖」

- **状态**：accepted（D1 已落地）
- **背景**：当前 `projects.current_branch` + `state_deltas.branch_no` 没有谱系表；重放忽略分支；`seq > target` 比较错误。
- **决定**：
  - 新增 `narrative_branches`；回滚目标必须是当前分支上存在的版本。
  - superseded 只影响当前态，不删除历史可重放性。
  - `replay_to` 拆成 `replay_current` / `replay_as_of`。
- **实现注记**：
  - 回滚 fork 新分支，重置 `projects.state_version`；旧 Delta 标
    `superseded`，旧正文版本置非当前，受影响章节置 `invalidated`。
  - 回滚同时失效旧 Delta 派生的 `beat_render_specs`，并恢复运行时表到
    目标状态。
  - 目前不支持从非当前分支直接 fork；旧分支只读。
- **后果**：新增表/字段；T-REPLAY 语义改写；旧分支保留可检查。
- **相关评审**：P0-01。

---

## ADR-009 渲染任务与 Beat run 分离

- **状态**：accepted（MVP 同步实现，异步部分未启用）
- **决定**：
  - `render_jobs` 表示章级/Beat 级任务，带幂等键、状态、重试、锁。
  - `beat_render_runs` 表示每个 Beat 每次渲染的结果，已新增
    `chapter_version_id`。
  - `chapter_versions` 由 run 组装，单章单 current。
- **实现注记**：
  - MVP 在请求内依次渲染 Beat、写 `beat_render_runs`、组装
    `chapter_versions`，任务从 `queued` 直接到 `succeeded`。
  - 幂等键已落在 `render_jobs`；重试/抢占/断点续渲未启用。
- **后果**：旧版本血缘保留；异步化时保持接口不变即可替换执行器。
- **相关评审**：P1-02。

---

## ADR-010 先用 Fake ModelGateway 打通闭环

- **状态**：accepted，部分被取代（2026-10-30：真实网关已接入，Fake 只作降级路径，见 ADR-024）
- **决定**：M1/M2/M3 的领域测试使用 Fake Gateway + 固定 fixture；真实模型只替换 Adapter。
- **实现注记**：
  - 导演选项由 `director._option_specs` 依据当前状态生成 4 个确定性方案。
  - 试演文本、Beat 正文、校审分数由 `backend/app/services/fake_llm.py` 生成；
    不依赖网络与模型费用。
  - 创建项目时写入固定 Demo 圣经/计划/角色 fixture（`projects.py`）。
  - 真实调用统一走 `model_gateway.py`（本地 / OpenAI 兼容），
    `LLM_FALLBACK_TO_FAKE` 决定失败时是否退回 `fake_llm`。
- **后果**：闭环可重复验证；降级到 Fake 的渲染会被标记 `degraded` 并禁止定稿。
- **相关评审**：无。

---

## ADR-011 事件与成本先记账，不做真实计费

- **状态**：accepted（PRD FR-BIL，V0）
- **决定**：V0 只记录 `usage_records` 与 `analytics_events`，不做支付/套餐扣减。
- **后果**：成本指标可测量；计费逻辑留到商业化阶段。
- **实现注记**：`analytics_events` 自 review P2-3 起真实写入（见 ADR-013），
  事件名固定为 `option_shown` / `option_chosen` / `option_rerolled` /
  `custom_input` / `chapter_finalized` / `rollback_executed`。
- **成本归因（2026-10-30）**：
  - `_record_usage` 返回 `usage_records.id`，`GatewayResponse.usage_record_id` 回填；
    每次渲染的 `beat_render_runs.usage_record_id` 因此能指到那一拍的具体调用，
    单拍成本不再需要按章平摊。
  - 模型报错且未开降级时也会写一行 `usage_records`：`output_tokens=0`、
    `schema_ok=false`、保留 `latency_ms` 与 `request_id`，失败率与浪费的 prompt
    成本可统计（此前这类调用在账上完全不存在）。
  - 降级（fallback）行改为 `schema_ok=false`：文本是确定性替身，不是模型输出。
  - `cost_micros` 仍固定为 0（没有价格表），`schema_ok=false` 是当前唯一的
    「这次调用不可信」标记。

---

## ADR-012 呈现层独立：Spec 按章累积，双达成锁章

- **状态**：accepted（review P1-1 / P1-3 / P1-4 修复后定稿）
- **背景**：原实现每次 commit 为同一 Beat 新建只含本次事实的 spec，并把旧 spec
  置非当前——连续三次提交后，前两次的 `must_enact` 事实在 spec 里消失，
  而渲染门禁只数 `beat_delta_items`，于是「必须写出的事实」被静默丢弃。
  同时 `chapter_status` 没有 `goal_reached`，目标 100% 后仍可继续 commit；
  `structural_completion` 只有 `progress/100`，没有 PRD 7.4 的分项达成度。
- **决定**：
  - 呈现层独立成 `services/state/presentation.py`，对外只暴露
    `assign_presentation()` 与 `rebuild_beat_specs()`。
  - spec 以「章 + Beat」为单位**累积**重算：取该章当前分支全部 committed Delta
    的非 `offstage` 事实；事实集合未变则不写新版本（避免无意义 churn）。
  - 每个 Beat 都有当前 spec（空 spec 也带场景框架：pov/location/emotion_turn）。
  - `chapter_status` 增加 `goal_reached`（迁移 0005）；达成后 commit 与 Director
    都拒绝继续推进，只能渲染/回滚。
  - `structural_completion = must_happen 覆盖×0.7 + 场景结构×0.2 + 钩子×0.1`，
    分项写入 `goals.completion_detail`；`≥0.9 且 must_happen 全覆盖` 才锁章。
- **后果**：
  - `beat_render_specs.spec_version` 表达「这一章的事实集合变了几次」，
    不再表达「这是第几个 Delta」。
  - 回滚必须重新派生受影响章节的 spec（`rollback.py` 已按目标版本重建）。
  - `completion_detail` 是 plan 派生的只读字段，`reconcile` 时从 StateView 剔除。
- **相关评审**：P1-1、P1-3、P1-4。

---

## ADR-013 观测与成本护栏：事件同事务、预算挂章不挂会话

- **状态**：accepted（review P2-1/P2-2/P2-3/P2-4/P2-7 修复后定稿）
- **背景**：`analytics_events` 建表后零写入，采纳率/重 roll 率不可度量；
  `max_render_rounds` 与 `chapters/scenes.reroll_count` 从未被使用，PRD 的成本
  护栏是空的；`validate_action_contract` 逐实体查询（N+1）；错误响应是
  FastAPI 的 `{"detail": ...}`，与 M1 §11 的 `{"error": {...}}` 不一致。
- **决定**：
  - 埋点：`option_shown` / `option_chosen` / `option_rerolled` / `custom_input` /
    `chapter_finalized` / `rollback_executed`。事件与业务写在**同一事务**里，
    回滚的动作不会留下幽灵事件；已经提交的动作（select/custom）用
    `record_event(commit=True)` 单独提交。
  - 预算：`max_render_rounds`（单 Beat 额外 take）、`max_chapter_rerenders`
    （单章重渲染轮次）、`max_rerolls_per_chapter` / `max_rerolls_per_scene`
    （重 roll 预算）。计数写 `chapters.reroll_count` / `scenes.reroll_count`，
    **挂章挂场不挂会话**，第二个会话不能重置预算；超限返回 409 并带
    `used`/`limit`，同时打 warning 日志。
  - 校验批量化：`validate_action_contract` 每个实体类型一条 `IN` 查询，
    knowledge 一条查询后在内存比对。
  - 实体表单一真相：`field_dictionary.ENTITY_TABLE`；`StateService` 的归属查询与
    规则校验的目标表解析都由它派生（`PROJECT_KEYED_ENTITIES` 标出按
    `project_id` 寻址的 `world`）。
  - 错误封装：`{"error": {code, message, details}}`；Pydantic 校验失败为
    `VALIDATION_ERROR`；其余 HTTPException 兜底为 `HTTP_<status>`。
    前端 `api.ts` 先读 `error` 再回退 `detail`，便于滚动升级。
- **后果**：
  - 预算耗尽属于「拒绝执行」，不写 analytics（事件会随事务回滚），
    因此只记日志；需要指标时看 `usage_records` + 日志聚合。
  - `analytics_events` 会随会话增长，后续需要按月分区或归档任务。
- **相关评审**：P2-1、P2-2、P2-3、P2-4、P2-7。

---

## ADR-014 日志面板以文件为准：缓冲是缓存，空输出必须显式标注

- **状态**：accepted（2026-10-26，「日志中的大模型输入输出一直为空」修复）
- **背景**：日志面板读取 `GET /api/logs/llm`，该接口只查进程内的
  `_llm_buffer`。开发态 `uvicorn --reload` 每改一次文件就重启 worker，
  缓冲区随之清空，于是面板显示为空——而 `logs/llm.jsonl` 里 1301 条调用
  一条不少（实测：清空缓冲前后同一次 curl，命中 1 条 → 0 条）。第二个独立
  缺陷：`provider=fake` 且调用方没传 `fallback_fn` 时，网关返回空串却记
  `status=SUCCESS`，面板看到「有记录但输入输出全空」且没有任何解释。
- **决定**：
  - 缓冲与 `logs/llm.jsonl` **合并**：先取缓冲（更新），再补 JSONL 尾部
    （`limit*4` 行，反向分块读，不整文件解析），按 `id` 去重。
  - **不按时间戳重排**：时间戳只有秒级精度，同一秒内的多次调用会被
    `id` 打乱。改为保持「缓冲新→旧 + 文件新→旧」的拼接顺序，天然即
    newest-first。
  - 空输出新增状态 `EMPTY`，并在 `error` 写明原因（缺 `fallback_fn`），
    前端状态筛选与徽标同步支持；`types.ts` 的 `status` 联合类型加 `"EMPTY"`。
  - 测试通过 `LOG_DIR` 指向临时目录，禁止把 fake 夹具写进开发者的
    `logs/`（否则面板会把测试夹具当成真实模型调用）。
- **后果**：
  - 重启、热重载、甚至换进程后日志面板仍然完整；代价是每次请求多一次
    ~64 KB 的尾部读。
  - `EMPTY` 让「网关没干活」变成可见问题，而不是看起来正常的成功记录。
  - JSONL 只保留尾部可读；更久的历史需要另接聚合/归档（当前未做）。
- **验证**：`backend/tests/test_llm_log_viewer.py` 8 条用例（缓冲清空后仍
  可读、同 id 去重、过滤、截断行跳过、fake 无 fallback 记 `EMPTY`、
  接口级重启回归）。

---

## ADR-015 书架是入口，开书向导先建草稿行

- **状态**：accepted（PRD v1.3 §15.3/§15.4 落地）
- **背景**：PRD 第 1–14 章默认「已进入某本书」，v1.3 第 15 章指出产品没有书架。
  代码事实更严重：`projects.status` 的 `paused`/`finished` 从未被写入，
  「继续写作」「暂停」「恢复」「重命名」「从归档恢复」全部没有端点；
  向导只在最后一步 `INSERT projects`，所以 `projects.setup_state` 即使加了列
  也永远是 `{}`——「立项中的书出现在书架」无从实现。
- **决定**：
  - 书架是**默认首页**（`view: "shelf" | "workspace"`），工作台顶栏提供
    「← 书架」与切书下拉；营销式 Landing 页删除，空书架只保留一张引导卡。
  - `projects.status` 接线为显式状态机（`STATUS_TRANSITIONS`），非法迁移 409；
    `archived` 只能经 `PATCH status=archived` 或 `POST /restore` 进出。
  - 向导在第 1 步完成解析后**先建 `planning` 草稿行**，每步写
    `setup_state={step,total_steps,drafts}`；`complete` 复用该行而不是新建，
    并把 `setup_state` 清空。这样书架不会留下孤儿「立项中」。
  - 「继续写作」拆成两个能力：`GET /resume` 负责**定位**（当前章 = 第一个
    未定稿章，否则最后一章；planning 书回到向导），
    `GET .../chapters/{cid}/session` 负责**恢复**（活跃会话 + 最后一轮选项 +
    该轮 `expected_state_version`）。导演台挂载即恢复，满足 15.5「切走再回原样恢复」。
  - 书架字数取 `SUM(chapters.word_count)`；`projects.total_words` 只是缓存，
    由 `touch_project()` 在渲染/定稿后回填（此前该列从未被写过）。
- **后果**：
  - 书架查询多两个 LATERAL 与三个子查询，单用户百本书量级可接受；
    `(user_id, updated_at DESC)` 索引支撑默认排序。
  - 草稿项目会占用 `projects` 表行数；放弃的草稿目前留在「立项中」，
    需要作者手动归档（未做自动过期清理）。
  - `projects.status` 从装饰字段变成行为开关：后续任何新状态都必须同时更新
    `STATUS_TRANSITIONS`、`STATUS_LABEL` 与契约文档，否则书架会显示原始枚举值。
- **相关评审**：`docs/review/PRD_V13_UI_REVIEW.md` §3.1–§3.5。

---

## ADR-016 篇幅档位是「反推」出来的，不是新的一列约束

- **状态**：accepted（PRD v1.3.2 FR-ONB-08 落地）
- **背景**：`length_preset`（compact/standard/rich）在文档里只是个三值列，
  但 PRD 要求它同时决定三件事：本章目标字数、本章 Beat 数量、每个 Beat 的
  目标字数，并且「章长硬校验始终以 Profile 区间为准，档位不绕过硬校验」。
  实现前这三处各写各的：Planner prompt 里写死 2–3 拍，`render.py` 读一个
  不存在的 `word_target_level` 列，`fake_llm` 里塞了一个 `hard:false` 的
  1800–4000 假区间。
- **决定**：
  - 新增 `services/length.py` 作为唯一事实源：`beat_plan(min, max, preset)`
    返回 `{target_words, beat_count, beat_words, range_min, range_max}`。
  - 档位只是**在平台区间内取点**：番茄 2000/2250/2500、起点 2000/2500/3000
    恰好是 min/中值/max，所以 `target = min + (max-min) * {0, 0.5, 1}`，
    **不需要给 `platform_profiles` 加列**。
  - `beat_count = round(target / 350)` 并夹在 4–12；`beat_words` 再夹在
    200–400（PRD 的每 Beat 区间）。Planner 的细纲样例由同一个函数生成，
    兜底大纲也共用，所以「样例 3 拍、兜底 4 拍」这种漂移不会再出现。
  - 校审的字数硬校验由**服务端**算并覆盖模型自报值：区间取
    `platform_profiles.chapter_word_min/max`，`in_range` 决定 `hard_passed`，
    因此档位改了只是改目标，不放松验收。
  - 改档只允许未定稿章节（`PATCH /chapters/{id}`），返回
    `needs_rerender` 提示旧正文是否已落在区间外，而不是悄悄把旧正文判成不合格。
- **后果**：
  - fake 数据必须同步：`render_beat` 的填充目标从「固定 520 字」改成每拍预算，
    否则 6 拍章会冲到 3200 字直接超出 2500 上限（实测踩过）。
  - demo 章节的拍子末拍必须固定为 `cliffhanger`：拍数从 4 变 6 后，
    `_chapter_structural_completion` 的 hook 权重会整段归零（0.9 → 1.0 的用例
    直接红）。
  - 档位不进入 `StateView`：它是渲染参数，不是世界状态，回滚不还原它。
- **相关评审**：`docs/review/PRD_V132_REVIEW.md` §4.2/§4.3。

---

## ADR-017 偏航提示与事实对账走「确定性匹配」，不走模型

- **状态**：accepted（PRD v1.3.2 FR-DIR-14 / FR-REN-05 落地）
- **背景**：两件事都要判断「文本里到底有没有某个东西」：正文直改要拦下删改
  事实的编辑（FR-REN-05），Delta 提交后要提示与本章规划明显偏离（FR-DIR-14）。
  两者若交给模型判断，就会出现「同一个改动两次结论不同」的不可复现问题，
  而且校验本身又变成一次模型调用成本。
- **决定**：
  - 新增 `services/facts.py`：从 `facts_to_present[].to_value` 抽可读文本做
    needle，命中判据是「原样包含」或「字符二元组重合 ≥60%」。抽不出可读文本
    的事实归入 `unverifiable` 并回报，不当作通过。
  - FR-REN-05：直改保存时对**整篇**比对（不是按段落切片——作者合并/拆分段落
    会让段落与 Beat 错位，产生误杀），违规逐条带 `beat_id/beat_seq/field`，
    命中即 422 拒绝且**不落新版本**。
  - FR-DIR-14：新增 `services/drift.py`。偏离 = 本轮改动在本章规划里找不到
    落点（实体名、取值文本、改动理由三者都不重合，且实体不是当前场景的视点角色）。
    占比 ≥50% 才提示；提示里带偏离点与规划原文，`ignorable=True`，永不抛错。
    留痕 `drift_hint_shown` / `drift_hint_ignored`。
  - 视点角色豁免是刻意的降噪：一场戏本来就是写视点角色的，改他算计划内，
    否则每一轮都会弹提示，提示就失去意义。
  - **判定有三种结论，不是两种**（2026-11-02 修订，见下方 ADR-018 补充）：
    `on_plan` / `off_plan` / `unverifiable`。取值里没有可读文本的条目
    （`progress` / `affinity` / `trust` 这类数字，或只含数字的对象）判不了，
    归 `unverifiable`，**不进分子也不进分母**——与 `facts.check_facts`
    把它们单列而不算违规是同一个处置。数字表示程度，规划原文里不可能出现
    「0.25」这个落点，拿字面匹配去判它必然「找不到」，那是量具的问题。
  - 落点包含「实体名出现在规划里」：本章规划点到名的角色 / 剧情线 / 伏笔，
    改它属于计划内。此前模块文档写了这条，代码只查取值与理由，
    `_entity_label()` 查出来的名字只用于展示。
- **后果**：
  - 匹配是字面级的，改写幅度大但语义等价的事实可能被误判为「缺失」。
    缓解：阈值 0.6、对整篇比对、`unverifiable` 单列而不算失败。
  - 偏航判据只看「有没有落点」，不判断改动好坏——这是产品选择：
    提示交给作者判断，系统不做价值判断。
- **相关评审**：`docs/review/PRD_V132_REVIEW.md` §4.1/§4.4/§5.3。

---

## ADR-018 偏航判据的阈值放进配置，并明确标定方法

- **状态**：accepted（v1.3.2 review §11.3 遗留项 4 落地）
- **背景**：ADR-017 定下的两个阈值（偏离占比 50%、字面重合 60%）都是启发式
  数字，没有任何真实数据支撑。写死在模块里的后果是：真要标定就得改代码重新
  发布，实际上等于标不了；而「看起来有阈值」又容易被误读成「已经调好了」。
- **决定**：
  - 三个阈值全部移到 `Settings`：`drift_ratio`（默认 0.5）、
    `drift_match_threshold`（默认 0.6）、`drift_new_entity_threshold`（默认 0.9）。
    `services/drift.py` 不再保留第二份默认值——两个默认值就是两次漂移。
  - `drift_hint` 回报 `threshold`，写进 `drift_hint_shown` 事件的
    `off_plan_ratio` 旁边，历史提示可回溯是按什么标准判的。
  - 标定方法（有真实使用数据后执行）：取 `drift_hint_shown` 与
    `drift_hint_ignored` 的比值。忽略率长期偏高 → 阈值太松，提示在打扰正常
    创作，上调 `drift_ratio`；忽略率接近 0 → 阈值太紧，真偏离没被提示，下调。
    目标是「多数提示会被作者采纳」，而不是「提示越少越好」。
  - 新建实体用 0.9 的严格阈值单独配置：它没有 entity_id，只能靠名字落进规划，
    放松就会把「随手加的新角色」判成计划内。
  - **补充（2026-11-02）：小分母改用绝对条数。** 新增 `drift_min_items`（默认 3）
    与 `drift_min_off_plan`（默认 2）。可判定的条目数少于 `drift_min_items` 时，
    比例阈值没有分辨率——2 项里 1 项就是 0.5，刚好压线。此时除非全部偏离
    （`ratio == 1.0`），否则要求至少 `drift_min_off_plan` 条。
- **后果**：
  - 阈值可以按部署/题材调，不用改代码；调错也只是提示频率变化，不拦截提交。
  - 默认值仍是未标定的启发式数字，这一点写在配置注释里，不假装已经验证。
  - 测试 `tests/test_drift_calibration.py` 锁住「判定读设置」这一事实，防止
    以后有人把阈值又写回代码。
  - 标定数据现在有两个分母：`item_count` 与 `judged_count`（判得了的条数）。
    `drift_hint_shown` 同时记录两者与 `unverifiable_count`。**只按 `item_count`
    算忽略率会把「量具判不了」误读成「作者在偏离」**——2026-11-02 之前的 9 条
    历史提示全部是 `2/3`，且每条都含一个数值字段（`thread.progress` /
    `relationship.trust` / `character.status`），就是这种误读。
- **相关评审**：`docs/review/PRD_V132_REVIEW.md` §11.3。

---

## ADR-019 `docs/schema.sql` 与真库的漂移用契约测试挡住

- **状态**：accepted（v1.3.2 review 附录 A / §11.3 遗留项 3 落地）
- **背景**：`docs/schema.sql` 自称「唯一事实源」，但实际已经双向漂移：20 张表
  缺列（`chapters.goal_reached_at`、`state_deltas.payload_hash`…）、
  `narrative_branches` 整表缺失、`presentation_requirement` /
  `presentation_state` 两个枚举类型缺失、`chapter_status` 少两个取值。
  文档一旦失真，所有基于它的评审结论都不成立。
- **决定**：
  - 一次性把缺失补进 `docs/schema.sql`，并保证它在空库上
    `psql -v ON_ERROR_STOP=1 -f docs/schema.sql` 能一次跑通（42 张表）。
  - 新增 `backend/tests/test_schema_doc_contract.py`：解析文档 DDL，与「迁移到
    head 的真库 `information_schema`」逐表、逐列、逐类型、逐枚举类型/取值比对。
    任一侧多出或缺少都失败，报错里直接列出差异项。
  - 类型比对做归一化（`TIMESTAMPTZ` ↔ `timestamp with time zone`、
    `BIGSERIAL` ↔ `bigint`、`TEXT[]` ↔ `ARRAY/_text`、pgvector 维度）。
  - 解析器结果做下限断言（≥40 表 / ≥20 枚举）：解析器失效时不能让比对「零差异
    通过」——这正是本次评审反复出现的空断言陷阱。
- **后果**：
  - 改库必须同步改文档，否则 CI 红。文档从「靠人维护」变成「被测试守着」。
  - 只覆盖表/列/类型/枚举，不覆盖索引、约束、触发器（差异更多是命名与顺序，
    噪声大于收益）；这些仍以文档正文与迁移脚本为准。
- **相关评审**：`docs/review/PRD_V132_REVIEW.md` 附录 A、§11.3。

---

## ADR-020 Prompt 骨架只写占位符，题材决定力量体系形态

- **状态**：accepted（2026-10-28 线上日志复盘后落地）
- **背景**：开书向导第 3 步「世界观与角色集」在一本末世/时间循环的书里长出了
  「灵枢境界·感知期/淬体期/灵力期/灵域期」和两个与题材无关的配角
  （苏青青「摆脱家族联姻操控」、赵崇山「吞并主角所属产业以换取晋升丹药」）。
  日志（`backend/logs/llm.jsonl`，10:13:48 与 10:14:13 两次调用）显示：
  1. `generate_world_bible` 的 JSON 骨架把**真实示例值**当结构写进去，模型逐字照抄
     —— 两次输出的 name / core_desire / core_fear / traits 完全相同，与创意核心无关；
  2. 骨架强制「第 1-5 阶·境界」，末世题材本无等级制，模型只能凭空造一条修仙阶梯；
  3. `OnboardingBibleResponse` 只校验键存在，脏数据直接落库上屏；
  4. 兜底模板本身就是纯修仙（灵脉序列 / 青云宗 / 赵寒），与题材无关。
- **决定**：
  - Prompt 骨架一律用 `<占位符>`，不写任何可被当成正文的名字、欲望、地名；
    示例值清单（`_BIBLE_ECHO_MARKERS`）只用于生成后的回声检测，不再出现在 prompt 里。
  - 力量体系按题材分两支（`_LADDER_GENRES`）：仙侠/玄幻/游戏/无限流/热血走「等级
    阶梯」，其余题材显式要求「没有修炼等级」，用规则层级 + 代价 + 硬上限表达，
    并禁止修仙语域（`_CULTIVATION_WORDS`）。
  - 生成后做确定性自检（`_bible_problems`）：命中回声值、占位符未替换、非阶梯题材
    出现修仙词 → **定向重试一次**（把问题点回灌），仍不干净则走题材兜底，绝不落库。
  - 兜底模板同样按题材分支；Planner 的样例/兜底也换成题材对应的
    `_PLAN_CHAPTERS_NEUTRAL`，避免下一步细纲继续串味。
- **后果**：
  - 同一份创意核心重跑，末世书得到「时之回溯规则 / 表针微颤·指针逆行·时空叠影·
    因果重构」，配角是那位牺牲的好友（陈默）——已用真实模型实测。
  - 代价是 prompt 变长、多一次可能的模型调用（仅在自检失败时）。
  - 自检是字面级的：模型用别的措辞表达同一件事时拦不住，因此它只是兜底，
    真正的修复在骨架与题材分支。
- **相关**：`backend/app/services/onboarding.py`、`backend/tests/test_bible_prompt.py`。

---

## ADR-021 `turn_no` 是生成批次，`round_no` 才是作者看到的推进轮次

- **状态**：accepted（2026-10-28 导演台交互复盘后落地，迁移 0009）
- **背景**：`director_turns` 原本只有一个 `turn_no`，出选项 +1、reroll 也 +1。
  于是作者在同一轮里点两次「换一批」，界面上「第 1 轮」直接跳到「第 3 轮」；
  而状态其实一动没动。反过来，`usage_records` 想按轮汇总成本时，reroll 又被算成
  新的一轮，导致「这一轮花了多少」无法回答。两个语义挤在一列里，谁都算不对。
- **决定**：
  - `turn_no` 保留原义：**每次生成一批选项就 +1**，含 reroll，用于把选项、日志、
    成本串成一条生成链。
  - 新增 `round_no`：**作者可见的推进轮次**，只有上一轮进入 `committed` 或
    `rejected` 才 +1；同一轮内的 reroll 不推进。开新会话从 1 开始。
  - `usage_records.round_no`（迁移 0010）把模型调用挂到轮次上，`analytics_events`
    的 `round_started` / `round_committed` 标出轮次边界。
  - 出选项前对 `director_sessions` 行加 `FOR UPDATE`，`turn_no` / `round_no`
    在同一把锁里算，避免并发两次请求拿到同一个轮次号。
- **后果**：
  - 前端「第 N 轮」与实际推进一致；reroll 只改「本批第几次」，不改轮次。
  - 一轮的成本 = 该 `round_no` 下所有 `usage_records` 之和，可直接对账。
  - 代价是多一列 + 一处口径说明；两个数字都要在 API 里显式返回，前端不许自己推。
- **相关**：`backend/app/services/director.py::_open_turn`、迁移
  `0009_director_rounds.py` / `0010_usage_round.py`、
  `backend/tests/test_director_multi_turn_flow.py`。

---

## ADR-022 选项自带 Delta 与契约，先过硬规则再交付；自定义输入不许静默落桩

- **状态**：accepted（2026-10-28 导演台交互复盘后落地）
- **背景**：旧实现里选项文案和 Delta 是两张皮——选项只描述「会发生什么」，
  真正提交的 Delta 来自另一条 `baseline[i % len]` 的模板兜底，于是「选 A 得到 B」。
  过滤也形同虚设：`passed_filter` 由 `predicted_delta` 反推，而 `predicted_delta`
  本身是模板拼的。自定义推进更严重：`DeltaExtractor` 拿到的是没有状态上下文、
  没有输出 Schema 的 prompt，模型返回 `{state_delta:{items}}` 被整段丢弃，
  代码随后用一段桩把**作者原话**写进 `character.current_goal`——日志里表现为
  「输入输出都有，状态却乱写」。
- **决定**：
  - 每个选项必须自带 `items`（DeltaItem 草案）与 `action_contract`；缺契约的选项
    **不交付**。过滤用选项自己的契约跑 `validate_action_contract`，不再从
    `predicted_delta` 猜。
  - 出选项与自定义抽取共用 `services/director_context.py` 组装的状态上下文
    （主角/配角/关系/剧情线/伏笔/持有物/本章 must_happen/最近提交/上一批选项），
    保证两条链路看到同一份状态、同一份实体白名单。
  - 自定义输入拆成「草案 → 确认」两步：`/custom/draft` 返回人话预览 + 字段级违规，
    `/custom/commit` 才落库；模型输出形状不对一律 422 并带上 `details.raw`，
    **不再用桩兜底**。落库时把作者原话存进 `state_deltas.user_custom_input`，
    与结构化 Delta 分开，谁写进状态的由 Delta 说了算。
  - 一轮固定 3 个选项（PRD 15.6），被过滤的不上屏但保留「已过滤 N 项」入口
    （`GET /sessions/{id}/filtered`）。
- **后果**：
  - 「选 A 得到 B」不再可能：提交的就是选项自己声明的 Delta。
  - 模型抽不出合法 Delta 时作者会看到错误，而不是一条被悄悄改写的主角目标。
  - 代价是 prompt 变长、模型输出要求更严；规则兜底选项带 `source='rule_template'`，
    前端必须标注，避免作者以为那是模型想的。
- **相关**：`backend/app/services/director.py`、`director_context.py`、
  `backend/tests/test_custom_input_schema.py`、`test_director_prompt_state.py`。

---

## ADR-023 提示词骨架只放占位符；校验要判内容，不判键在不在

- **状态**：accepted（2026-10-28 开书向导第 2 步复盘后落地）
- **背景**：开书向导「商业对标与节奏」整块是空话 —— 节奏指导写着「前三章节奏安排与
  核心冲突爆发节奏建议」，爽点周期写着「爽点兑现周期建议（例如：…）」，三条避坑是
  「避坑预警1/2/3」，创新可行度恒为 85。日志显示模型输出的 `raw_content` 与 prompt
  骨架**字节相同**：骨架里填的不是占位符，而是**字段说明**，模型把它当正文抄了。
  而校验只有 `if "pace_advice" in data`，键在就放行 —— 等于没有校验。
  这是 ADR-020（世界观模板回声）的同一类错误，当时只修了 `generate_bible` 与
  `generate_plan`，漏了 `evaluate_market_fit`。
- **决定**：
  - **骨架只放 `<占位符>`**，示例值一律不写进 prompt；提示里明确「禁止照抄本提示里的
    任何一句话」，并把可验收的硬要求写成条目（逐章写第 1/2/3 章、章末钩子、爽点给
    章距数字、毒点要点到本书的人物与代价、建议必须可执行）。
  - **校验判内容**：新增 `_market_fit_problems()` 做确定性检查（回声标记、残留占位符、
    长度下限、章距数字、毒点数量与重复、分数区间）。命中即把问题点回灌**定向重试一次**；
    解析失败（JSON 被截断）同样算脏，一并重试。两次都不干净才走兜底。
  - **兜底必须自报家门**：`degraded=True`、`innovation_score=None`，前端显示「模型未
    返回可用结果，以下是题材模板」；没有模型判断时不给分数，避免凭空出现一个权威数字。
  - **标杆选择按「像不像」分级**并回报 `benchmark_match`：作者自选 → 同平台同题材 →
    同平台近题材（按题材信号词排序）→ 同题材跨平台 → 跨平台近题材 → 任意。每一步都带
    `ORDER BY`（无排序的 `LIMIT 1` 取哪行由执行计划决定，同一本书两次打开会对标到不同
    作品）。匹配不是 `exact` 时，prompt 明确「只借节奏结构，不套设定与名词」。
- **后果**：
  - 同一份末世构思实测：对标从《诡秘之主》变为《宿命之环》，节奏落到具体人物与章末
    钩子，三条毒点各不相同，`degraded=false`。
  - 代价是 prompt 变长（约 3.7k 字符）、`max_tokens` 要抬到 2600；模型偶尔仍会截断，
    此时会多花一次调用重试，再不行就明确降级而不是假装成功。
  - 「不许编数据凑匹配」成为约定：起点缺 time_loop 标杆时，不硬给某本书改题材标签，
    而是让近题材 + 信号词排序解决，并把匹配度如实告诉作者。
- **相关**：`backend/app/services/onboarding.py`、`backend/tests/test_market_fit_prompt.py`、
  ADR-020。

---

## ADR-024 渲染是「可重放的任务」，不是「一次 HTTP 调用」

- **状态**：accepted（2026-10-30，渲染/定稿链路加固）
- **背景**：渲染原来把「模型调用 + 组装 + 写版本」全包在一个请求事务里，暴露了三个
  真实故障：①重复点击会用随机 UUID 再建一个 `render_jobs`，生成第二份正文；
  ②模型网关降级到 Fake 时照样落库并通过校审，读者拿到的是模板文本；
  ③模型调用期间事务一直开着，慢模型会把连接池和项目咨询锁一起占死。
- **决定**：
  - **幂等键由内容派生**：未带 `X-Idempotency-Key` 时，用
    `(项目, 章节, 状态版本, 计划版本, 当前 Spec 版本)` 生成确定性键。同一章同一状态
    重复请求只会**回放**已有 job（`succeeded`）或返回 409（`queued|running`）；
    `failed` 的 job 复位为 `queued` 并 `attempt+1`，不再新建行。
  - **事务切成两段**：`_prepare_render`（Tx1：门禁、job 行、Spec）→ 模型调用在事务外
    逐 Beat 执行并各自提交进度 → `_execute_render`（Tx2：组装版本、校审前置数据）。
    失败走 `_mark_render_job_failed`，不把半成品写进 `chapter_versions`。
  - **失败必须落到终态**：`_run_render_job` 包住整个执行阶段，任何逃逸异常（章节在持久化
    阶段变为不可变、版本插入失败、后台任务被取消）都会先把 job 标为 `failed` 再抛出。
    否则行会一直停在 `running`，重试永远得到 409「already in progress」——一个作者无法
    从 UI 重开的死任务。同一章已有活跃 job 时，换一个 `X-Idempotency-Key` 也返回 409，
    而不是撞部分唯一索引变成 500。
  - **降级与空输出是一等状态**：降级发生在哪个 Beat 记进
    `chapter_versions.render_params.degraded`，定稿直接拒绝；模型返回空正文则硬失败，
    不再插入占位段落冒充正文。
  - **采纳单拍是追加**：`adopt_beat_take` 用项目咨询锁 + 版本不可变检查，写入新版本
    （`source='rerender'` + `render_params.reason='adopt_take'`），不改写历史版本。
  - **后台渲染是过渡态**：`POST /render?background=true` 用 `asyncio.create_task` +
    独立 `SessionLocal`，任务集合在模块级持有；`GET /render-jobs/{job_id}` 暴露
    `status`、`beats_total/beats_done`、`degraded`、`error`。进程重启会丢任务，
    但 job 行保留可重试——在没有 Redis 的前提下，这是可解释的降级而不是假装可靠。
- **后果**：
  - 双击渲染不再产生两份正文；重试路径有明确语义（回放 / 409 / 复位重跑）。
  - 校审与定稿不再可能放行 Fake 兜底文本；代价是模型抖动时用户会看到「渲染失败」
    而不是「渲染成功但很烂」。
  - 模型调用不再持有事务与咨询锁，慢模型不会阻塞同项目的其他写操作。
- **相关**：`backend/app/services/render.py`、`backend/app/api/routes_render.py`、
  `frontend/src/components/Manuscript.tsx`、`backend/tests/test_render_invariants.py`。

---

## ADR-025 章末钩子、爽点与拍子是同一套词表；开新卷必须带场拍计划

- **状态**：accepted（2026-10-30）
- **背景**：两个产品级缺陷。①冷启动给每章盖同一个 `hook_type='mystery'`，导演台上下文
  里也没有钩子这一行——模型只能靠抽卡决定章末怎么收，读完像同一章重复。
  ②规划只在 onboarding 建过一次：一卷写完没有下一卷的入口，产品在结构上「只有开头」。
- **决定**：
  - `app/services/craft.py` 是钩子/爽点/拍子的**唯一词表**：`HOOK_TYPES`、
    `PAYOFF_TYPES`、`BEAT_TYPES`，配 `normalize_*`（代码/中文标签都接受）、
    `infer_hook_type`（显式值 → 拍子证据 → 按章号轮换）、`repeated_hook_warning`
    （按类型冷却期提示重复）。冷启动、导演上下文、API、前端标签全部读这一份。
  - `GET /api/craft/taxonomy` 把词表暴露给前端，避免前后端各写一套中文名。
  - 导演上下文新增「本章章末钩子」行（标签 + 写作指引 + 规划爽点），
    让钩子成为**可执行的约束**而不是事后标签。
  - `must_happen` 覆盖匹配从「任意 2 字 token 子串命中」改为**整句归一化包含**
    或**字符 bigram 重叠 ≥ 0.75（且至少 3 个 bigram）**：旧逻辑下「林昭找到账本」
    会被「林昭」两个字判为已覆盖，实际账本根本没出现。
  - `POST /plan/volumes` 滚动开卷：追加新 `plan_versions` 行并设为 `is_current`；
    章节必须自带场景与拍（否则 422），只有第一章进 `directing`，其余 `outlined`；
    篇幅档位继承上一章；上一卷未全部定稿时 409，`force=true` 才越权并写
    `volume_planned` 审计事件。
- **后果**：
  - 同一本书的章末钩子会轮换，重复时给出明确提示；钩子不再是「写了再说」。
  - `must_happen` 覆盖率重新变得可信；代价是措辞差异较大的改写可能被判未覆盖，
    需要作者补一句或调整目标文案。
  - 产品有了「写完一卷继续写」的正式路径；代价是开卷需要完整的场拍计划，
    不能只给章节标题。
- **相关**：`backend/app/services/craft.py`、`planning.py`、`director_context.py`、
  `onboarding.py`、`state/service.py`、`backend/tests/test_craft_taxonomy.py`、
  `test_must_happen_matching.py`、`test_planning_next_volume.py`。

---

## ADR-026 开书向导的章/场/拍序号由服务端重排，模型给的 `seq` 不可信

- **状态**：accepted（2026-10-31，真实故障复盘后落地）
- **背景**：作者在建书向导最后一步收到「服务内部错误（IntegrityError）」，日志里是
  `duplicate key value violates unique constraint "beats_scene_id_seq_key"`：模型返回的
  同一场里多个 Beat 都没写 `seq`（或都写 1），`complete_onboarding` 用
  `bt.get("seq", 1)` 原样落库，撞上 `beats(scene_id, seq)` 唯一约束，整个事务回滚。
  同样的写法还存在于 `chapters(project_id, chapter_no)` 与 `scenes(chapter_id, seq)`，
  只是这次先撞在 Beat 上。
- **决定**：
  - 章号 = 数组下标（1..N），场号 = 章内下标，拍号 = 场内下标。位置是唯一可靠的
    排序来源；模型的 `seq`/`chapter_no` 只当噪音，不参与主键语义。
  - `beat_type` 统一过 `craft.normalize_beat_type`，近似词（`tension`、`twist` …）
    落成词表内的值，避免同一本书里出现两套拍子名。
  - `location_name` 等可空字段用 `or` 兜底，不用 `dict.get(key, default)`：
    模型显式返回 `null` 时前者才生效。
- **后果**：
  - 模型漏写或复用序号不再导致开书失败；重试会复用第 1 步创建的 `planning` 草稿，
    不会在书架上留下第二本「立项中」。
  - 顺序完全由模型返回的数组顺序决定：如果模型把高潮写在前、铺垫写在后，
    落库顺序也会照抄——这属于计划质量问题，由校审与导演台发现，而不是用 seq 掩盖。
- **相关**：`backend/app/services/onboarding.py`、
  `backend/tests/test_onboarding_seq_integrity.py`。

---

## ADR-027 模型端点探测必须区分「连不上」与「被拒绝」

- **状态**：accepted（2026-11-01，远程端点 401 被误报为本地服务未启动后落地）
- **背景**：作者在「模型配置」里填了远程 OpenAI 兼容端点
  `https://developer.amd.com.cn/radeon/api/v1` 和对应的 Key，探测结果却是
  `Cannot connect ... Please ensure Ollama or local model server is running`。
  实测该端点在线，返回 `401 {"detail":"Invalid bearer token"}`：网络通、路径对，
  被拒的是 Key。旧实现只把 HTTP 200 当成功，其余（401/403/404/5xx/超时/DNS）
  全部落到同一句本地 Ollama 文案，作者被指引去启动一个和他无关的本地进程。
- **决定**：
  - 探测结果带 `error_kind`：`auth`（401/403）、`unreachable`、`dns`、`tls`、
    `timeout`、`no_models_endpoint`（404/405）、`server_error`（5xx）、`http_error`。
  - 本地/远程按 **URL 主机** 判定（loopback / `.local` 为本地），不按 `provider`
    下拉框：`provider=local` 完全可以指向局域网里的另一台机器。这个判定只影响
    文案该让作者去「启动服务」还是「检查 Key / 网络 / 代理」。
  - `POST /api/model-config/test` 接收 `provider` 与 `model`：探测只做诊断，不写配置；
    带上它们才能判断「远程 Key 被拒」还是「本地端口没开」。
  - `/models` 返回 404/405 时不直接判死：补一次 `max_tokens=1` 的最小生成探测，
    因为部分自建网关不实现 `/models` 但能正常生成。
  - 真实调用的错误前缀同样按端点类型写（`远程模型端点 HTTP 401（鉴权失败…）`），
    不再统一叫 `Local model HTTP`。
  - 本地与远程**共用同一条 OpenAI 兼容通路是有意的**：协议一致，差异只有
    「环回地址绕开环境代理」与错误文案；不为两种 provider 写两套客户端。
- **后果**：
  - 401 不再被说成「服务没启动」；作者拿到的是状态码 + 服务端原话 + 下一步动作。
  - 探测成功时会比对「当前填写的模型名」是否在返回列表里，避免存了一个不存在的
    model id 之后才发现。
  - 代价：没有 `/models` 的端点会多花 1 个 token；探测仍只读，不改任何配置。
- **相关**：`backend/app/core/model_config.py`、`backend/app/api/routes_system.py`、
  `backend/app/services/model_gateway.py`、
  `backend/tests/test_model_connection_diagnostics.py`、
  `frontend/src/components/ModelConfigModal.tsx`。

---

## ADR-028 本地模型与远程端点各存一套连接参数

- **状态**：accepted（2026-11-01，作者配置本地与远程模型时互相覆盖后落地）
- **背景**：旧实现只有一份 `_config`，`provider` 只是贴在它上面的标签。作者先配好
  本地模型（`127.0.0.1:8888/v1` + 本地 Key），切到「OpenAI 兼容端点」填远程地址时，
  本地的 `base_url` / `api_key` / `model` 被同一组字段覆盖；切回本地又拿到远程的
  值。界面上还摆着「确定性模拟 (Fake Demo)」和「模型不可用自动降级」两个不该由
  作者决定的东西。
- **决定**：
  - 新增 `ProviderProfile`，承载 `base_url` / `api_key` / 各节点模型 / 超时 /
    温度 / `max_tokens`；`ModelConfigSchema.profiles` 按档位（`local`、
    `openai_compatible`）各存一份。
  - `PUT /api/model-config` 接受 `profiles`：前端把两个档位的草稿一次性提交，
    作者配完本地再配远程只需保存一次。切走前 `stashCurrent()` 把当前编辑写回
    自己的档位，切回来原样恢复。
  - `provider` 与 `fallback_to_fake` 属于全局选择，**不进档位**：前者决定哪一份
    生效，后者不再有界面入口。
  - 界面上只剩两个档位，文案就是「本地模型」「OpenAI 兼容端点」（去掉括号里的
    实现名，实现名放快捷预设：Ollama / omlx / vLLM / LM Studio）。
  - `.env` 里的任意 provider 名（`omlx`、`vllm`…）按 `base_url` 主机归到
    `local` 或 `openai_compatible`；`fake` 保留给测试与离线演示，界面不提供。
  - 「模型不可用自动降级」从界面移除：降级是服务端的离线兜底能力
    （`fallback_to_fake` 字段保留、默认 true），不是作者的配置项。降级内容仍会
    打标记且不能定稿，所以不会伪装成正常生成。
- **后果**：
  - 切换档位不再丢配置；远程 Key 不会被本地地址带着走，本地也不会被远程 Key
    覆盖（Key 在保存与调用前都会规范化为去空白、无重复 `Bearer ` 前缀）。
  - 界面少两个误导性选项：模拟生成不该是「模型供应商」，静默降级不该是勾选框。
  - 代价：配置仍是进程内内存态，`uvicorn --reload` 或重启后回到 `.env` 的值。
- **相关**：`backend/app/core/model_config.py`、
  `backend/app/api/routes_system.py`、
  `backend/tests/test_model_profiles.py`、
  `frontend/src/components/ModelConfigModal.tsx`、`frontend/src/types.ts`。

---

## 待决事项（v0.1 结论）

| ID | 问题 | 结论 | 状态 |
|---|---|---|---|
| D1 | 被回滚放弃的版本是否仍需可重放？ | 需要；分支保留、Delta 标 superseded，`replay_as_of(branch_no)` 可查看 | accepted |
| D2 | 规划工件是否进入 StateView？ | 规划结构不进入；`goal_progress` 作为只读进度镜像保留（见 ADR-004 偏离） | accepted（含偏离） |
| D3 | `goal_progress` 用 0–1 还是 0–100？ | `goals.progress` 用 0–100；`plot_threads.progress` 保持 0–1 | accepted |
| D4 | 时间循环的章节/Scene/Beat 作用域 | `timeline_events.loop_iteration` 已实现；Scene/Beat 的 loop 维度未实现 | 部分 |
| D5 | 主呈现的最终校验时点 | 章渲染前，Delta 提交时只分配 | accepted |
| D6 | 硬规则是否允许自然语言直通？ | 不允许；只接受 8 类结构化规则，映射不了降为软设定 | accepted |

---

## 实现结果与偏离（2026-10-30）

### 已实现

- 项目创建 + 固定 Demo fixture（世界圣经、4 角色、关系、知识、持有物、
  3 主线、2 伏笔、真相碎片、时间线、book/volume/chapter 目标、计划版本、
  章节/Scene/4 Beat、baseline 快照、分支 #1）。
- Delta 提交内核：咨询锁、幂等 + payload hash、`expected_state_version`、
  字段字典、归属校验、8 类硬规则、CAS 投影、版本递增、章节状态迁移、
  目标汇总、Spec 派生、周期快照。
- 重放与对账：`replay_current`、`replay_as_of(branch_no)`、`reconcile`、
  纯函数投影。
- 回滚：预览、fork 分支、superseded、运行时恢复、章节/正文/Spec 失效、
  审计记录。
- 导演台：会话、4 个确定性选项、ActionContract 过滤、试演、选择/提交、
  自定义输入、reroll。
- 渲染/校审/定稿：渲染门禁、统一网关逐 Beat 渲染、章版本、分块、用量、
  七维校审、问题列表、定稿快照、单拍重渲染与候选拍采纳、润色、过渡拍、
  幂等回放与后台任务轮询、降级标记拦截定稿。
- 冷启动与书架：开书向导（分析 / 市场匹配 / 圣经 / 计划 / 草稿）、书架与续写入口、
  篇幅档位、作者意图。
- 规划与工艺：钩子/爽点/拍子词表与轮换、`must_happen` 覆盖匹配、滚动开卷。
- 辅助面板：伏笔看板、导出（txt/markdown）、模型配置与日志、偏航提示。
- React UI：书架/冷启动、状态面板、导演台、正文与校审、回滚与分支、导出。

### 明确偏离

1. **渲染默认同步**：未安装 Redis/Celery；`?background=true` 用进程内 asyncio 任务，
   进程重启会丢未完成任务。
2. **Fake 只是降级路径**：真实文本来自网关接入的模型；模型不可用时降级到确定性
   Fake，并打 `degraded` 标记、阻止定稿。
3. **`StateView.goal_progress`**：ADR-004 原建议拆出，MVP 保留只读镜像。
4. **`thread.progress` 0–1，`goal.progress` 0–100**：两种刻度并存，
   已在字段字典与前端标注。
5. **回滚只支持当前分支上的目标版本**：不能直接切到其他分支继续写。
6. **`ready_to_render` 未使用**：同步渲染允许 `directing → rendered`。
7. **快照 checksum 降级未实现**：校验字段已写入，失败回退逻辑未接入。
8. **契约细节仍需人工同步**：实体/字段集合已有测试比对，`to_value` 形状与
   规则语义尚未自动生成。
9. **滚动开卷需调用方给完整场拍计划**：模型自动开卷未开放。

### 验证证据

- 后端：`cd backend && .venv/bin/python -m pytest -q` → **222 passed**（无 warning）。
- 静态检查：`make lint` → `ruff check app tests` 与 `npx tsc -b` 均无报错。
- 前端：`cd frontend && npx tsc -b` → 无错误；`npm run build` 通过。
- 真实浏览器：创建项目 → 导演选项 → 试演 → 提交 → 渲染 2164 字 →
  校审 70.6 通过 → 定稿 → 回滚到 v0（新分支 #2、章节 invalidated）→
  渲染被 409 拒绝 → 新 Delta → 重新渲染 v2。
- 数据库：Alembic head `0010`，公共表 43 张，pgvector 0.8.0。

---

## 决策记录维护规则

1. 每个影响数据结构/接口的决策必须有 ADR 编号、状态、背景、决定、后果。
2. `pending` 决策不得被实现代码默默固化；受影响的模块先建接口与测试。
3. 决策变更时新增 ADR 或把旧 ADR 标为 `superseded`，不直接改写历史理由。
4. 与 PRD 冲突时，先更新评审报告，再改 ADR，最后才改 Schema/代码。
