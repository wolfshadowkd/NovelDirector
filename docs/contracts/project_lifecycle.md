# 项目生命周期与书架契约（PRD v1.3 §15.3 / §15.4）

本文件把「一本书从立项到归档」的状态、迁移与书架可见性固定下来。
实现：`backend/app/services/projects.py`、`backend/app/api/routes_projects.py`；
DDL：`backend/app/db/contract_fixes_0007.sql`（迁移 `0007`）。

## 1. `projects.status`

枚举 `project_status`（v1.2.1 已定义，v1.3 首次真正接线）：

| 值 | 界面标签 | 含义 | 工作台可进 |
|---|---|---|---|
| `planning` | 立项中 · 第 N 步 | 开书向导尚未完成，草稿存在 `setup_state` | 否（只进向导） |
| `serializing` | 连载中 | 有规划、可推进 | 是 |
| `paused` | 已暂停 | 暂停连载，数据不变 | 是（只读浏览） |
| `finished` | 已完结 | 全书完结，可导出交付 | 是 |
| `archived` | 已归档 | 从书架主列表移出，`archived_at` 非空 | **否**（404） |

## 2. 合法迁移

```text
planning    → archived
serializing → paused | finished | archived
paused      → serializing | finished | archived
finished    → serializing | archived          (允许重新连载)
archived    → (仅 POST /restore) → 有规划 ? serializing : planning
```

- 同状态重复提交是幂等的，返回当前行。
- 其它组合返回 `409 CONFLICT`，`details = {from, to}`。
- `archived_at` 只在进入 `archived` 时写 `now()`，恢复时清空。
- 归档不删除任何行：`state_deltas`、`chapter_versions`、`review_reports` 全保留。

## 3. 书架行（`GET /api/projects`）

| 字段 | 来源 | 说明 |
|---|---|---|
| `status_label` | 状态映射 | 徽标文案 |
| `current_chapter_no` / `current_chapter_title` | `chapters` | **第一个未定稿章**（`status NOT IN ('finalized','published')`，按章号升序）；全部定稿时取最后一章 |
| `word_count` | `SUM(chapters.word_count)` | 不用 `projects.total_words` 缓存（历史数据可能为 0）；`total_words` 由 `touch_project()` 在渲染/定稿后回填 |
| `overdue_foreshadows` | `foreshadows` | 未回收（`planted/reinforced/misdirected`）且 `reveal_plan_chapter < 最后一章章号` 的条数（§15.10 健康提示） |
| `one_liner` | `projects.selling_points.one_liner` → `points[0]` → `seed_idea` | 一句话卖点 |
| `setup_step` / `setup_total_steps` | `projects.setup_state` | 立项中书的进度；完成向导后为 0 |
| `genre_name` / `platform_name` | `genres` / `platform_profiles` | 标签展示 |

查询参数：`status`、`genre`、`q`（书名模糊）、`sort`（`updated`/`created`/`words`，白名单）、
`include_archived`。默认隐藏已归档；`status=archived` 时自动包含。

## 4. `projects.setup_state`

```json
{"step": 2, "total_steps": 4, "drafts": {"idea": "...", "analysis": {...}, "bible": {...}}}
```

- 只有 `planning` 项目可写（`PUT /api/projects/{id}/setup`），其它状态 409。
- 写入用 JSONB 合并（`||`），`drafts` 整体替换。
- 向导完成时清空为 `{}`，并把草稿行直接实例化为正式项目（不新建行）。
- 恢复时若某步的输入缺失（例如 `drafts.analysis` 为空），前端回退到能跑的那一步。

## 5. 作者意图（`GET` / `PATCH /api/projects/{id}/intent`）

```json
{"project_id": "...", "author_intent": "全书慢热悬疑，不写打脸爽点", "current_focus": "第 1 章只推进钟楼线"}
```

- 两个字段都可为空；`PATCH` 只改传入的字段，另一个保持原值。
- **保存即生效，不升版**：不写 `plan_versions`、不动 `state_version`、
  不触发圣经影响范围报告（FR-DIR-13 明确要求）。
- 注入点：Director 的选项生成 / 试演 / 自定义输入三个 prompt；
  导演台章头常驻显示，状态页可编辑。
- 长度上限：`author_intent` 2000 字、`current_focus` 500 字，超长截断而非报错。

## 6. 继续写作（`GET /api/projects/{id}/resume`）

| 项目状态 | `kind` | 落点 |
|---|---|---|
| `planning` 且无规划 | `wizard` | 向导第 `setup_step` 步 |
| 其它 | `workspace` | `chapter_id` = 当前章，`session_id` = 该章活跃会话（无则 `null`） |

`GET /api/projects/{id}/chapters/{cid}/session` 返回活跃会话 + 该会话**最后一轮**的
通过过滤的选项 + `options_state_version`（= 该轮 `director_turns.expected_state_version`），
供导演台原样恢复。

## 7. 测试

`backend/tests/test_bookshelf.py`（12 例）覆盖：卡片派生字段、筛选/搜索/排序、
重命名只改标题、暂停/恢复/完结、非法迁移 409、归档可见性与恢复、`setup_state`
往返、`setup_state` 只允许 planning、完成向导复用草稿行、resume 定位、会话恢复。

`backend/tests/test_intent_and_drift.py`（3 例）覆盖：意图往返 + 只改单字段、
保存不升版（`state_version` 不变）、计划外改动给软提示且不拦截、
视点角色改动不误报。
