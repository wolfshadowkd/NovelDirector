# 实施计划与实施结果（v0.1 MVP）

> 状态：**P0–P7 已完成到可运行 MVP；P8 未开始**。
> 基准：`docs/review/PRD_SCHEMA_REVIEW.md`、`docs/architecture/DECISIONS.md`、
> `docs/contracts/`。
> 规则：状态正确性优先；不以“代码能编译”代替状态验证；所有验证结果以实际
> 命令输出为准。最后更新：2026-10-27。

---

## 1. 阶段总览

| 阶段 | 目标 | 状态 | 主要交付物 |
|---|---|---|---|
| P0 | 契约冻结 | **完成** | 字段字典、枚举清单、章节状态机、版本/分支语义、ADR 结论 |
| P1 | 环境与数据库基线 | **完成** | PG16+pgvector、Alembic 0001–0010、compose、契约测试 |
| P2 | 状态内核 | **完成** | committer/projector/rules/replayer/reconcile |
| P3 | 回滚与分支 | **完成** | `narrative_branches`、fork 回滚、历史重放 |
| P4 | 呈现与 Spec | **完成（MVP 自动分配）** | Delta 呈现要求、Beat 分配、章渲染门禁 |
| P5 | Director（M2） | **完成（Fake）** | 会话、3 选项（PRD 15.6）、ActionContract、试演、自定义输入草案/确认 |
| P6 | 渲染/校审（M3） | **完成（同步）** | 章版本、逐 Beat 渲染、校审、定稿 |
| P7 | 前端最小闭环 | **完成** | 项目/状态/导演/正文/校审/回滚 |
| P8 | 扩展 | **未开始** | 冷启动、悬疑包、完整循环、伏笔看板、导出 |

---

## 2. P0：契约冻结（完成）

### 交付物

| 计划文件 | 实际文件 | 说明 |
|---|---|---|
| `docs/contracts/delta_field_dictionary.yaml` | 已创建 | 10 个 entity_type、全部合法 field、目标列、`to_value`、CAS、硬规则 |
| `docs/contracts/enums.md` | 已创建 | 24 个 PostgreSQL 枚举与使用位置 |
| `docs/contracts/chapter_state_machine.md` | 已创建 | 合法迁移、渲染/校审/定稿门禁、回滚后的 invalidated |
| `docs/contracts/versioning.md` | 已创建 | `seq`、`state_version`、`branch_no`、plan/正文版本、快照、幂等 |
| 更新 `DECISIONS.md` | 已更新 | D1–D6 结论 + 实现偏离清单 |

### 结论

- P0-01：回滚采用分支谱系，历史可重放。
- P0-02：M1 ↔ Schema 字段冲突通过 additive migration 解决。
- P0-03：规划工件独立版本化；`goal_progress` 只读镜像保留。
- P0-04：呈现校验在章渲染前。
- P0-05：项目归属列 + 复合外键 + 触发器。

### 未完成

- YAML 的 `to_value` 形状/CAS 细节尚未自动校验；实体与字段集合已比对。
- 章节状态机中的 `published` 发布流程仍未开放。

---

## 3. P1：环境与数据库基线（完成）

### 实际环境

| 项 | 目标 | 实际 |
|---|---|---|
| Python | 3.12 | **3.12.15** |
| PostgreSQL | 16 | **16.15**（端口 5433） |
| pgvector | 必需 | **0.8.0** |
| Redis | Celery 依赖 | **未安装**；MVP 同步渲染 |
| Docker | 可选 | CLI 存在；compose 文件已提供，本地验证使用 Homebrew PostgreSQL |

### 交付物

- `infra/compose.yaml`：`pgvector/pgvector:pg16`，端口 `${POSTGRES_PORT:-5433}`，
  健康检查、持久卷；Redis 放在 `async` profile 下，默认不启动。
- `infra/initdb/01-extensions.sql`：pgcrypto、citext、vector。
- 根 `.env.example`、`.gitignore`。
- `backend/alembic.ini`、`backend/migrations/`（0001–0008）。
- `backend/app/db/session.py`：async engine、session、健康检查辅助。
- 测试库 fixture：drop schema/extensions → recreate → Alembic head →
  清理数据保留种子表。

### 完成标准

- 空库执行 `alembic upgrade head` 成功，head=`0008`。
- 公共表 43 张（41 设计表 + `narrative_branches` + `alembic_version`）。
- `/health` 返回数据库、pgvector、分支数、render_mode。
- `pytest` 连接真实 PG16；Redis 缺失不影响同步闭环。

### 设计基线处理

- `docs/schema.sql` 未修改。
- 结构性修正位于 `backend/app/db/contract_fixes.sql`、
  `contract_fixes_0003.sql`、`contract_fixes_0004.sql`、
  `contract_fixes_0005.sql`（`chapter_status` 补 `goal_reached`）、
  `contract_fixes_0006.sql`（`character_relationships.secrets` 默认 `{}`）、
  `contract_fixes_0008.sql`（`projects.author_intent/current_focus`、
  `chapters.length_preset`、`chapter_versions.source`），
  并封装为迁移 0002–0008（0007 为 `projects.setup_state`）。
- 迁移可从空库重复执行；测试 fixture 每次从零重建。

---

## 4. P2：状态内核（完成）

### 交付物

- `backend/app/schemas/contracts.py`：`DeltaDraft`、`DeltaItemIn`、
  `CommitResult`、`StateView`、`ReconcileReport`、回滚/导演/渲染契约。
