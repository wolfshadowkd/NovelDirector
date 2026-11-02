# NovelDirector

状态优先的 AI 网文共创平台。**正文是叙事状态的渲染产物**：LLM 只提议与渲染，
确定性引擎负责约束、记账、校验与回放。改剧情先改状态，再重新渲染。

> 当前版本：**v0.1 可运行 MVP**（2026-10-30 更新）。
> 已实现冷启动引导、书架、世界圣经/计划基线、导演台（多轮选项 + 自定义推进）、
> Delta 提交、状态重放与回滚、逐 Beat 正文渲染、域审校、定稿、伏笔看板、导出，
> 以及 React 工作台。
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

详细契约见 [`docs/contracts/`](docs/contracts/)，架构取舍见
[`docs/architecture/DECISIONS.md`](docs/architecture/DECISIONS.md)。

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
│   ├── migrations/              # Alembic 0001–0010
│   └── tests/                   # 222 个测试
├── frontend/
│   └── src/                     # App、书架、冷启动、导演台、正文、状态、回滚、导出
├── docs/
│   ├── PRD-AI商业网文共创平台.pdf
│   ├── schema.sql               # 原始设计基线（未修改）
│   ├── contracts/               # 字段字典、枚举、状态机、版本语义
│   ├── architecture/            # ADR、实施计划、系统架构
│   └── review/                  # PRD/Schema 复审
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
alembic current          # 0010 (head)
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

原始 `docs/schema.sql` 保持不动；所有结构性修正都在
`backend/app/db/contract_fixes*.sql` 与迁移中。当前 head 下公共 schema 共
**43 张表**（41 设计表 + `narrative_branches` + `alembic_version`）。

---

## 6. 测试

```bash
cd backend
.venv/bin/python -m pytest -q
```

最近一次运行结果（2026-11-01）：**222 passed, 0 warnings in 17.1s**。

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
| `POST` | `/api/onboarding/analyze` | 题材与卖点分析 |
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
| `GET` / `PUT` | `/api/system/model-config` | 查看 / 切换 LLM 配置（运行期生效） |
| `POST` | `/api/system/model-config/test` | 连通性测试 |
| `GET` | `/api/system/logs/llm`、`/api/system/logs/system` | 日志 |

Delta、导演选项与渲染等写接口支持 `X-Idempotency-Key` 请求头。渲染的幂等键在
未提供时由 `(项目, 章节, 状态版本, 计划版本, 当前 Spec 版本)` 派生：同一章同一状态
重复点击只会回放已有 `render_jobs` 结果，不会生成第二份正文。

---

## 8. 一次完整闭环

1. **冷启动**（或一键 Demo）：题材分析 → 世界圣经 → 计划 → 章节目标（含章末钩子
   与规划爽点）→ 场景与 Beat。
2. **导演会话**：生成 4 个候选（推进主线、角色成长、冲突升级、反转），可多轮重roll。
3. **试演**：只生成预览文本，不改状态。
4. **确认选项**：校验 ActionContract → 写 Delta/items → 投影状态 →
   `state_version+1` → 章节 `directing` → 派生 Spec。
5. **渲染**：门禁检查 → 网关逐 Beat 渲染（模型不可用则降级并打标记）→
   组装 `chapter_versions`。可用 `?background=true` 轮询 `/render-jobs/{job_id}`。
6. **改单拍**：重渲染某拍 → 查看候选拍 → 采纳（追加新版本，旧版本保留）。
7. **校审**：硬检查 + 七维评分，按平台通过线判定。
8. **定稿**：要求当前正文版本 + 非降级 + 通过报告，写 `chapter_finalize` 快照。
9. **回滚**：预览影响面 → fork 新分支 → superseded 旧 Delta → 章节
   `invalidated` → 旧正文非当前。
10. **重新推进**：在新分支提交新 Delta → 重新渲染，生成新版本。
11. **滚动开卷**：本卷全部定稿后 `POST /plan/volumes` 追加下一卷的章节、场景与拍。
12. **导出**：预览 → 下载（`txt` / `md`）。

浏览器手工验证记录：创建 → 4 选项 → 试演 → 提交 v1 → 渲染 2164 字 →
校审 70.6 通过 → 定稿 → 回滚到 v0（分支 #2、章节 invalidated）→ 渲染 409 →
新 Delta → 重新渲染 v2。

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
- **契约细节**：实体/字段集合已由测试与 YAML 自动比对；`to_value` 形状、
  CAS 规则仍需人工同步。
- **鉴权**：仅 `dev` 模式固定用户；生产鉴权未实现。

设计与偏离的完整清单见
[`docs/architecture/DECISIONS.md`](docs/architecture/DECISIONS.md) 的
「实现结果与偏离」和
[`docs/architecture/IMPLEMENTATION_PLAN.md`](docs/architecture/IMPLEMENTATION_PLAN.md)。

---

## 10. 文档

| 路径 | 说明 |
|---|---|
| `docs/PRD-AI商业网文共创平台.pdf` | PRD |
| `docs/schema.sql` | 原始 DDL 设计基线（未修改） |
| `docs/002_to_v1.3.sql` | v1.3 增量设计脚本 |
| `docs/M1-StateService接口与模块设计.pdf` | M1 设计 |
| `docs/单章推进时序说明（整改对照件）.pdf` | 单章推进时序整改对照 |
| `docs/review/PRD_SCHEMA_REVIEW.md` | P0/P1/P2 复审 |
| `docs/review/PRD_V132_REVIEW.md` | PRD v1.3.2 复审 |
| `docs/review/PRD_V13_UI_REVIEW.md` | UI 复审 |
| `docs/review/DIRECTOR_DESK_REVIEW.md` | 导演台复审 |
| `docs/review/CODE_VS_DESIGN_REVIEW.md` | 代码与设计一致性复审 |
| `docs/contracts/README.md` | 契约索引 |
| `docs/contracts/delta_field_dictionary.yaml` | Delta 字段字典 |
| `docs/contracts/enums.md` | 枚举清单 |
| `docs/contracts/chapter_state_machine.md` | 章节状态机 |
| `docs/contracts/project_lifecycle.md` | 项目生命周期 |
| `docs/contracts/versioning.md` | 版本/分支/重放 |
| `docs/architecture/SYSTEM_ARCHITECTURE.md` | 目标架构与数据流 |
| `docs/architecture/DECISIONS.md` | ADR 与结论 |
| `docs/architecture/IMPLEMENTATION_PLAN.md` | 实施结果与后续计划 |

---

## 11. 变更纪律

- 不直接改写 PRD/Schema 作为“实现方便”的手段；变更走评审 + 迁移。
- 运行时状态表只能由 StateService/Projector 写入；LLM 不得直接写库。
- 新增数据库结构必须通过迁移管理，并补契约测试。
- 不以空实现、模拟返回或未运行的测试标记完成。
- 不自动提交 Git、不修改生产环境、不执行破坏性数据库操作。
