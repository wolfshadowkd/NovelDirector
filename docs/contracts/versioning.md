# 版本、分支与重放语义

> 实现位置：`backend/app/services/state/service.py`、`replay.py`、`rollback.py`、
> `backend/app/services/render.py`。本文只描述代码实际行为，不描述尚未实现的方案。

## 1. 五种“版本”

| 概念 | 字段/表 | 作用域 | 语义 |
|---|---|---|---|
| 提交序号 | `state_deltas.seq` | 全局 | `BIGSERIAL`，跨项目单调递增；重放按它排序，不按 `state_version`。 |
| 状态版本 | `projects.state_version` / `state_deltas.state_version` | 项目 + 当前分支 | 从 `0` 开始，每提交一个 Delta +1。回滚会把它设回目标值，并切到新分支。 |
| 分支号 | `projects.current_branch` / `state_deltas.branch_no` / `narrative_branches.branch_no` | 项目 | 新项目为 `#1`；每次回滚 fork 出 `max(branch_no)+1`。 |
| 规划版本 | `plan_versions.version` / `*.plan_version_id` | 项目 | 独立于 Delta 日志的规划工件版本；MVP 只有 `v1 initial`，不参与运行时重放。 |
| 正文版本 | `chapter_versions.version` | 章节 | 每次成功渲染 +1；同一章节只有一个 `is_current=true`。 |

### 1.1 为什么 `state_version` 可以回退

`state_version` 是“当前分支上的逻辑版本”，不是全局提交序号。回滚到 `v1`
后：

- 旧分支 `#1` 的 Delta 仍是 `superseded`，但保留 `state_version=2`、
  `state_version=3` 等历史坐标；
- 新分支 `#2` 从 `fork_state_version=1` 开始，项目 `state_version=1`；
- 新分支上第一次提交得到 `v2`，不会与旧分支的 `v2` 冲突，因为重放按
  `(project_id, branch_no, state_version)` 取数。

全局审计仍可用 `seq` 排序，不会因为分支回退而丢失顺序。

## 2. 分支谱系

`narrative_branches`：

| 列 | 含义 |
|---|---|
| `branch_no` | 项目内分支号，唯一 `(project_id, branch_no)` |
| `parent_branch_id` | fork 来源分支；首分支为空 |
| `fork_state_version` | 从父分支哪个状态版本 fork |
| `reason` | 回滚原因（来自 `rollback_records.reason`） |

回滚流程：

1. 校验目标版本在当前分支上存在（`0 <= target <= max(state_version)`）。
2. 取目标版本的状态（`replay_branch(source_branch, target)`）。
3. 新建分支 `new_branch_no`，父分支为当前分支，`fork_state_version=target`。
4. 把当前分支上 `state_version > target` 的 `committed` Delta 标记为
   `superseded`，写 `superseded_at` 与 `superseded_by=rollback_record.id`。
5. 受影响章节置为 `invalidated`；旧正文版本 `is_current=false`。
6. 失效由被回滚 Delta 派生的 `beat_render_specs`。
7. 项目切到新分支，`state_version=target`；写新分支的 baseline 快照；
   把运行时状态表恢复为目标状态。
8. 写 `rollback_records`（来源/目标分支、版本、受影响章节、Delta 数）。

### 2.1 祖先校验（MVP 边界）

当前实现要求“回滚目标必须是当前分支上已存在的版本”，因此不能直接从
一个非当前分支的旧版本 fork。要查看旧分支，使用 `replay_as_of` 并显式传
`branch_no`。跨分支 fork 属于后续能力，未在 UI 暴露。

## 3. 重放

```text
replay_current(project)
  = replay_branch(branch=current_branch, target=state_version, include_superseded=true)

replay_as_of(project, version, branch_no?)
  = 校验 version ∈ [0, max(state_version | snapshot) on branch]
    replay_branch(branch, version, include_superseded=true)
```

`replay_branch` 的步骤：

1. 找该分支上 `state_version <= target` 的最新快照；没有则从空状态开始，
   `base_version=0`。
2. 取该分支 `base_version < state_version <= target` 的 Delta，按 `seq`
   排序；默认包含 `superseded`，以便历史版本可检查。
3. 对每条 Delta 的 item 依次执行纯函数 `apply_item_pure`。
4. 重新计算 goal 汇总，避免依赖被回滚的运行时副作用。
5. 写回 `state_version` 与 `branch_no` 作为返回视图元数据。

`reconcile` 用当前分支重放结果与运行时表逐表比较，返回差异；它是“投影器
是否偏离 Delta 日志”的自检，不是修复工具。

## 4. 幂等与并发

| 机制 | 键 | 行为 |
|---|---|---|
| Delta 幂等 | `(project_id, idempotency_key)` | 同键同 payload 返回首次结果（`idempotent_replay=true`）；同键不同 payload 返回 409 `IdempotencyMismatch`。 |
| 状态乐观锁 | `expected_state_version` | 与项目当前版本不一致返回 409 `VersionConflict`。 |
| 项目写串行化 | `pg_advisory_xact_lock(hashtext(project_id))` | 同项目 Delta/渲染/回滚串行。 |
| 渲染幂等 | `render_jobs(project_id, idempotency_key)` | 已成功任务直接返回其 `chapter_version_id`。 |
| 校审轮次 | `(chapter_version_id, round)` 唯一 | 同一正文版本可多轮校审，轮次递增。 |
| Spec 版本 | `(beat_id, spec_version)` 唯一 | 新 Spec 取该 Beat 历史最大版本 +1，避免回滚后复用旧版本号。 |

## 5. 正文版本

- 每次渲染插入新的 `chapter_versions` 行，`version = max(chapter version)+1`。
- 同一章节通过部分唯一索引 `uq_chapter_one_current` 保证只有一个
  `is_current=true`；渲染时旧版本先置为 `false`。
- 版本记录 `state_version`、`beat_map`、`plan_version_id`，用于回答“这段正文
  由哪个状态版本、哪版规划渲染而来”。
- 回滚只把受影响的版本置为非当前，不删除正文。
- 校审必须绑定当前正文版本，且校审时项目 `state_version` 必须与版本一致。

## 6. 快照

- 唯一键：`(project_id, branch_no, state_version)`。
- `kind`：`baseline`（创建/回滚）、`periodic`（每 N 个版本）、
  `chapter_finalize`。
- `checksum` 是快照 JSON 的哈希；当前重放尚未在 checksum 不匹配时自动降级，
  这是已记录的后续项。
- 快照是缓存，不是事实源：删除快照后仍可从 Delta 全量重放。

## 7. API 参数

| 参数 | 位置 | 说明 |
|---|---|---|
| `branch_no` | `GET /api/projects/{id}/state/replay` | 省略时用当前分支。 |
| `version` | `GET .../state/replay` | 目标状态版本；超出该分支历史返回 422。 |
| `expected_state_version` | `POST .../deltas`、导演 `select/custom` | 轮次级乐观锁。 |
| `X-Idempotency-Key` | Delta / 选项 / 渲染写接口（可选） | 路由层按接口生成默认键；客户端可显式传入。 |
| `target_version` | `POST .../rollback` | 必须是当前分支上存在的版本。 |

## 8. 明确偏离

- 设计文档中的 `replay_to` 被拆成 `replay_current` / `replay_as_of`。
- `state_version` 从“全局状态版本”收窄为“项目/分支本地版本”；全局顺序由
  `seq` 承担。
- 回滚是 fork 而非原地覆盖；`narrative_branches` 为新增表。
- 规划版本尚未参与 `StateView`，只作为规划工件与快照的血缘字段。