- `backend/app/services/state/field_dictionary.py`：字段白名单。
- `backend/app/services/state/service.py`：提交事务、幂等、版本、归属校验、
  Spec 派生、目标汇总、周期快照。
- `backend/app/services/state/projector.py`：注册表式写路径与 CAS。
- `backend/app/services/state/rules.py`：8 类规则。
- `backend/app/services/state/replay.py`：纯函数应用、`replay_current`、
  `replay_as_of`、`reconcile`、运行时恢复。
- REST：`/api/projects/{id}/deltas`、`/state`、`/state/replay`、
  `/state/reconcile`。

### 完成标准对照

| 计划验收 | 实际结果 |
|---|---|
| 真实 PG16 建库 + 种子 + 迁移 | 通过（测试 fixture 每次重建） |
| T-RULES：8 类规则正反例 | 核心规则有测试；未做到每类正反例全覆盖 |
| T-REPLAY：混合 Delta + 回滚按版本对账 | 通过（`test_replay_rollback.py`） |
| T-CONC：同键只落一条、版本冲突 409 | 通过 |
| T-ROLLBACK：回滚后旧正文保留、重放对账为空 | 通过 |
| 事务中断不留部分状态 | 依赖单事务；未做故障注入测试 |

### 测试覆盖

`backend/tests/test_state_kernel.py`、`test_replay_rollback.py`、
`test_contracts.py`。

---

## 5. P3：回滚与分支（完成）

- `narrative_branches`：分支号、父分支、fork 版本、原因。
- `rollback_records`：来源/目标分支、受影响章节、Delta 数。
- `preview_rollback`：将 superseded 的 Delta 数、受影响章节/正文版本/循环。
- `execute_rollback`：fork 新分支、superseded、章节 invalidated、正文非当前、
  Spec 失效、运行时恢复、baseline 快照、审计记录。
- `replay_as_of(version, branch_no)`：可按分支查看被放弃历史。
- 门禁：`invalidated` 章节在提交新 Delta 前不能渲染/校审/定稿。

### 未完成

- 从非当前分支直接 fork。
- 快照 checksum 失败时的自动降级重放。
- 回滚说明 Delta（`system_auto`）的独立写入；当前用 `rollback_records` 审计。

---

## 6. P4：呈现与 Spec（完成，MVP 策略）

- `delta_items.presentation_requirement` / `presentation_state`。
- `beat_delta_items` 增加 `project_id`/`chapter_id` 与复合外键。
- `beat_render_specs` 记录 `derived_from_delta_id`、`spec_version`。
- 自动分配：`must_enact`/`may_mention` 落到该章 Scene 的最后一个 Beat。
- 渲染门禁：当前分支所有 `must_enact` 必须已分配且恰有一个 primary enact。
- `offstage` 不进入 Spec。

### 未完成

- 人工/模型驱动的多 Beat 分配与重排。
- `spec_version` 与 `plan_version_id` 的显式绑定（当前只通过 Beat 血缘）。
- 两个 primary、primary 非 enact 等异常分支的专门测试。

---

## 7. P5：Director（完成，Fake）

- 会话：`director_sessions` / `director_turns`。
- 选项：4 个确定性方案（推进主线、角色成长、冲突升级、反转）。
- ActionContract：actors、required_knowledge、referenced_threads、
  target_entities、rule_refs。
- 非法选项在写入 `choice_options` 前被过滤（`passed_filter=false`）。
- 试演：`POST /options/{id}/preview`，不改变状态。
- 选择/提交：`POST /sessions/{id}/select`，透传 `expected_state_version`。
- 自定义输入：只允许目标、时间线、主线进度等安全最小 Delta。
- Reroll：重新生成并记录轮次。

### 未完成

- WebSocket 事件流（当前 REST）。
- 真实模型选项生成与 ActionContract 提取。
- 会话并发冲突的 4003 专用错误码（当前为 409）。

---

## 8. P6：渲染与校审（完成，同步）

- `render_jobs`：幂等键、queued→succeeded。
- `beat_render_runs`：逐 Beat 结果，新增 `chapter_version_id`。
- `chapter_versions`：单章单 current，记录 `state_version`、`beat_map`。
- 正文分块 `chapter_chunks`、用量 `usage_records`。
- 校审：硬检查 + 七维评分，通过线取平台配置。
- 定稿：通过校审 + 当前正文版本 + `chapter_finalize` 快照。

### 完成标准对照

| 计划验收 | 实际结果 |
|---|---|
| 杀 worker 后续跑 | 未实现（同步渲染，无 worker） |
| 重渲染不改变状态 | 通过（只读状态、写版本） |
| 定稿基于当前正文 + 通过报告 | 通过 |
| 报告不跨章/跨项目 | 通过（project_id/chapter_id 复合外键） |

---

## 9. P7：前端最小闭环（完成）

- 技术栈：React 19 + TypeScript + Vite 6，无 UI 库。
- 页面：项目切换/创建、圣经与状态、导演台、正文与校审、回滚与分支。
- 交互：选项生成/试演/确认、自定义输入、渲染/校审/定稿、回滚预览/执行。
- 状态：刷新后从 API 恢复；错误提示可恢复；版本列表缺省不含正文，
  选中版本时再取全文。

### 完成标准对照

| 计划验收 | 实际结果 |
|---|---|
| 真实浏览器端到端 | 通过（创建→导演→渲染→校审→定稿→回滚→再提交→再渲染） |
| 刷新不丢状态 | 通过 |
| 回滚后 UI 明确旧正文保留但不可导出 | 通过（章节 invalidated、版本非当前、渲染 409 提示） |

### 未完成

