# PRD v1.3 第 15 章（界面与交互规格）评审与落地报告

| 项目 | 内容 |
|---|---|
| 评审日期 | 2026-10-26 |
| 评审对象 | `docs/PRD-AI商业网文共创平台.pdf` v1.3 第 15 章（p.18–22）<br>`docs/002_to_v1.3.sql`（projects.setup_state）<br>现有实现：`backend/app`、`frontend/src` |
| 评审方式 | 逐条读 15.1–15.15 → 对照代码实际入口/端点/组件 → 标注「已实现 / 部分 / 缺失」 |
| 本轮范围 | 补齐 **15.4 书架**（PRD 自认的首要缺口）与其依赖：15.3 向导可续填、15.5 回书架、15.10 健康提示 |
| 未纳入本轮 | 15.6 已过滤入口、15.7 升版影响报告、15.8 版本对比、15.9 分支对比/轮次轴、15.11 导出台账、15.12 档位化、15.13 用量统计、15.14 任务中心 |

> 口径：本文只描述**代码事实**与**缺口**，不重述 PRD 原文。落地状态见 §4。

---

## 1. 一句话结论

第 15 章点出的「书架缺失」是真实缺口，而且是**结构性的**：当前应用没有「书」这一层入口，
`App.tsx` 打开即进某本书（`localStorage` 记住上次项目），首页是营销式 Landing + 项目网格，
既没有状态徽标、也没有「继续写作」，更没有重命名/暂停/归档/恢复——`projects` 表里
`planning/paused/finished/archived` 四个状态值**从未被任何代码写入或读取**（除归档外）。

`002_to_v1.3.sql` 加的 `projects.setup_state` 是这条链路的**必要条件**：没有它，
「立项中的书出现在书架并标『立项中 · 第 N 步』、点进去回到中断步」无法实现。

---

## 2. 逐条核对（15.1–15.15）

图例：✅ 已实现 ｜ 🟡 部分 ｜ ❌ 缺失

| 条款 | 要求 | 现状 | 证据 |
|---|---|---|---|
| 15.1 | 桌面优先 | ✅ | 固定三栏布局，无移动断点适配 |
| 15.1 | 异步全程可见（长任务进任务中心） | ❌ | 渲染/校审均为同步请求，无 `jobs` 概念；PRD 15.14 的任务中心无落点 |
| 15.1 | 危险操作先预览 | 🟡 | 回滚有 `previewRollback`；归档、定稿无影响摘要 |
| 15.2 | 进入 → 书架 | ❌ | `App.tsx:266` 无项目时渲染 `Landing`（营销页），有项目时直接进工作台 |
| 15.3 | 六步向导 | 🟡 | `OnboardingWizardModal` 只有 4 步（创意/市场/圣经/规划），角色建卡并入圣经步、确认立项并入规划步 |
| 15.3 | 可中断续填 `projects.setup_state` | ❌ | 列不存在；向导状态只在组件 `useState` 里，关闭即丢 |
| 15.3 | 立项中的书出现在书架 | ❌ | 向导只在最后一步 `complete` 时 `INSERT projects`，中途无项目行 |
| 15.4 | 书架页（卡片/表格、状态徽标、当前章、字数、版本、时间、卖点） | ❌ | 无该页面；`Landing` 只有标题/创意/字数 |
| 15.4 | 「继续写作」直达中断处 | ❌ | 只有下拉切书；`DirectorDesk` 每次进入都要求手动「开启导演会话」，不恢复未结束会话 |
| 15.4 | 重命名 / 暂停 / 恢复 / 归档 / 从归档恢复 | 🟡 | 仅 `DELETE /api/projects/{id}`（归档）；无重命名、暂停、恢复、恢复归档 |
| 15.4 | 不提供删除 | ✅ | `delete_project` 只写 `archived_at` + `status='archived'` |
| 15.4 | 筛选 / 搜索 / 排序 / 已归档分区 | ❌ | `GET /api/projects` 固定 `archived_at IS NULL`、固定 `created_at DESC` |
| 15.4 | 空状态单卡引导 | 🟡 | 有空状态卡片，但同时展示功能介绍与营销 hero |
| 15.5 | 顶栏切书下拉 | ✅ | `App.tsx:182` |
| 15.5 | 顶栏可跳回书架 | ❌ | 无入口 |
| 15.5 | 左栏当前章目标摘要 | 🟡 | 左栏只有统计数字与章节列表，无章目标摘要 |
| 15.6 | 三栏 + 试演 + 脚本卡 | ✅ | `DirectorDesk` |
| 15.6 | 六维评分带满分 | 🟡 | 有评分展示，无满分/量表标注 |
| 15.6 | 被过滤选项「已过滤 N 项」入口 | ❌ | `passed_filter` 落库但无查询端点与入口 |
| 15.7 | 圣经可编辑（走升版）+ 影响报告 | ❌ | `StatePanel` 只读展示；`world_bible_versions` 只有 onboarding 写入的一条 |
| 15.7 | 状态视图只读 + reconcile | ✅ | `StatePanel` + `POST /state/reconcile` |
| 15.8 | 渲染 / 校审 / 定稿 / Beat 工坊 / 版本历史 | ✅ | `Manuscript`、`BeatStudio` |
| 15.8 | 两版对比视图 | ❌ | 只有版本列表与单选查看 |
| 15.8 | 量表满分标注 | ❌ | 分数裸排（如 70.6），无「10 分制/百分制」 |
| 15.9 | 回滚影响预览 + 确认 | ✅ | `RollbackPanel` |
| 15.9 | 分支并排对比 / 循环轮次轴 | ❌ | 只有单分支时间线 |
| 15.10 | 伏笔看板四列 + 逾期置顶 | ✅ | `ForeshadowBoardModal`、`GET /foreshadows/board` |
| 15.10 | 逾期数计入书架健康提示 | ❌ | 无书架可挂 |
| 15.11 | 导出范围（全书/卷/章）× 格式 × 留痕 | 🟡 | 只有全书 + TXT/Markdown，无范围选择、无留痕 |
| 15.12 | 只暴露档位与成本 | ❌ | 模型配置页直接暴露 `model`、`base_url`、`temperature`、`max_tokens` |
| 15.13 | 用量表 + 成本汇总 + 写作统计 | 🟡 | 有 LLM/系统日志明细；无 `usage_records` 聚合、无采纳率等统计面 |
| 15.14 | 任务中心 | ❌ | 见 15.1 |
| 15.14 | 错误呈现含规则与实体 | ✅ | `{"error":{code,message,details}}`，硬校验带实体 |
| 15.14 | 量表标注规范 | ❌ | 见 15.8 |

