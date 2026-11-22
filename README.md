# NovelDirector

状态优先的 AI 网文共创平台。**正文是叙事状态的渲染产物**：LLM 只提议与渲染，
确定性引擎负责约束、记账、校验与回放。改剧情先改状态，再重新渲染。

> 当前版本：**v0.2 架构重构**（2026-11-12 更新）。
> 开书改为四道服务端确认门（内核 → 圣经 → 初始状态 → 规划与契约），章节写作改为
> Spec → 事实草案 → 正文 → 正典提交的流水线；每段可单独重跑，blocking 只由确定性
> 检查产生。书架、导演台、状态重放与回滚、逐 Beat 渲染、域审校、定稿、伏笔证据链、
> 导出与 React 工作台均保留。
>
> LLM 走统一网关（`app/services/model_gateway.py`）：可接本地 Ollama/vLLM 或任意
> OpenAI 兼容端点，模型不可用时按 `LLM_FALLBACK_TO_FAKE` 降级到确定性 Fake。
> 降级渲染会在正文版本上打 `render_params.degraded` 标记，并在定稿时被拦下。
> 渲染默认同步执行，也可用 `?background=true` 走进程内后台任务；仍未接入 Redis/Celery。

---

## 1. 核心不变量

1. `state_deltas` / `delta_items` 是事实源；`state_snapshots` 只是缓存。
2. 只有 `StateService` 的投影器写运行时状态；LLM 不直接写库。
3. 每个 Delta 在项目内幂等（`(project_id, idempotency_key)` + payload hash）。
4. 同项目写操作用 `pg_advisory_xact_lock` 串行化，并用
   `expected_state_version` 做乐观锁。
5. 每个 `must_enact` Delta item 在渲染前必须恰好分配到一个 primary Beat。
6. 回滚 fork 新分支，旧 Delta 标 `superseded` 但不删除；旧正文版本保留为非当前。
7. 定稿后正文与状态冻结；要改剧情只能回滚。
8. 降级（Fake 兜底）或空输出的渲染不得定稿；采纳单拍只会追加新版本，不改写历史。

详细契约见 [`docs/产品系统设计文档-v2.0.md`](docs/产品系统设计文档-v2.0.md)（唯一设计文档），
数据结构以 [`docs/schema-v2.sql`](docs/schema-v2.sql) 为唯一事实源。

---

## 2. 技术栈

| 层 | 选型 |
|---|---|
| 后端 | Python 3.12、FastAPI、Pydantic v2、SQLAlchemy 2.0 async、Alembic |
| 数据库 | PostgreSQL 16 + pgvector 0.8 |
| 前端 | React 19、TypeScript 5.8、Vite 6（无 UI 库） |
| 渲染 | 经统一网关调用 LLM（本地 / OpenAI 兼容 / dev 确定性 Fake），逐 Beat 渲染；可同步或进程内后台执行 |
| 队列 | 未启用 Celery/Redis；`render_jobs` 按队列语义建模，支持幂等重放与状态轮询 |

---

## 3. 仓库结构

```text
NovelDirector/
├── backend/
│   ├── app/
│   │   ├── api/                 # projects / state / director / render 路由
│   │   ├── core/                # 配置、错误、日志、dev auth
│   │   ├── db/                  # 设计基线 DDL + contract fixes
│   │   ├── schemas/             # Pydantic 契约
│   │   └── services/
│   │       ├── state/           # committer / projector / rules / replay / rollback
│   │       ├── arch_v2/         # 架构 v2：四道开书门 + Spec/Delta/Render/Canon
│   │       ├── director.py      # 会话、选项、试演
│   │       ├── director_context.py  # 上下文装配（状态 + 钩子 + must_happen）
│   │       ├── render.py        # 渲染、校审、定稿、采纳
│   │       ├── craft.py         # 钩子 / 爽点 / 拍子词表与轮换
│   │       ├── planning.py      # 冷启动规划与滚动开卷
│   │       ├── onboarding.py    # 冷启动分析、圣经/计划生成
│   │       ├── model_gateway.py # 统一 LLM 网关（含 Fake 降级）
│   │       ├── fake_llm.py      # 确定性降级文本与评分
│   │       ├── export.py        # 导出预览与下载
│   │       └── projects.py      # 项目创建 + Demo fixture
│   ├── migrations/              # Alembic 0001–0027
│   └── tests/                   # 606 个测试
├── frontend/
│   └── src/                     # App、书架、开书四步、导演台、正文、状态、回滚、导出
├── docs/
│   ├── 产品系统设计文档-v2.0.md   # 唯一设计文档（含 .pdf 版）
│   └── schema-v2.sql            # 数据结构唯一事实源（66 表，空库可执行）
├── infra/
│   ├── compose.yaml             # pgvector/pg16 + 可选 Redis
│   └── initdb/                  # 扩展初始化
├── .env.example
└── README.md
```