- 移动端适配、导出、键盘快捷键、i18n。
- 自动端到端测试（当前为手工浏览器验证）。

---

## 10. P8：扩展（进行中 · 核心已完成）

- **冷启动与建书向导（完成）**：
  - 核心创意解析与爆款书名生成 (`POST /api/onboarding/analyze`)
  - 题材基准库匹配与商业性初筛 (`GET /api/onboarding/benchmarks`, `POST /api/onboarding/market-fit`)
  - 设定集（世界规则、势力、人物小传）人机对齐与展开 (`POST /api/onboarding/generate-bible`)
  - 多层级大纲级联生成与黄金三章规划 (`POST /api/onboarding/generate-plan`)
  - 一键实例化入库并初始化 v0 baseline 快照 (`POST /api/onboarding/complete`)
  - 前端 4 步沉浸式 AI 建书向导交互弹窗 (`OnboardingWizardModal.tsx`)
- **拍子微调与多版本重抽（完成）**：
  - Beat 级多风格重生成 (`POST /api/projects/{pid}/chapters/{cid}/beats/{bid}/rerender`，支持紧张刺激、凌厉打斗、台词交锋、极速推进与自定义指令)
  - 历史 Take 镜头库查询与采纳 (`GET /takes`, `PUT /takes/{run_id}/adopt`)
  - 自动重建正文章节并持久化
  - 前端正文与拍子工坊双模式切换 (`BeatStudio.tsx` + `Manuscript.tsx`)
- **伏笔与因果追踪看板（完成）**：
  - 全书伏笔全生命周期追踪（状态、重要级、埋点与解开章节）
  - 超期未收束告警、伏笔回收率统计、真相碎片图谱 (`GET /api/projects/{pid}/foreshadows/board`)
  - 前端可视化伏笔看板 (`ForeshadowBoardModal.tsx`)
- **全书排版与导出系统（完成）**：
  - 出版级标准网文首行缩进排版（首行缩进两全角空格、段间空行、章节规范分块）
  - 预览统计（总字数、章数、人物出场卡）与 TXT / Markdown 格式下载 (`GET /preview`, `GET /download`)
  - 前端全书导出交互组件 (`ExportModal.tsx`)
- **真实模型网关与系统运行日志系统（完成）**：
  - 本地 OpenAI 兼容模型配置与连通性动态测试 (`/api/model-config`)
  - 大模型 Prompt 输入输出全量持久化追踪与审计 (`/api/logs/llm`)
  - 系统核心运行日志查看与过滤 (`/api/logs/system`)
- **后续待扩展**：
  - Celery/Redis 异步渲染与大批量并发任务队列
  - 第三方平台（番茄/起点作者后台）自动排版发布回写对接

---

## 11. Review 修复批次（A–D）

依据 `docs/review/CODE_VS_DESIGN_REVIEW.md` 的结论按批次修复，四批全部完成。

### 批次 A —— P0 内核（状态正确性）

| 项 | 修复 | 位置 |
|---|---|---|
| P0-4 | `review_chapter` 的 `for issue in issues: issues.append(...)` 死循环改为「先收集再插入」 | `services/render.py` |
| P0-1 | 回滚目标早于分支 fork 点直接 422；`replay_branch` 找不到快照且 `fork_state_version>0` 时拒绝用空态重放 | `state/rollback.py`、`state/replay.py` |
| P0-2 | 物品数量语义单点化：`quantity_delta()` 同时供投影与纯函数重放使用；缺失 `quantity` 视为 1，≤0 直接 422 | `state/state_view.py`、`state/projector.py`、`state/service.py` |
| P0-3 | 目标状态派生单点化：`structural_for()` / `goal_status_for()` 共享；`normalize_state` 对账时剔除 plan 派生的 `structural_completion`/`completion_detail` | `state/state_view.py` |

### 批次 B —— P1 呈现与达成度

- 新增 `services/state/presentation.py`：Spec 按章**累积**重算（该章所有 committed Delta 的
  facts），每个 Beat 都有 spec，事实不变则不产生新版本；回滚后按目标版本重新派生。
- `chapter_status` 增加 `goal_reached`（迁移 0005）；目标达成后章节置该状态，
  Director 与 commit 均拒绝继续推进。
- PRD 7.4 双达成：`structural_completion = must_happen 覆盖×0.7 + 场景结构×0.2 + 钩子×0.1`，
  明细写入 `goals.completion_detail`；锁章条件 `≥0.9 且 must_happen 全覆盖`。
- 伏笔统计改用真实枚举（`revealed/closed` 为解决，`planted/reinforced/misdirected` 为未解决），
  并补 `alert_level` 写入。

### 批次 C —— P1 产品可用性

- 引导补 book/volume/chapter 三级 goal 并回填 `chapters.goal_id`；建关系；项目置 `serializing`；
  线程/伏笔文案来自 `world_bible`/`plan`，不再硬编码 demo。
- `_option_specs` 改为完全由 StateView 派生（主角/对手/同伴/主线/伏笔/关系），任意新书都能出 4 个契约合法选项。
- `rerender_beat` 走章节门禁 + 新建 `chapter_version` + 写 `usage_records`；
  `render_params` 反映真实 provider。
- `RuleViolation` 真正抛出；违规标识细分为 `entity_ref` / `contract` 等。

### 批次 D —— P2 观测与一致性