**统计**：✅ 10 项、🟡 8 项、❌ 13 项。其中与「书架」直接相关的 11 项是本轮目标。

---

## 3. 关键设计问题（评审结论，不只是缺页面）

### 3.1 `projects.status` 是死枚举
`project_status` 有 `planning/serializing/paused/finished/archived` 五个值，但代码只写过
`planning`（INSERT 时）与 `serializing`（bootstrap/complete 末尾）与 `archived`（归档）。
`paused`、`finished` 从未被写入，也没有任何读路径按状态分支。
**结论**：不是缺 UI，是状态机没接线。本轮补 `PATCH /api/projects/{id}` 的状态流转矩阵。

### 3.2 「继续写作」需要两个新能力，缺一不可
1. **定位**：当前章 = 第一个未定稿章，全部定稿时取最后一章（PRD 未定义，本文定为该口径）。
2. **恢复会话**：`director_sessions.status='active'` 的行存在，但前端从不读取；
   `DirectorDesk` 进入章节即 `setSession(null)`，用户必须重新开会话——PRD 15.5「切走再回必须原样恢复」不成立。
**结论**：新增 `GET /api/projects/{id}/resume`（定位）与 `GET .../chapters/{cid}/session`（会话+本轮选项）。

### 3.3 `setup_state` 只在有「草稿项目」时才有意义
`002_to_v1.3.sql` 加了列，但如果向导仍只在最后一步建项目，这一列永远是 `{}`。
PRD 15.3 明确要求「项目以 status=planning 出现在书架」，因此必须**提前建行**。
**结论**：新增草稿创建端点 + `PUT /api/projects/{id}/setup`；`complete` 支持复用草稿行，避免留下孤儿。

### 3.4 归档必须可逆，且不能被工作台「绕过」
`get_project` 硬编码 `archived_at IS NULL`，一旦归档，连读都读不到，恢复无从谈起。
**结论**：归档书走独立的列表分区与 `POST /{id}/restore`；工作台仍拒绝进入已归档书（避免误写），
恢复后按是否有规划回到 `serializing` / `planning`。

### 3.5 「一句话卖点」有列无值
`projects.selling_points JSONB` 与 `analysis_result JSONB` 自 v1.2.1 就在 schema 里，
但 onboarding 从不写入。书架卡片要求展示卖点，因此 `analyze` 的 `selling_points` 必须落库。
**结论**：草稿/完成时写入 `{"one_liner": ..., "points": [...]}`，书架 `COALESCE` 到 `seed_idea`。

---

## 4. 本轮落地（2026-10-26）

### 4.1 数据库

| 变更 | 位置 |
|---|---|
| `projects.setup_state JSONB NOT NULL DEFAULT '{}'`（对齐 `002_to_v1.3.sql`） | `migrations/versions/0007_bookshelf_setup_state.py`、`app/db/contract_fixes_0007.sql` |
| `idx_projects_user_updated (user_id, updated_at DESC)` 支撑书架排序 | 同上 |