---

## 4. 快速开始

### 4.0 一键启动（推荐）

在项目根目录下直接运行（会自动检查 `.env`、拉起数据库、跑迁移并同时启动前后端）：

```bash
make dev
# 或者
bash dev.sh
```

按 `Ctrl+C` 即可同时优雅停止前后端服务。

---

### 4.1 方式 A：Docker 提供数据库

```bash
cp .env.example .env
docker compose -f infra/compose.yaml up -d
```

`infra/compose.yaml` 启动 `pgvector/pgvector:pg16`，默认映射到
`127.0.0.1:5433`，库/用户/密码均为 `noveldirector`。`.env.example` 已匹配。
Redis 仅在需要异步实验时启动：

```bash
docker compose -f infra/compose.yaml --profile async up -d
```

### 4.2 方式 B：使用本机 PostgreSQL 16 + pgvector

```bash
# macOS / Homebrew 示例
brew install postgresql@16 pgvector
/opt/homebrew/opt/postgresql@16/bin/pg_ctl \
  -D /opt/homebrew/var/postgresql@16 -o "-p 5433 -k /tmp" start
createdb -h /tmp -p 5433 noveldirector
createdb -h /tmp -p 5433 noveldirector_test
psql -h /tmp -p 5433 -d noveldirector -c \
  "CREATE EXTENSION IF NOT EXISTS pgcrypto; CREATE EXTENSION IF NOT EXISTS citext; CREATE EXTENSION IF NOT EXISTS vector;"
```

然后按本机用户修改 `.env` 中的两个数据库 URL，例如：

```dotenv
DATABASE_URL=postgresql+asyncpg://sean@127.0.0.1:5433/noveldirector
DATABASE_URL_SYNC=postgresql+psycopg2://sean@127.0.0.1:5433/noveldirector
```

### 4.3 后端

```bash
cd backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# 根目录 .env 由 app/core/config.py 自动加载；backend/.env 可覆盖
alembic upgrade head
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

验证：

```bash
curl -s http://127.0.0.1:8000/health
# {"status":"ok","database":"ok","pgvector":"0.8.0","branches":1,
#  "render_mode":"local","model":"qwen2.5:7b","worker":"inline"}
```

`render_mode` 直接反映当前生效的 provider（`fake` / `local` / `openai_compatible`
或 `.env` 里的自定义名）；`model` 是默认模型，可在运行期通过
`PUT /api/system/model-config` 覆盖。

API 文档：<http://127.0.0.1:8000/docs>

### 4.4 前端

```bash
cd frontend
npm install
npm run dev
```

打开 <http://127.0.0.1:5173>。Vite 把 `/api` 与 `/health` 代理到
`127.0.0.1:8000`；如需指向其他后端，设置 `VITE_API_BASE`。

### 4.5 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://sean@127.0.0.1:5433/noveldirector` | FastAPI/SQLAlchemy |
| `DATABASE_URL_SYNC` | `postgresql+psycopg2://sean@127.0.0.1:5433/noveldirector` | Alembic |
| `AUTH_MODE` | `dev` | `dev` 固定使用种子用户 |
| `DEV_USER_ID` | `00000000-0000-0000-0000-000000000001` | dev 用户 |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | 逗号分隔 |
| `MAX_DELTA_ITEMS` | `50` | 单 Delta 上限 |
| `MAX_RENDER_ROUNDS` | `2` | 预留 |
| `SNAPSHOT_EVERY_VERSIONS` | `20` | 周期快照间隔；`0` 关闭 |
| `LOG_DIR` | `<repo>/logs` | 日志目录。相对路径按**仓库根目录**解析，与启动目录无关 |
| `LLM_PROVIDER` | `local`（`.env.example`） | `fake` / `local` / `openai_compatible`；非 `fake` 走 OpenAI 兼容协议 |
| `LLM_BASE_URL` | `http://127.0.0.1:11434/v1` | 本地模型端点 |
| `LLM_MODEL` | `qwen2.5:7b` | 默认模型 |
| `LLM_DIRECTOR_MODEL` / `LLM_ACTOR_MODEL` / `LLM_NARRATOR_MODEL` / `LLM_REVIEWER_MODEL` | 空 | 按节点覆盖模型 |
| `LLM_TIMEOUT` / `LLM_TEMPERATURE` / `LLM_MAX_TOKENS` | `60.0` / `0.7` / `2048` | 生成参数 |
| `LLM_FALLBACK_TO_FAKE` | `true` | 模型不可用时降级到确定性 Fake（降级渲染会标记 `degraded` 并阻止定稿） |
| `VITE_API_BASE` | 空 | 前端 API 前缀 |