| 项 | 修复 | 位置 |
|---|---|---|
| P2-3 | `analytics_events` 埋点：`option_shown`（每个选项一条）/`option_chosen`/`option_rerolled`/`custom_input`/`chapter_finalized`/`rollback_executed`，与业务同事务 | `services/analytics.py` 及各服务 |
| P2-2 | 成本熔断：`max_render_rounds`（单 Beat 额外 take）、`max_chapter_rerenders`（单章重渲染轮次）、`max_rerolls_per_chapter`/`max_rerolls_per_scene`（重 roll 预算），`chapters/scenes.reroll_count` 真实累加 | `core/config.py`、`services/director.py`、`services/render.py` |
| P2-4 | `validate_action_contract` 批量预载：actor/thread/target 各一条 `IN` 查询，knowledge 一条查询后在内存比对 | `state/rules.py` |
| P2-1 | 错误封装统一为 `{"error": {code, message, details}}`，新增 `VALIDATION_ERROR` 与 HTTP 兜底；前端 `api.ts` 同时兼容旧 `detail` | `app/main.py`、`core/errors.py`、`frontend/src/api.ts` |
| P2-7 | 实体表单一真相：`field_dictionary.ENTITY_TABLE` 为唯一来源，`StateService.ENTITY_LOOKUP` 与规则校验都由它派生 | `state/field_dictionary.py`、`state/service.py`、`state/rules.py` |
| P2-6 | `genre_tags`/`genre_plugin` 取自 `genres` 分类表，不再硬编码 demo 标签 | `services/projects.py` |
| P2-9 | 前端 `invalidated` 章节禁止渲染/校审/定稿/重渲染（`immutable` 统一判定） | `frontend/src/components/Manuscript.tsx` |
| P2-10 | 前端发送 `expected_state_version`（生成选项时的状态版本），版本漂移时提示并禁用提交 | `frontend/src/api.ts`、`frontend/src/components/DirectorDesk.tsx` |

新增回归用例：`backend/tests/test_state_integrity.py`（14 例）与
`backend/tests/test_observability.py`（9 例）。

### 批次 E —— 日志可观测性（用户反馈「大模型输入输出一直为空」）

| 项 | 修复 | 位置 |
|---|---|---|
| 日志面板空白 | `GET /api/logs/llm` 不再只读内存环形缓冲：合并缓冲与 `logs/llm.jsonl` 尾部（反向分块读 `limit*4` 行），按 `id` 去重，保持「缓冲新→旧 + 文件新→旧」顺序，不按秒级时间戳重排 | `core/logging.py` |
| 空输出伪装成功 | `provider=fake` 且无 `fallback_fn` 时状态记 `EMPTY`，`error` 写明原因；前端筛选与徽标同步支持 | `services/model_gateway.py`、`frontend/src/types.ts`、`LogViewerModal.tsx` |
| 测试污染开发日志 | `conftest.py` 把 `LOG_DIR` 指向临时目录，fake 夹具不再写进开发者 `logs/` | `tests/conftest.py` |
| 面板体验 | 刷新后按 `id` 重新定位选中记录；默认不再按当前项目静默过滤（新增「仅当前项目」勾选）；空列表按筛选/项目/文件缺失给出原因；无消息或无输出时给出明确提示 | `frontend/src/components/LogViewerModal.tsx` |

新增回归用例：`backend/tests/test_llm_log_viewer.py`（8 例）。

### 批次 F —— 书架与开书续填（PRD v1.3 §15.3 / §15.4）

依据 `docs/review/PRD_V13_UI_REVIEW.md`，补上「没有书架」这一结构性缺口。

| 项 | 修复 | 位置 |
|---|---|---|
| 书架页缺失 | 新增 `Bookshelf`：卡片/表格双视图、状态徽标、当前章、字数、`v/分支`、最后编辑、一句话卖点、逾期伏笔提示、空状态单卡引导 | `frontend/src/components/Bookshelf.tsx` |
| 默认落地页 | 应用进入即书架；工作台顶栏新增「← 书架」与切书下拉 | `frontend/src/App.tsx` |
| 继续写作 | `GET /resume` 定位当前章（第一个未定稿章，否则最后一章）；`GET .../chapters/{cid}/session` 恢复未结束会话与最后一轮选项，导演台挂载即恢复 | `services/projects.py`、`services/director.py`、`DirectorDesk.tsx` |
| 状态机未接线 | `PATCH /api/projects/{id}` 走 `STATUS_TRANSITIONS`：暂停/恢复/完结/归档，非法迁移 409 | `services/projects.py`、`routes_projects.py` |
| 归档不可逆 | `POST /{id}/restore`：有规划回连载中，无规划回立项中；归档书工作台 404 | 同上 |
| 重命名 | `PATCH {title}` 只改 `projects.title` | 同上 |
| 筛选/排序 | `GET /api/projects?status=&genre=&q=&sort=&include_archived=`，`sort` 白名单 | 同上 |
| 向导可中断续填 | 迁移 `0007` 加 `projects.setup_state`；`POST /api/onboarding/drafts` 先建 `planning` 行，`PUT /{id}/setup` 存步数与草稿；`complete` 复用草稿行并清空 `setup_state` | `migrations/versions/0007_*.py`、`services/onboarding.py`、`OnboardingWizardModal.tsx` |
| 卖点落库 | `analyze.selling_points` 写入 `projects.selling_points`，书架 `COALESCE` 到 `seed_idea` | `services/onboarding.py` |
| 字数缓存失真 | `projects.total_words` 从不维护 → 新增 `touch_project()`，渲染/定稿后按 `SUM(chapters.word_count)` 回填并 bump `updated_at` | `services/common.py`、`render.py` |

新增回归用例：`backend/tests/test_bookshelf.py`（12 例）；契约见
`docs/contracts/project_lifecycle.md`。

