# 章节状态机

> 实现位置：`backend/app/services/projects.py`、`director.py`、`render.py`、
> `backend/app/services/state/rollback.py`。
> 数据库枚举见 `docs/contracts/enums.md`。

## 状态

```text
outlined ──start session──▶ directing ──goal reached──▶ goal_reached ──render──▶ rendered
                               │                                                  │
                               │                                     review pass ──▶ reviewing ──finalize──▶ finalized ──▶ published
                               │                                                  │
                               │                                     review fail ──▶ fixing
                               │                                                    
                               └────────── new Delta (from rendered/reviewing/fixing)
                               
any non-terminal state ──rollback supersedes its Delta──▶ invalidated
```

`goal_reached` 由「目标双达成」写入：`goals.progress >= 100`，或
`structural_completion >= 0.9` 且 `must_happen` 全覆盖（PRD 7.4）。
进入该状态后章节仍可渲染/校审/定稿，但**不再接受新的 Delta 或导演会话**；
要改剧情必须先回滚。

`ready_to_render` 是保留状态：用于“Beat/Spec 已分配、等待渲染任务”的中间态。
MVP 的同步渲染允许 `directing → rendered` 直接发生；门禁不要求先进入
`ready_to_render`。

## 合法迁移

| 从 | 事件 | 到 | 实现 |
|---|---|---|---|
| `outlined` / `ready_to_render` | 创建导演会话 | `directing` | `director.start_session` |
| `directing` | 提交 Delta（目标未达成） | `directing` | `state.commit_delta` |
| `outlined` / `directing` / `ready_to_render` / `invalidated` | 提交 Delta 且目标双达成 | `goal_reached` | `state.commit_delta` |
| `rendered` / `reviewing` / `fixing` / `ready_to_render` / `invalidated` | 提交新 Delta | `directing` | `state.commit_delta` |
| `directing` / `goal_reached` / `ready_to_render` / `rendered` / `reviewing` / `fixing` | 渲染成功 | `rendered` | `render.render_chapter` |
| `rendered` / `reviewing` / `fixing` | 校审通过 | `reviewing` | `render.review_chapter` |
| `rendered` / `reviewing` / `fixing` | 校审未通过 | `fixing` | `render.review_chapter` |
| `reviewing` | 定稿 | `finalized` | `render.finalize_chapter` |
| `finalized` | 人工发布（预留） | `published` | 未在 MVP 开放 |
| `directing` / `ready_to_render` / `rendered` / `reviewing` / `fixing` / `finalized` / `published` | 回滚命中该章 | `invalidated` | `state.execute_rollback` |

## 门禁

1. **提交 Delta**
   - `finalized` / `published` 章节拒绝任何 Delta，必须先回滚。
   - `goal_reached` 章节拒绝任何 Delta：目标已达成，继续推进会破坏达成度口径。
   - 选项来源必须携带 `option_id`，并重新校验 `action_contract`。
   - 同一项目用 `pg_advisory_xact_lock` 串行化；`expected_state_version`
     不一致返回 409。
2. **导演会话**
   - `finalized` / `published` / `goal_reached` → 409，先回滚或先渲染。
3. **渲染**
   - `finalized` / `published` → 409，提示先回滚。
   - `invalidated` → 409，必须先提交新 Delta。
   - 当前分支上所有 `must_enact` 的 Delta item 必须 `presentation_state=assigned`
     且恰好一个 primary `enact` Beat。
   - 没有 Beat 的章节不能渲染。
4. **校审**
   - 必须存在 `is_current=true` 的正文版本。
   - 正文版本的 `state_version` 必须等于项目当前 `state_version`。
   - 通过线取 `platform_profiles.review_pass_score`；硬检查失败则整体不通过。
5. **定稿**
   - 必须存在当前正文版本。
   - 必须存在该版本 `passed=true` 的校审报告。
   - 定稿写入 `chapter_finalize` 快照，并冻结正文与状态。

## 回滚后的章节

- 被回滚 Delta 涉及的章节进入 `invalidated`，旧正文版本保留但
  `is_current=false`。
- `invalidated` 章节不能渲染/校审/定稿；提交新 Delta 后回到 `directing`。
- 回滚到章节之前的版本时，受影响章节以 `rollback_records.invalidated_chapter_ids`
  记录，前端“回滚与分支”页可直接看到。
- 回滚不会删除 `chapter_versions`；重新渲染会生成新的版本号，并在该章内保持
  只有一个 `is_current`。

## 未实现（明确留白）

- `published` 的发布入口与平台回写。
- `ready_to_render` 的异步渲染任务抢占；MVP 使用进程内同步渲染。
- 章节重规划（replan）后的 `superseded` 规划状态；当前只支持单章节 Demo。