加载优先级：进程环境变量 > `backend/.env` > 根 `.env` > 代码默认值。

---

## 5. 迁移与数据库

```bash
cd backend
alembic current          # 0027 (head)
alembic upgrade head
alembic downgrade -1     # 仅本地开发使用
```

| 迁移 | 内容 |
|---|---|
| `0001_baseline` | `docs/schema.sql` 基线（41 表 + 种子） |
| `0002_contract_fixes` | 分支表、规划血缘、运行时字段、呈现状态、复合外键、幂等/成本字段 |
| `0003_trigger_fixes` | `item_holdings` 归属修正、append-only 例外 |
| `0004_timeline_trigger_fix` | 允许创建型 timeline item 先于实体写入 |
| `0005_chapter_goal_reached` | 章节状态机新增 `goal_reached` |
| `0006_relationship_secrets_object` | `relationship.secrets` 改为 JSON 对象 |
| `0007_bookshelf_setup_state` | 书架：`projects.setup_state` + 排序索引 |
| `0008_prd_v132_columns` | PRD v1.3.2：作者意图、章节篇幅档位、正文版本来源 |
| `0009_director_rounds` | 导演台多轮：`round_no`、选项来源 |
| `0010_usage_round` | 用量记录归属到导演轮次 |
| `0011_project_purge` | 彻底删除已归档小说：append-only 触发器的显式逃生阀 |
| `0012_narrativeos_p0` | NarrativeOS v3.2 P0：独立契约、T=0 运行时基线、豁免、Canon 事件类型、定稿记录、outbox |

上表只记到 `0012`。之后的迁移把库整体对齐到《产品系统设计文档 v2.0》：

| 迁移 | 内容 |
|---|---|
| `0013_gate_results` | 门禁结果落成可引用制品（三态判定） |
| `0014_story_kernels` | 故事内核独立成表 |
| `0015_kernel_fields_v2` | 内核字段按 v2.0 口径调整 |
| `0016_schema_v2_align` | 全库对齐 `schema-v2.sql` |
| `0017_kernel_to_projects` | 内核并入 `projects` 当前值，门禁放开为字符串 |
| `0018_contract_to_bible` | 契约并入圣经，`narrative_contracts` 退场 |
| `0019_baseline_to_genesis` | 运行时基线收敛为 Genesis 快照 |
| `0020_must_present` | 呈现义务收敛为一个布尔 |
| `0021_narrative_dual_track_and_working_state` | 叙事意图与事实状态双轨：`narrative_arcs`、章节工作态沙盒、`beat_plans`、`choice_options.dramatic_intent` |
| `0022_kernel_document` | 故事内核文档化（字段包装 `{value,status,source}`） |
| `0023_contract_document` | 契约文档化：两段编译（baseline / structural）与判定器绑定 |
| `0024_opening_conditions` | 开局条件独立成文档（「故事从哪一刻开始」） |
| `0025_genesis` | 初始状态独立成文档：域清单、未决项、确认门 |
| `0026_narrative_architecture` | 叙事架构：主线/支线、因果链、结局要求 |
| `0027_architecture_v2` | 架构 v2：`story_bibles`、`canon_events`、`delta_drafts(+items)`、`chapter_specs`、`validation_runs`、`dependency_edges`、`unknown_items`、`foreshadow_events`、`canon_commits`；`projects.bible_version`；`foreshadows` 扩列；`foreshadow_state` 增 `planned` |