明确未做（下一轮）：任务中心（15.14，需异步作业）、版本/分支对比（15.8/15.9）、
圣经升版影响报告（15.7）、模型配置档位化（15.12）、导出范围与留痕（15.11）。

---

## 11b. Review 修复批次（PRD v1.3.2 · G–L）

依据 `docs/review/PRD_V132_REVIEW.md`。六个批次按依赖顺序落地，
核心原则：**先让校验真的会拦，再让规划真的会算，最后才同步文档**。

### 批次 G —— DDL 落点（迁移 0008）

| 列 | 用途 |
|---|---|
| `projects.author_intent` | FR-DIR-13 全书意图 |
| `projects.current_focus` | FR-DIR-13 当前焦点 |
| `chapters.length_preset` | FR-ONB-08 三档，`CHECK IN ('compact','standard','rich')`，默认 `standard` |
| `chapter_versions.source` | FR-REN-05 版本来源：`render/rerender/polish/rollback` |

`app/db/contract_fixes_0008.sql` 全部 `IF NOT EXISTS` + `DROP CONSTRAINT IF EXISTS`，
可重复执行；`migrations/versions/0008_prd_v132_columns.py` 只是执行该脚本。
`docs/schema.sql` 同步补 `chapter_versions.source`。

### 批次 H —— 正文直改真拒绝（FR-REN-05）

| 项 | 修复 | 位置 |
|---|---|---|
| 事实对账空转 | `facts_to_present` 是**对象数组**，旧代码只收 `isinstance(f, str)` → 恒空、`passed` 恒 true。新增 `services/facts.py`：从 `to_value` 抽可读文本做 needle，命中判据为原样包含或字符二元组重合 ≥60%；抽不出文本的事实进 `unverifiable` 并回报 | `services/facts.py` |
| 只提示不拦截 | 删改事实的编辑现在 **422 拒绝**且不落新版本；违规逐条带 `beat_id/beat_seq/field/to_value` | `services/render.py` |
| 按段落切片误杀 | 改为对**整篇**比对（作者合并/拆分段落会让段落与 Beat 错位），违规仍归属到拥有该事实的 Beat | 同上 |
| 来源可追溯 | 新版本写 `source='polish'`，`render_params.source='manual_edit'`；`beat_rerender` 写 `source='rerender'` | 同上 |
| 前端文案 | 被拒时不再提示「已保存」，改为「修改被拒」+ 逐条列出缺失事实并保持编辑态 | `Manuscript.tsx` |

### 批次 I —— 篇幅档位（FR-ONB-08）

| 项 | 修复 | 位置 |
|---|---|---|
| 单一事实源 | 新增 `services/length.py`：`beat_plan(min,max,preset)` → 目标字数 / 拍数 / 每拍预算；`word_guide()` 供 Narrator prompt | `services/length.py` |
| 拍数写死 | Planner prompt 的细纲样例与兜底大纲都由 `_plan_chapters(beat_count)` 生成，首拍 setup、收尾 cliffhanger | `services/onboarding.py` |
| 死分支 | 删掉读 `word_target_level`（不存在的列）的档位分支，档位名统一为 `compact/standard/rich` | `services/render.py` |
| 硬校验架空 | `chapter_length` 改由服务端算并覆盖模型自报值，区间只认 `platform_profiles`；`fake_llm` 里 `hard:false` 的 1800–4000 假区间删除 | `render.py`、`fake_llm.py` |
| fake 数据不自洽 | `render_beat` 填充目标从固定 520 字改为每拍预算（否则 6 拍章冲到 3200 字超出上限） | `fake_llm.py` |
| 可改档 | `PATCH /api/projects/{pid}/chapters/{cid}` 仅未定稿可改，返回 `needs_rerender`；导演台章头加档位切换 | `routes_render.py`、`DirectorDesk.tsx` |

### 批次 J —— 作者意图控制面（FR-DIR-13）

| 项 | 修复 | 位置 |
|---|---|---|
| 无落点 | `GET/PATCH /api/projects/{pid}/intent`，保存即生效、不升版 | `routes_projects.py`、`services/projects.py` |
| 不注入上下文 | Director 选项生成 / 试演 / 自定义输入三个 prompt 都拼 `_intent_block()` | `services/director.py` |
| 界面 | 状态页可编辑（两个 textarea + 保存）；导演台章头常驻显示 | `StatePanel.tsx`、`DirectorDesk.tsx` |

### 批次 K —— 偏航软提示（FR-DIR-14）

| 项 | 修复 | 位置 |
|---|---|---|
| 无任何实现 | 新增 `services/drift.py`：`detect_drift()` 比对本章规划（must_happen/场景目标/拍子摘要），偏离点占比 ≥50% 时给提示，带规划原文，`ignorable=True`，**永不抛错** | `services/drift.py` |
| 不拦截 | 结果挂在 `CommitResult.drift_hint`，提交照常成功 | `state/service.py` |
| 忽略留痕 | `POST /chapters/{cid}/drift/ignore` → `analytics_events.drift_hint_ignored`；提交时写 `drift_hint_shown` | `routes_state.py`、`services/analytics.py` |
| 界面 | 导演台红色软提示条：偏离点 + 可展开规划原文 + 「忽略并继续」 | `DirectorDesk.tsx` |

### 批次 L —— 规划钩子兑现 + 校审三层分栏（15.8）