### 4.2 后端

| 能力 | 端点 | 说明 |
|---|---|---|
| 书架列表 | `GET /api/projects?status=&genre=&q=&sort=&include_archived=` | 返回状态徽标所需字段：当前章（第一个未定稿章，否则最后一章）、累计字数、`state_version`/分支、`updated_at`、卖点、`setup_state`、逾期伏笔数 |
| 重命名 | `PATCH /api/projects/{id}` `{title}` | 只改 `projects.title`，不触碰任何内容 |
| 状态流转 | `PATCH /api/projects/{id}` `{status}` | `serializing↔paused`、`→finished`、`→archived`；非法迁移 409 |
| 从归档恢复 | `POST /api/projects/{id}/restore` | 有规划 → `serializing`，无规划 → `planning`，清 `archived_at` |
| 继续写作定位 | `GET /api/projects/{id}/resume` | `{kind:"wizard"\|"workspace", setup_step, chapter_id, session_id}` |
| 会话恢复 | `GET /api/projects/{id}/chapters/{cid}/session` | 活跃会话 + 该会话最新一轮选项 |
| 草稿项目 | `POST /api/onboarding/drafts` | `status=planning` + `setup_state={step:1,...}` |
| 保存向导进度 | `PUT /api/projects/{id}/setup` | 合并 `{step, drafts}` 到 `setup_state` |
| 完成向导复用草稿 | `POST /api/onboarding/complete`（新增可选 `project_id`） | 复用行、清 `setup_state`、写 `selling_points` |

### 4.3 前端

| 变更 | 位置 |
|---|---|
| 书架页（卡片/表格、状态徽标、继续写作、卡片菜单、筛选/搜索/排序、已归档分区、空状态单卡） | `components/Bookshelf.tsx` |
| 书架为默认首页；工作台顶栏「← 书架」 | `App.tsx` |
| 继续写作直达当前章并恢复未结束会话 | `DirectorDesk.tsx`（挂载即查活跃会话） |
| 向导保存/恢复草稿，书架「立项中 · 第 N 步」回填 | `OnboardingWizardModal.tsx` |
| 重命名/归档确认弹窗（含影响摘要，不用「确定吗」） | `components/Bookshelf.tsx` |

### 4.4 明确不做（下一轮）

- **任务中心（15.14）**：需要先把渲染/校审改成异步作业（Celery 或 DB 作业表），属架构变更，不在本轮。
- **版本对比（15.8）/ 分支对比（15.9）**：需要 diff 算法与双栏视图，单独一轮。
- **圣经升版影响报告（15.7）**：需要「受影响章节/伏笔/已埋设定」的反查查询，单独一轮。
- **模型配置档位化（15.12）**：会动到现有 `model-config` 契约与测试，需产品确认档位映射表。
- **导出范围与留痕（15.11）**：依赖定稿版本筛选与留痕包格式，单独一轮。

---

## 5. 验收口径

1. 新用户进入 → 只有一张「写下你的第一个想法」引导卡，不出现营销页。
2. 向导走到第 2 步关闭 → 书架出现「立项中 · 第 2 步」的书 → 点它回到第 2 步，草稿仍在。
3. 书架「继续写作」→ 直接落到当前章导演台；若上次有未结束会话，选项与基线版本原样恢复。
4. 暂停 → 徽标变「已暂停」；恢复 → 回「连载中」；归档 → 从主列表消失、出现在「已归档」分区；恢复归档 → 回到「连载中」。
5. 已归档的书直接访问工作台 URL → 404（不允许写入）。
6. 逾期伏笔数在卡片上以数字呈现，不弹窗。

---

## 6. 验证记录（2026-10-26）

- 后端：`cd backend && .venv/bin/python -m pytest -q` → **70 passed**
  （原 58 + 新增 `test_bookshelf.py` 12 例）。
- 前端：`npm run build`（`tsc -b` + `vite build`）通过，无控制台错误。
- Alembic：head `0007`，`projects.setup_state jsonb NOT NULL DEFAULT '{}'` 已生效。
- 浏览器实测（headless Chromium，1440×950）：
  - 书架卡片视图 7 本书、表格视图 7 行，筛选栏一行内排布；
  - 草稿书显示「立项中 · 第 2 步」，主按钮为「继续建书 · 第 2 步」；
  - 「继续写作」直达导演台，顶栏出现「← 书架」，会话已恢复（基线 v1）；
  - 卡片菜单可展开，归档确认框含三条影响摘要与「不提供彻底删除」说明。
- 已知遗留（不在本轮）：
  - 草稿书若 `drafts.analysis` 缺失，打开向导会回退到第 1 步（徽标仍显示
    `setup_state.step`）——真实流程中第 2 步与解析结果同时落库，不会出现；
  - 放弃的草稿没有自动过期清理，需要作者手动归档。