当前 head 是 `0027`。公共 schema 共 **66 张表**（`alembic_version` 另计），与
`docs/schema-v2.sql` 逐列一致；`narrative_contracts` / `runtime_baselines` /
`story_kernels` 已在 0018–0019 退场。

`0027` 的十张新表分三层，别混着读：

| 层 | 表 | 谁是权威 |
|---|---|---|
| 上游文档 | `story_bibles` | 每次写入都是新版本；只有确认才推进 `projects.bible_version` |
| 事实层 | `canon_events`、`canon_commits` | 事实权威仍是 `state_deltas` + `delta_items`（append-only）；`canon_events` 只是已提交事实的语义索引 |
| 工作态 | `delta_drafts`、`delta_draft_items`、`chapter_specs`、`validation_runs` | 可重跑、可丢弃；只有提交才写事实层 |
| 派生索引 | `dependency_edges`、`unknown_items`、`foreshadow_events` | 可重建，**永不阻断**提交 |

0012 引入的 4 张运行时表逐一对应 v3.2 的四条不变量（前两张已在 v2.0 中并走）：

| 表 | 守什么 | 现状 |
|---|---|---|
| `narrative_contracts` | 契约是**尺子**：版本化、四档强度、只有 `confirmed` 参与闸门 | 0018 并入圣经 |
| `runtime_baselines` | 运行时是**投影**：T=0 基线不可变、带校验和与归约器版本 | 0019 收敛为 Genesis |
| `gate_waivers` | 豁免是**一等制品**：规则、范围、理由、批准人、过期时间一个都不能少 | 保留 |
| `chapter_finalizations` | 定稿是**原子**：正文版本、Canon 版本、基线/契约版本、闸门结果与豁免快照同事务 | 保留 |


---

## 6. 测试

```bash
cd backend
.venv/bin/python -m pytest -q
```

最近一次运行结果（2026-11-12）：**606 passed in 63.2s**。

测试使用独立数据库 `noveldirector_test`。fixture 会执行：

1. drop `vector`/`citext`/`pgcrypto` 扩展与 `public` schema；
2. 重建 schema 与扩展；
3. `alembic upgrade head`；
4. 每个测试前后 TRUNCATE 业务表（保留 `alembic_version`、`genres`、
   `platform_profiles`、`users`）。

> 请勿把 `noveldirector_test` 指向生产库；fixture 会清空 schema。

如测试库凭据不同，通过环境变量覆盖（这些变量由测试直接读取，不经过 `.env`）：

```bash
export TEST_DATABASE_URL='postgresql+asyncpg://noveldirector:noveldirector@127.0.0.1:5433/noveldirector_test'
export TEST_DATABASE_URL_SYNC='postgresql+psycopg2://noveldirector:noveldirector@127.0.0.1:5433/noveldirector_test'
```

前端构建：

```bash
cd frontend
npm run build     # tsc -b && vite build
npm run preview
```

静态检查（后端 ruff + 前端类型）：

```bash
make lint         # 等价于 ruff check app tests && npx tsc -b
```

---