| 项 | 修复 | 位置 |
|---|---|---|
| 钩子来源读错列 | `chapters` 没有 `hook_text` 列，改为读 `goals.promised_payoff` / `hook_type` | `services/render.py` |
| 第二层缺固定检查项 | `text_checks.hook_payoff = {planned_hook, hook_type, present, evidence, hard:false}`；未兑现时生成一条 high 级问题单（含规划原文） | 同上 |
| 三层分栏 | 校审面板拆为「① 硬校验（拦截定稿）/ ② 文本校验 + 问题单 / ③ 七维评分（标注量表 0–10 与 0–100）」 | `Manuscript.tsx` |

新增回归用例：`tests/test_chapter_length.py`（4 例）、
`tests/test_intent_and_drift.py`（3 例）、`tests/test_review_layers.py`（2 例），
并在既有用例中收紧三处恒真断言（`facts_check.total_facts >= 0`、
`len(issues) == 2` 的前置条件、`len(beats) == 4`）。

### 批次 M —— §11.3 四项遗留（2026-10-27）

| 项 | 修复 | 位置 |
|---|---|---|
| 衔接拍子管线断言（#11） | ① `_presentation_beat` 排除 `beat_type='transition'`：衔接拍子按「本章 seq+1」挂在场景末尾，正是「本场最后一个 Beat」的默认落点，此前下一笔 Delta 会把事实挂到它身上并覆盖掉 `focus`；② `rebuild_beat_specs` 遇到衔接拍子带事实时抛 `HARD_VALIDATION_FAILED`（422），不再静默渲染；③ 衔接拍子的 Spec 由 `_write_transition_spec` 保留，不被每轮重建覆盖；④ `create_transition_beat` 与重建路径共用 `presentation.transition_spec()`，两处定义不可能分叉 | `services/state/presentation.py`、`services/render.py` |
| Planner 注入作者意图（#17） | `generate_story_plan` 增加 `project_id`，读 `projects.author_intent/current_focus` 并把「作者意图（优先于通用套路）」放在提示词最前、篇幅约束之前；`OnboardingPlanGenerateRequest.project_id` 透传；向导在规划步带 `length_preset` + `project_id`。兜底模板是固定文本，读不懂意图，代码里明说不假装懂 | `services/onboarding.py`、`schemas/contracts.py`、`routes_onboarding.py`、`OnboardingWizardModal.tsx` |
| 文档 DDL 与真库漂移（附录 A） | 补齐 20 张表缺列 + `narrative_branches` 整表 + 2 个枚举类型 + `chapter_status`/`delta_source` 取值；文档在空库上可一次跑通（42 表）；新增契约测试逐表/列/类型/枚举比对真库，解析器失效时下限断言先失败 | `docs/schema.sql`、`tests/test_schema_doc_contract.py` |
| 偏航阈值标定（#4） | `drift_ratio` / `drift_match_threshold` / `drift_new_entity_threshold` 移入 `Settings`，模块内不留第二份默认值；`drift_hint.threshold` 回报本次标准并落进 `drift_hint_shown`；标定方法写进 ADR-018（用 shown/ignored 比值调阈值） | `core/config.py`、`services/drift.py`、`tests/test_drift_calibration.py` |

规划子视图的篇幅档位：向导第 3 步新增档位选择器（精简/标准/丰满），
随 `generate-plan` 与 `complete` 一并提交，落 `chapters.length_preset`。

---

## 11c. 导演台交互链路修复（D1–D6，2026-10-28）

依据 `docs/review/DIRECTOR_DESK_REVIEW.md`。触发点是「导演台的整个交互流程是乱的」：
表面看是排版问题，实际是**数据不真**——选项文案与提交的 Delta 是两套东西、
自定义输入把作者原话写成主角目标、轮次号被 reroll 污染。

| 批次 | 修的东西 | 关键改动 | 位置 |
|---|---|---|---|
| D1 | 自定义推进链路 | 新增 `services/director_context.py`：出选项与 DeltaExtractor 共用同一份状态上下文（主角/配角/关系/剧情线/伏笔/持有物/本章 must_happen/最近提交/上一批选项）与实体白名单；自定义 prompt 明确禁止把作者原话抄进 `current_goal`，输出 ≤4 条 item；模型返回 `{state_delta:{items}}` 等包装层可容忍，形状仍不对则 422 并带 `details.raw`——**不再静默落桩**；拆 `/custom/draft`（人话预览 + 字段级违规）与 `/custom/commit`；作者原话存 `state_deltas.user_custom_input` | `director.py`、`director_context.py`、`schemas/contracts.py`、`services/state/service.py`、`fake_llm.py` |
| D2 | 选项上下文与契约 | 每个选项自带 `items` + `action_contract`，删掉 `baseline[i % len]` 的模板配对；过滤改用选项自己的契约跑 `validate_action_contract`（不再从 `predicted_delta` 反推），缺契约不交付；被过滤的不上屏但保留「已过滤 N 项」（`GET /sessions/{id}/filtered`）；六维分数按 PRD 7.3 权重合成 `total` 并降序排序，`weights_version` 随结果返回 | `director.py`、`routes_director.py` |
| D3 | 闸门与完成度 | `conclude_session` 不再伪造 `structural_completion=1.0`/`progress=100`，改记 `completion_detail.manual_conclude`（含收束时点的完成度与覆盖率）；新增 `render_gate_report()` 与 `GET /chapters/{id}/render-gate`，返回 `missing` 清单、must_happen 覆盖、hook 计划；结构检查只在章节已进入 `directing`/`goal_reached` 时生效，`outlined` 章节仍可直接渲染（演示路径）；`MAX_REROLLS_PER_CHAPTER` 4 → 5，超限业务码 `4001` 并带 `remaining` | `director.py`、`render.py`、`routes_render.py`、`core/config.py`、`core/errors.py`、`Manuscript.tsx` |
| D4 | 接口版本 + 单一写入口 | `/options`、`/reroll` 从裸数组改为信封 `{options, filtered_count, state_version, round_no, turn_no, turn_id, degraded, dropped, reroll_budget}`，前端不再猜版本；`director_turns.round_no`（迁移 0009）分离「生成批次」与「推进轮次」（ADR-021）；`_open_turn` 对 session 行加 `FOR UPDATE`；提交时用 `turn.expected_state_version` 做乐观锁；新增 `hooks/useDirectorSession.ts` 作为唯一写入口，`useEffect` 不再按 `stateVersion` 触发 | `routes_director.py`、`api.ts`、`types.ts`、`useDirectorSession.ts`、`DirectorDesk.tsx` |
| D5 | 三栏 + 场景脚本卡 | 导演台改三栏（左目标树/伏笔预警、中推进流水、右双模式含 3 张选项卡 + 内联自定义输入）；新增 `GET /chapters/{id}/script-cards`（场景 → Beat → 当前 Spec 的事实/顺序/禁写）与 `PATCH /beats/{id}/spec`（校验 `presentation_order` 必须等于该 Beat 现有 `delta_item_id` 集合）；试演走进程内缓存 + 超时降级（`preview_timeout_seconds`/`preview_cache_seconds`），前端回填前校验 `stagedOption.id` 是否仍是当前选项，过期响应直接丢弃 | `render.py`、`routes_render.py`、`DirectorDesk.tsx`、`styles.css` |
| D6 | 观测 | 事件补 `round_started`/`option_previewed`/`round_committed`；`usage_records.round_no`（迁移 0010）让「一轮花了多少」可对账，导演台调用不再漏账；日志面板按轮分组、每条显示 `round_no` | `analytics.py`、`model_gateway.py`、`core/logging.py`、`LogViewerModal.tsx` |

**必须同步改的测试**：`test_director_multi_turn_flow.py`（`turn_no` → `round_no` 语义）、
`test_manual_session_conclude_unlocks_render_gate`（完成度不被篡改 + 闸门显式越权）、
新增 `test_custom_input_schema.py`、`test_director_prompt_state.py`、`test_director_desk_api.py`。

---

## 11d. 商业对标「模板回声」（2026-10-28 晚，用户反馈）

**现象**：开书向导第 2 步「对标作品」整块是空话 —— 节奏指导写着「前三章节奏安排与
核心冲突爆发节奏建议」，爽点周期写着「爽点兑现周期建议（例如：…）」，三条避坑是
「避坑预警1/2/3」，创新可行度恒为 85 分。

**根因**（三层）：

1. **骨架写的是字段说明**。`evaluate_market_fit` 的 JSON 骨架里，示例位置填的是
   「前三章节奏安排与核心冲突爆发节奏建议」这类**人话说明**，模型把它们当正文逐字
   照抄。日志 `logs/llm.jsonl` 15:12:25 的 `raw_content` 与骨架字节相同（连 `85`、
   「商业化提升建议1」都照搬）。同一份构思在 15:33:56 那次却给了真内容 —— 说明这是
   抽卡，不是模型能力问题。与 ADR-020 修世界观时是同一类错误，当时漏了这个函数。
2. **校验只看键在不在**：`if "pace_advice" in parsed_json` 就放行，占位符直接上屏。
3. **标杆选错题材**：项目是 `time_loop` + `qidian`，而 `benchmark_works` 的
   `time_loop` 只有番茄的《十日终焉》，兜底 `WHERE platform_id=:p LIMIT 1` 又**没有
   ORDER BY**，于是抓到起点表里任意一行《诡秘之主》（suspense）。prompt 接着告诉
   模型「参考其特点：22 条序列魔药晋升体系」—— 末世回溯的书被要求对标蒸汽朋克。

附带发现：`suggestions` 接口一直返回，但界面从不渲染；开书向导的 4 次模型调用
**完全没有记账**（`usage_records` 里 node 一栏从来没有 onboarding），因为路由的
`get_session` 不 commit，模型调用后没人提交，那一行被回滚掉了。

**修复**：

| 项 | 改动 | 位置 |
|---|---|---|
| 骨架 | 全部换成 `<...>` 占位符，并把 6 条硬要求写进提示（逐章写第 1/2/3 章、章末钩子、爽点给章距数字、毒点要点到本书的人物/代价、分数与结论一致、建议可执行），明确「禁止照抄本提示里的任何一句话」 | `services/onboarding.py::_market_fit_prompt` |
| 自检 | 新增 `_market_fit_problems()`：回声标记、残留占位符、`pace_advice` < 40 字、`payoff_cycle` 缺数字、毒点 < 3 条或重复或过短、`innovation_score` 非 0-100 整数 | 同上 |
| 重试 | 命中问题 → 把问题点回灌定向重试一次；**解析失败（JSON 被截断）也算脏**，一并重试 | 同上 |
| 上限 | `max_tokens` 1400 → 2600。中文长文本 + JSON 包装，1400 会把 JSON 截在字符串中间，`parsed_json` 为 null，表现为「模型明明写了却走了兜底」 | 同上 |
| 兜底 | `_fallback_market_fit()` 按题材分（time_loop / apocalypse / suspense / xianxia / 通用），`degraded=True`、`innovation_score=None` | 同上、`schemas/contracts.py` |
| 标杆选择 | 顺序改为「作者自选 → 同平台同题材 → **同平台近题材（按题材信号词排序）** → 同题材跨平台 → 跨平台近题材 → 任意」，每步都带 `ORDER BY`；返回 `benchmark_match` | 同上、`_GENRE_NEIGHBORS`/`_GENRE_SIGNAL_TAGS` |
| 借多少 | `benchmark_match != exact` 时 prompt 明确「只借节奏结构，严禁套用它的设定与名词」 | 同上 |
| 前端 | 渲染 `suggestions`；兜底态显示「模型未返回可用结果 + 这是题材模板」；分数为空显示「未评估」；显示匹配度标签；新增「重新生成」按钮 | `OnboardingWizardModal.tsx`、`types.ts` |
| 记账 | 4 个 onboarding 调用改为 `node="onboarding"` + `session`/`user_id`，并在调用后显式 `commit` | `services/onboarding.py::_commit_usage`、`routes_onboarding.py` |