## 7. API 概览

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/health` | 数据库、pgvector、分支数、渲染模式与模型 |
| `GET` | `/api/genres` | 类型种子 |
| `GET` | `/api/platforms` | 平台配置（含校审通过线） |
| `GET` | `/api/craft/taxonomy` | 钩子 / 爽点 / 拍子词表（前后端共用） |
| `GET` | `/api/onboarding/benchmarks` | 冷启动对标作品 |
| `POST` | `/api/onboarding/market-fit` | 市场匹配评估 |
| `POST` | `/api/onboarding/generate-bible` | 生成世界圣经 |
| `POST` | `/api/onboarding/generate-plan` | 生成计划与章节目标 |
| `POST` | `/api/onboarding/drafts` | 保存冷启动草稿 |
| `POST` | `/api/onboarding/complete` | 落库成项目 |
| `POST` | `/api/projects` | 创建项目 + Demo fixture |
| `GET` | `/api/projects` | 项目列表（书架） |
| `GET` | `/api/projects/{id}` | 项目详情与计数 |
| `PATCH` | `/api/projects/{id}` | 改名 / 归档等 |
| `POST` | `/api/projects/{id}/restore` | 恢复归档项目 |
| `GET` | `/api/projects/{id}/resume` | 续写入口（下一章 + 断点） |
| `PUT` | `/api/projects/{id}/setup` | 保存书架进度 |
| `GET` | `/api/projects/{id}/bible` | 世界圣经 |
| `GET` | `/api/projects/{id}/plan` | 计划版本与目标 |
| `POST` | `/api/projects/{id}/plan/volumes` | 滚动开卷（章节 + 场 + 拍） |
| `GET` / `PATCH` | `/api/projects/{id}/intent` | 作者意图与当前焦点 |
| `GET` | `/api/projects/{id}/chapters` | 章节列表 |
| `POST` | `/api/projects/{id}/deltas` | 手工提交 Delta |
| `GET` | `/api/projects/{id}/state` | 当前 StateView |
| `GET` | `/api/projects/{id}/state/replay?version=&branch_no=` | 历史重放 |
| `GET` | `/api/projects/{id}/state/reconcile` | 重放 vs 运行时对账 |
| `GET` | `/api/projects/{id}/deltas` | Delta 日志 |
| `POST` | `/api/projects/{id}/rollback/preview` | 回滚影响面 |
| `POST` | `/api/projects/{id}/rollback` | 执行回滚并 fork 分支 |
| `GET` | `/api/projects/{id}/foreshadows/board` | 伏笔看板 |
| `POST` | `/api/projects/{id}/chapters/{cid}/sessions` | 开启导演会话 |
| `POST` | `/api/projects/{id}/sessions/{sid}/options` | 生成选项 |
| `POST` | `/api/projects/{id}/sessions/{sid}/reroll` | 重新生成 |
| `POST` | `/api/projects/{id}/options/{oid}/preview` | 试演（不写状态） |
| `POST` | `/api/projects/{id}/sessions/{sid}/select` | 选择并提交 |
| `POST` | `/api/projects/{id}/sessions/{sid}/custom` | 自定义最小 Delta |
| `POST` | `/api/projects/{id}/sessions/{sid}/custom/draft` | 自定义输入起草 |
| `POST` | `/api/projects/{id}/sessions/{sid}/custom/commit` | 提交自定义 Delta |
| `POST` | `/api/projects/{id}/sessions/{sid}/conclude` | 结束本轮会话 |
| `POST` | `/api/projects/{id}/chapters/{cid}/render` | 渲染正文（`?background=true` 转后台任务） |
| `GET` | `/api/projects/{id}/chapters/{cid}/render-jobs/{job_id}` | 渲染任务进度与降级状态 |
| `GET` | `/api/projects/{id}/chapters/{cid}/render-gate` | 渲染门禁检查结果 |
| `GET` | `/api/projects/{id}/chapters/{cid}/script-cards` | 场景脚本卡（场景 → Beat → 状态变化） |
| `PATCH` | `/api/projects/{id}/chapters/{cid}/beats/{bid}/spec` | 调整 Beat 呈现顺序与禁令 |
| `POST` | `/api/projects/{id}/chapters/{cid}/beats/{bid}/rerender` | 单拍重渲染 |
| `GET` | `/api/projects/{id}/chapters/{cid}/beats/{bid}/takes` | 候选拍列表 |
| `PUT` | `/api/projects/{id}/chapters/{cid}/beats/{bid}/takes/{run_id}/adopt` | 采纳候选拍（追加新版本） |
| `POST` | `/api/projects/{id}/chapters/{cid}/beats/transition` | 插入过渡拍 |
| `POST` | `/api/projects/{id}/chapters/{cid}/review` | 校审 |
| `GET` | `/api/projects/{id}/chapters/{cid}/reviews` | 校审历史 |
| `POST` | `/api/projects/{id}/chapters/{cid}/finalize` | 定稿（要求非降级当前版本 + 通过报告） |
| `POST` | `/api/projects/{id}/chapters/{cid}/polish` | 润色（追加新版本，不改旧版本） |
| `GET` | `/api/projects/{id}/chapters/{cid}/versions` | 正文版本 |
| `GET` | `/api/projects/{id}/chapters/{cid}/versions/{vid}` | 正文全文 |
| `GET` | `/api/projects/{id}/export/preview` | 导出预览 |
| `GET` | `/api/projects/{id}/export/download?format=txt\|markdown` | 导出下载 |
| `GET` | `/api/projects/{id}/architecture/authority` | 权威归属表（谁说了算 / 谁不许越权） |
| `GET` | `/api/projects/{id}/architecture/conflicts` | 冲突矩阵与模型 severity 上限 |
| `GET` | `/api/projects/{id}/architecture/onboarding` | 四道开书门的状态与下一步 |
| `POST` | `/api/projects/{id}/architecture/onboarding/kernel/confirm` | 第 1 步确认：写内核并派生 Baseline 契约 |
| `POST` | `/api/projects/{id}/architecture/onboarding/bible/confirm` | 第 2 步确认：写 Bible 新版本并推进 `bible_version` |
| `POST` | `/api/projects/{id}/architecture/onboarding/opening/draft` | 推导开局条件草案（不落库，可换锚点重来） |
| `POST` | `/api/projects/{id}/architecture/onboarding/genesis/confirm` | 第 3 步确认：服务端跑完整自检后冻结 Genesis |
| `POST` | `/api/projects/{id}/architecture/onboarding/finalize` | 第 4 步：规划 + 结构性契约同事务建书 |
| `POST` | `/api/projects/{id}/architecture/contract/compile` | 编译契约（`baseline` / `structural`，可只预览） |
| `GET` / `PUT` | `/api/projects/{id}/architecture/bible` | 读当前 Bible / 写新版本（草案） |
| `POST` | `/api/projects/{id}/architecture/bible/confirm` | 确认当前 Bible 草案 |
| `GET` | `/api/projects/{id}/architecture/specs` | 已编译的 Chapter Spec 列表 |
| `GET` | `/api/projects/{id}/architecture/specs/{cid}` | 读某章 Spec |
| `POST` | `/api/projects/{id}/architecture/specs/{cid}/compile` | 编译 Direction → Scene → Beat |
| `POST` | `/api/projects/{id}/architecture/specs/{cid}/approve` | 批准 Spec |
| `GET` / `PUT` | `/api/projects/{id}/architecture/drafts/{did}` | 读 / 改事实草案明细 |
| `POST` | `/api/projects/{id}/architecture/drafts/{did}/approve` | 批准草案（还不写事实） |
| `POST` | `/api/projects/{id}/architecture/drafts/{did}/commit` | 原子提交：Delta + Canon + 正文 + 派生索引 |
| `GET` | `/api/projects/{id}/architecture/validations` | 校验历史（最近 N 次） |
| `GET` | `/api/projects/{id}/architecture/validations/{id}` | 单次校验明细（blocking 由代码计算） |
| `GET` | `/api/projects/{id}/architecture/pipeline/pending` | 待推进章节与断点 |
| `GET` | `/api/projects/{id}/architecture/pipeline/{cid}` | 一章四阶段状态与可续跑位置 |
| `POST` | `/api/projects/{id}/architecture/pipeline/run` | 跑流水线（`stop_after=spec\|draft\|render\|commit`） |
| `GET` | `/api/projects/{id}/architecture/canon/events` | 已提交的正典事件（语义索引） |
| `GET` | `/api/projects/{id}/architecture/provenance` | 依赖边与过期下游对象 |
| `GET` | `/api/projects/{id}/architecture/unknown` | 未决问题（可按状态过滤） |
| `POST` | `/api/projects/{id}/architecture/unknown/refresh` | 重建未决索引 |
| `POST` | `/api/projects/{id}/architecture/unknown/{uid}/resolve` | 裁决未决问题 |
| `GET` | `/api/projects/{id}/architecture/narrative` | 叙事信号快照（派生，永不阻断） |
| `POST` | `/api/projects/{id}/architecture/narrative/recompute` | 重算叙事信号 |
| `GET` / `POST` | `/api/projects/{id}/architecture/foreshadows` | 伏笔列表 / 规划一条新伏笔 |
| `POST` | `/api/projects/{id}/architecture/foreshadows/{fid}/advance` | 推进生命周期（必须带证据） |
| `GET` | `/api/projects/{id}/architecture/foreshadows/{fid}/evidence` | 伏笔证据链 |
| `GET` / `PUT` | `/api/system/model-config` | 查看 / 切换 LLM 配置（运行期生效） |
| `POST` | `/api/system/model-config/test` | 连通性测试 |
| `GET` | `/api/system/logs/llm`、`/api/system/logs/system` | 日志 |

Delta、导演选项与渲染等写接口支持 `X-Idempotency-Key` 请求头。渲染的幂等键在
未提供时由 `(项目, 章节, 状态版本, 计划版本, 当前 Spec 版本)` 派生：同一章同一状态
重复点击只会回放已有 `render_jobs` 结果，不会生成第二份正文。

---

## 8. 一次完整闭环

### 8.1 开书四道门

开书不是一个表单，而是四道**有服务端确认门的产物**。生成完成不等于通过：只有确认
接口才会写权威文档。

1. **故事内核**：原始创意直接进 Story Kernel Generator → 提炼内核 →
   `POST /architecture/onboarding/kernel/confirm` 写 `projects.kernel`，
   同时派生 Baseline 契约的第一段（身份 / 世界 / 规则）。
2. **世界圣经**：按已确认的内核生成 Bible 草案 → 确认时写 `story_bibles` 新版本并
   推进 `projects.bible_version`，把引用它的下游标成 stale；建书时再登记
   Bible → Contract / Planning / Spec 的依赖边。
3. **初始状态**：生成开局条件并确认时间锚点 → 生成 Genesis 草案 → 确认接口在服务端
   跑完整自检（未来事件泄漏、人物存在状态与锚点冲突、未初始化域），才把
   `lifecycle_status` 写成 `confirmed` 并冻结。
4. **规划与契约**：生成叙事架构与前三章细纲 → 编译结构性契约 → 建书事务一次性写
   内核 / 圣经 / Genesis / 规划 / 契约，返回第一章节 id。
   结构性契约必须非空：模型给不出任何规则时按已确认的内核与 Bible 回落到确定性
   基线（并在 `problems` 里说明），空契约不能作为已确认契约落库。
   落库的契约只用**服务端这次编译**的产物：同一批规则投影成两份——文档
   `world_bibles.contract`（`statement` / `scope: str` / `source_refs`，给作者读）
   与条款 `world_bibles.rules`（`judge` / `params` / `scope`，给闸门查）。
   页面上的「编译并预览」只是预览，不接受作者编辑，因此不会出现两套契约。

`GET /architecture/onboarding` 随时回答「现在卡在哪一步」：四道门各自的 `done`、
`next_step`、`bible_version`、`state_version` 都由服务端算，前端不猜。

### 8.2 章节流水线：Spec → Draft → Render → Commit

每一章都走同一套四段，**每段都能单独重跑**（真实创作里最常见的不是从零生成）：

1. **Spec**：`POST /architecture/specs/{cid}/compile` 把 Bible / 契约 / 规划 / 当前状态
   编成 Direction → Scene → Beat 三段。Spec 是渲染的唯一输入契约。
2. **Draft**：`POST /architecture/pipeline/run?stop_after=draft` 从 Spec 提取事实草案
   （`delta_drafts` + `delta_draft_items`），每条写明主体、域、路径、操作、前后值与
   `must_present`。`before_value` 由投影器按当前状态填，不由模型编。
3. **Render**：正文按 Spec 逐 Beat 渲染。校验没过就不写正文——流水线在草案存在
   blocking 时直接停在这一段。模型降级会在正文版本上打 `render_params.degraded`
   标记，并在定稿时被拦下。
4. **Commit**：草案必须由作者批准；提交时重新跑确定性校验 → 复用
   `state_service.commit_delta`（乐观锁 + 幂等）→ 写 `canon_events` / `canon_commits`，
   再刷新伏笔证据链、叙事信号与依赖边。派生层失败不阻断提交，索引下次重建补齐。

blocking 只由**确定性检查**产生（版本过期、章节已定稿、重复序号、缺失主体…）。
模型输出的问题一律经 `authority.monotonic_severity(..., ceiling="warning")` 压到
warning/advisory，`validation_runs.blocking_issue_ids` 只读代码算出的集合。

### 8.3 写完之后

- **回滚**：预览影响面 → fork 新分支 → superseded 旧 Delta → 章节 `invalidated` →
  旧正文非当前；在新分支重新提交与渲染。
- **上游改动**：改 Bible 后 `GET /architecture/provenance` 给出过期的下游对象
  （stale 不是错误，但必须复核）。
- **伏笔**：规划期只能创建 `planned`；每次转移必须带证据（章节或 Canon 事件），
  证据链在 `foreshadow_events`。
- **导出**：预览 → 下载（`txt` / `md`）。

---

## 9. 当前限制

- **模型质量**：Fake 只是降级/离线开发路径（确定性、可通过测试），真实文本质量取决于
  接入的模型；降级渲染会在 `chapter_versions.render_params.degraded` 标记并在定稿时拦截。
- **后台渲染**：默认进程内同步；`?background=true` 用 `asyncio` 任务执行，进程重启会丢失
  未完成任务（`render_jobs` 行仍保留，可重试）。未接入 Celery/Redis。
- **滚动开卷**：`POST /plan/volumes` 要求调用方给出章节、场景与拍的完整计划；
  自动规划（模型直接开卷）尚未开放。
- **回滚范围**：只能回滚当前分支上的历史版本；不能直接切到其他分支继续写。
- **发布**：`published` 状态与平台回写未实现；导出（txt/markdown）已可用。
- **快照校验**：`checksum` 已写入，但失败时不会自动降级重放。
- **契约细节**：实体/字段集合已由测试对真库触发器自动比对；`to_value` 形状、
  CAS 规则仍需人工同步。
- **鉴权**：仅 `dev` 模式固定用户；生产鉴权未实现。
- **架构 v2 的边界**：确定性检查覆盖版本、序号、主体存在性与章节状态；语义级
  （人物动机是否成立、伏笔是否自然）仍依赖模型 warning，不做自动拦截。
  `unknown_items` / `narrative_state_entries` / `dependency_edges` 都是派生索引，
  可随时重建，**不参与闸门**。

设计与偏离的完整清单见
[`docs/产品系统设计文档-v2.0.md`](docs/产品系统设计文档-v2.0.md)。

---

## 10. 文档

| 路径 | 说明 |
|---|---|
| `docs/产品系统设计文档-v2.0.md` | 唯一设计文档（产品定位、流程、模块、数据定义、校验、接口、实施顺序） |
| `docs/产品系统设计文档-v2.0.pdf` | 同上，PDF 版 |
| `docs/schema-v2.sql` | 数据结构唯一事实源（66 表 / 26 枚举，空库可直接 `psql -f`） |

文档与实现的一致性不是靠人工维护的：

- `backend/tests/test_schema_doc_contract.py` 逐表逐列比对 `schema-v2.sql` 与迁移到 head 的库
  （表 / 列 / 类型 / 可空性 / 枚举取值 / 唯一与外键约束），任一侧多出或缺少都失败。
- `backend/tests/test_field_vocabulary.py` 把应用层字段词表钉在真库触发器口径上。
- `backend/tests/test_contracts.py` 锁住枚举取值与 Delta 明细的呈现义务口径。

改结构的顺序：迁移 → 同步 `schema-v2.sql` → 跑上述测试；三步缺一即视为漂移。

---

## 11. 变更纪律

- 不直接改写 PRD/Schema 作为“实现方便”的手段；变更走评审 + 迁移。
- 运行时状态表只能由 StateService/Projector 写入；LLM 不得直接写库。
- 新增数据库结构必须通过迁移管理，并补契约测试。
- 不以空实现、模拟返回或未运行的测试标记完成。
- 不自动提交 Git、不修改生产环境、不执行破坏性数据库操作。