**实测**（同一份末世/时间循环构思，真实模型 Qwen3.6，打 `/api/onboarding/market-fit`）：

- 对标从《诡秘之主》变为**《宿命之环》**，`benchmark_match=platform_other_genre`
  （起点没有 time_loop 种子，退到同平台近题材后按「循环」信号词选中它）；
- `degraded=false`，节奏指导落到具体人物与章末钩子（「林深在废墟中惊醒，怀表指针
  逆时针跳动，陈默的尸体倒在血泊中」/「第 3 章：林深发现怀表背面刻着『代价』」）；
- 爽点周期给出「小爽点每 2 章一次、大高潮每 6 章一次」并各带例子；
- 三条毒点各不相同且都指向本书的「回溯代价 / 重复叙事 / 能力无敌」；
- `usage_records` 出现 `node=onboarding`、`prompt_template=onboarding_market_fit`。

> 未采纳「给起点补一条 time_loop 种子」这个方案：那是为了凑匹配而给作品编题材，
> 不如让选择逻辑按信号词判断来得诚实。跨平台/近题材的匹配度会通过
> `benchmark_match` 显式告诉作者，前端也会打标签。

**新增测试**：`tests/test_market_fit_prompt.py`（10 项）——骨架无示例正文与写死分数、
跨题材时的借用约束、回声被判脏、干净输出通过、缺章距/重复毒点被判脏、
起点 time_loop 选到《宿命之环》而非《诡秘之主》、同题材优先、选择确定性、
兜底按题材分且 `degraded=True`/不打分。

---

## 12. 测试矩阵与实际结果

| 层级 | 内容 | 状态 |
|---|---|---|
| 契约 | 迁移 head、表数、枚举/Pydantic 一致、种子 | 通过 |
| 单元 | 字段字典、CAS、规则、目标汇总、纯函数重放 | 通过 |
| 集成 | 真实 PG16：提交、幂等、版本冲突、回滚、渲染门禁 | 通过 |
| 可观测性 | 日志接口跨进程重启可读、去重、过滤、`EMPTY` 空输出 | 通过 |
| 界面契约 | 书架派生字段、筛选/排序、项目状态机、归档恢复、向导续填、会话恢复 | 通过 |
| 恢复 | 事务中断、快照损坏、worker 重抢 | 未做 |
| LLM 契约 | JSON Schema、Prompt 版本、失败重试 | 未接入 |
| E2E | API 冒烟 + 浏览器手工闭环 | 通过 |

### 实际命令与结果

```bash
# 后端
cd backend
.venv/bin/python -m pytest -q
# 125 passed, 2 warnings in ~12.6s（2026-10-28，D1–D6 + 商业对标修复后）

# 前端
cd frontend
npm run build
# tsc -b && vite build 成功
```

> 警告是 Starlette 对 `HTTP_422_UNPROCESSABLE_ENTITY` 的弃用提示，不影响功能。
> 未运行压力测试、故障注入、真实模型测试。
>
> 2026-10-28 补记：世界观生成的「模板回声」问题已修（ADR-020），并**用真实模型
> 实测**过同一份末世创意核心 —— 产出为「时之回溯规则 / 表针微颤·指针逆行·
> 时空叠影·因果重构」，配角是创意核心里那位牺牲的好友，不再是「灵枢境界 +
> 家族联姻」。这一步的验证方式不是单测，是打 `/api/onboarding/generate-bible`
> 与 `/api/onboarding/generate-plan` 看真实返回。

### 文档 DDL 可执行性

```bash
psql -d <空库> -v ON_ERROR_STOP=1 -f docs/schema.sql   # 一次跑通，42 张表
```

---

## 13. 已知风险与下一步

1. **同步渲染的吞吐**：所有请求串行在 API 进程内；接入 worker 前不适合多用户。
2. **字段字典仍需人工同步 `to_value` 形状**：实体表已单点化
   （`field_dictionary.ENTITY_TABLE`，由 `tests/test_observability.py` 守住），
   字段集合有测试比对；`to_value` 形状/CAS 仍靠人工同步，建议加代码生成。
3. **Fake LLM 的乐观偏差**：校审分数固定，不能代表真实模型质量。
4. **回滚跨分支**：当前只能回滚当前分支历史；旧分支只读。
5. **快照校验**：checksum 写入但未参与重放降级。
6. **时间循环**：只有时间线事件带 `loop_iteration`，Scene/Beat 尚未建模。
7. **发布链路**：`published` 状态与平台回写未实现。

建议下一阶段顺序：真实 ModelGateway 契约 → Celery/Redis 渲染 →
故障注入/压测 → 跨分支回滚 → 导出与发布。
