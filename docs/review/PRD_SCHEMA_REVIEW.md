# NovelDirector PRD / Schema / M1 复审报告（v1.2.1）

| 项目 | 内容 |
|---|---|
| 评审日期 | 2026-10-25 |
| 评审对象 | `docs/PRD-AI商业网文共创平台.pdf`（22 页，v1.2.1）<br>`docs/schema.sql`（957 行，41 表，v1.2.1）<br>`docs/M1-StateService接口与模块设计.pdf`（7 页，v1.0） |
| 评审方式 | 全文读取 + 逐表核对 + 枚举/字段/约束交叉比对；未执行数据库迁移或测试 |
| 评审性质 | 未修改 PRD、Schema 或 M1 设计；新增评审与架构文档 |
| 结论口径 | 区分「文档事实」「评审结论」「建议方案」「待决策」，不以推测代替证据 |

> 本报告是 2026-10-25 的设计评审快照，保留当时的证据与判断，不回填实现结果。
> P0/P1 的处置与实现偏离见 `docs/architecture/DECISIONS.md` 与
> `docs/architecture/IMPLEMENTATION_PLAN.md`；契约见 `docs/contracts/`。
> 原文“仓库当前没有应用代码”等表述仅代表评审时点，现已过时。

---

## 1. 复审结论摘要

### 1.1 一句话结论

v1.2.1 确实修复了上一轮评审的大部分**结构性缺口**（规划 baseline、ActionContract、有限规则包、渲染任务、Spec 版本、正文版本状态血缘、单 current 约束），但**M1 设计文档与 `schema.sql` 尚未形成同一份可执行契约**；同时「任意历史版本可重放」「回滚后仍可审计」「每条 DeltaItem 恰有一个主呈现」这三项核心承诺仍存在语义漏洞。

更准确的判断是：

> **产品方向成立，数据库骨架已达到可讨论迁移的程度；但 M1 现在不能按文档直接实现，必须先完成一次「契约冻结」，再进入编码。**

### 1.2 本轮最重要的五个判断

1. **回滚会破坏被回滚版本的可重放性。** 被置为 `superseded` 的 Delta 被重放算法排除；在没有对应快照的版本点上，回滚后仅靠 Delta 日志无法再重放被放弃的版本。这与 PRD「任意历史时点状态可唯一重放」以及 M1 T-REPLAY「每个版本点对账为空」直接冲突。
2. **M1 的字段字典与 Schema 实际列大面积不一致。** `character.current_goal/emotion/power_state`、`relationship.trust/stance/secrets`、`goals.progress`、`truth_fragments.revealed_level` 等字段在 Schema 中不存在；`delta_source` 枚举、`state_version_after`、`chapter_status.goal_reached` 也不匹配。按 M1 原样实现会在提交事务第 4～10 步直接失败。
3. **规划工件与运行时 baseline 仍没有可追溯的连接。** `plan_versions` 只是 JSONB 快照，`goals/chapters/scenes/beats` 没有 `plan_version_id`，`projects` 没有 current plan 指针，baseline 快照也没有记录它基于哪一版规划。
4. **「恰一个主呈现」与 `offstage`、延迟呈现冲突。** M1 要求在同一个提交事务内校验「每条 item 恰一个主呈现」，但 PRD 明确 `offstage` 明细不进入任何 Spec，且主呈现 Beat 可以晚于状态生效。
5. **跨项目隔离仍有明确缺口。** `beat_delta_items`、`review_reports`、`review_issues`、`choice_options` 的 session/turn/delta 关联仍未由组合外键覆盖。这不是理论风险，一个服务层 bug 就能写入跨项目引用。

### 1.3 严重度定义

- **P0**：影响核心正确性、数据安全，或使相关模块无法按设计可靠实现；必须在对应功能开发前解决。
- **P1**：影响重要功能完整性、可靠性或维护成本；应在模块验收前解决。
- **P2**：优化项，可在核心闭环稳定后处理。

---

## 2. 文档与仓库现状

### 2.1 文档清单与关系

| 文件 | 版本/规模 | 用途 | 与其他文档的关系 |
|---|---|---|---|
| `docs/PRD-AI商业网文共创平台.pdf` | v1.2.1，22 页 | 产品范围、流程、FR、架构、LLM 契约、验收、成本 | 上位设计依据 |
| `docs/schema.sql` | v1.2.1，957 行，41 表 | PostgreSQL 16 + pgvector DDL、约束、种子 | PRD 附录 B 的完整定义 |
| `docs/M1-StateService接口与模块设计.pdf` | v1.0，7 页 | M1 模块、接口、事务、重放、回滚、测试 | PRD 5/6/7.6/7.7 + Schema 的下游实现契约 |

三份文档版本目标一致，但**版本号一致不等于契约一致**。本轮发现的问题主要不是「表少了」，而是同一概念在三份文档中使用了不同名称或不同语义。

### 2.2 仓库真实状态

```text
NovelDirector/
├── README.md
├── docs/
│   ├── PRD-AI商业网文共创平台.pdf
│   ├── schema.sql
│   ├── M1-StateService接口与模块设计.pdf
│   ├── review/
│   │   └── PRD_SCHEMA_REVIEW.md
│   └── architecture/
│       ├── SYSTEM_ARCHITECTURE.md
│       ├── DECISIONS.md
│       └── IMPLEMENTATION_PLAN.md
└── .DS_Store
```

- 不是 Git 仓库，无提交历史，无法做文档 diff。
- 没有后端、前端、迁移、测试、README、环境配置。
- `schema.sql` 头部引用的 `migrations/001_to_v1.2.1.sql` 不存在。
- 头部与 M1 引用的 `DDL执行测试报告-v1.2.md` 不在仓库中，无法复核「已真库验证」的具体结果。

### 2.3 已完成的核对

| 核对项 | 结果 |
|---|---|
| PRD 全文 | 已读 22 页 |
| M1 全文 | 已读 7 页 |
| Schema 全文 | 已读 957 行 |
| 表数量 | 41，与 PRD 附录 B 一致 |
| 枚举数量 | 22 |
| 外键数量 | 33 |
| 显式 CHECK | 9 |
| 触发器 | 4 |
| 唯一约束/唯一索引 | 约 40 处 |
| PostgreSQL 16 `ON DELETE SET NULL (column_list)` 语法 | 已对照 PostgreSQL 16 官方文档，语法成立，不是 DDL 缺陷 |
| PostgreSQL 16 + pgvector 实际执行 | **未执行**：本机为 PostgreSQL 14.23，未安装 pgvector，Docker daemon 未运行 |
| 迁移与测试 | **未执行**：仓库无迁移文件、无测试、无代码 |

---

## 3. 上一轮 P0/P1 的闭环情况

> 判定标准：只有「文档与 Schema 都已给出可执行、可验证的修正」才算闭环；仅增加字段或仅增加说明，记为「部分闭环」。

| 上一轮问题 | 当前状态 | 证据与残余问题 |
|---|---|---|
| P0-01 Delta 日志覆盖不全；baseline 时点错误 | **部分闭环** | PRD FR-ST-01/5.6 已把 baseline 改为规划批准时生成，并纳入角色初始状态、初始持有、已埋伏笔；Schema 有 `state_snapshots.kind='initial'`。残余：规划工件与 baseline 无 `plan_version_id` 关联；`goals` 被纳入 StateView，但创建不在 Delta 日志中（见 P0-03）。 |
| P0-02 ChoiceOption 无法确定性过滤 | **基本闭环（设计层）** | `choice_options.action_contract`（schema.sql:530）+ PRD 7.7 八类硬规则 + M1 `validate_option`。残余：`world_bibles.rules` 没有 `rule_type/params` 结构（见 P1-01）。 |
| P0-03 回滚/分支/工件版本关系不完整 | **部分闭环** | 新增 `plan_versions`、`beat_render_specs.spec_version`、`chapter_versions.state_version`、单 current 索引。残余：无分支谱系；无规划版本行级关联；`beat_render_runs` 无 `chapter_version_id`（见 P0-01、P0-03、P1-02）。 |
| P0-04 时间循环无法由单条 Delta 表达 | **部分闭环（语义仍延后）** | 新增 `world_bibles.loop_policy`、`loop_iterations.start_snapshot_id/archive_snapshot_id`；M1 预留命令通道。残余：`chapters/scenes/beats` 无 `loop_iteration`；关系/剧情线/伏笔无统一 scope 字段；M1 明确把完整语义推到 loop 里程碑。 |
| P0-05 跨项目完整性漏洞 | **部分闭环** | `delta_items.project_id` + 归属触发器；`scenes/beats/chapters` 组合外键；`beat_render_specs` 组合外键。残余：见 P0-05。 |
| P0-06 Beat 级渲染/任务/血缘无模型 | **基本闭环** | `render_jobs`、`beat_render_runs`、`chapter_versions.state_version`、单 current 索引。残余：`beat_render_runs` 缺 `chapter_version_id`，唯一性按 Beat 全局而非章节版本（见 P1-02）。 |
| P0-07 「恰一个 enact 主呈现」未在库中成立 | **部分闭环** | 新增 `CHECK (NOT is_primary OR mode='enact')` 与 `uq_delta_item_primary`。残余：仍只保证「至多一个」，且与 offstage/延迟呈现冲突（见 P0-04）。 |

**结论**：不能把 v1.2.1 视为「上一轮 P0 已全部关闭」。更准确的表述是「上一轮指出的结构缺口大部分已补上，但新的执行契约尚未收敛」。

---

## 4. P0 问题

### P0-01：回滚使被放弃版本不可重放，破坏「任意版本可重放」与 T-REPLAY

**涉及文档/位置**

- PRD FR-ST-01、5.6、M1 §8、§9、T-REPLAY。
- `schema.sql:473-495`（`state_deltas`）、`:583-597`（`state_snapshots`）、`:599-610`（`rollback_records`）。

**文档事实**

- PRD 5.6：回滚时把目标版本之后、当前分支的 committed Delta 批量置为 `superseded`；事实源是「未 superseded 的 committed DeltaItem」。
- M1 §8：重放取「`status=committed` 且未 superseded」的 DeltaItem。
- M1 §9：`execute_rollback` 把 `seq` 大于目标点的 committed Delta 批量置 superseded。
- M1 T-REPLAY：灌入 ≥200 条混合 Delta（含 2 次回滚），**对每个版本点 reconcile，要求全部 diffs 为空**。

**评审结论**

这是一个自相矛盾的不变量，不是措辞问题：

1. 设 v1 有 Delta A，v2 有 Delta B；回滚到 v1 后 B 被置为 superseded。
2. 此时 `replay_to(v2)` 只取未 superseded 的 Delta，若 v2 没有单独的快照，得到的是 v1 的状态，不是 v2。
3. 因此「任意版本可重放」在第一次回滚后就不成立；M1 只在章定稿与每 20 个版本生成快照，T-REPLAY 对大多数版本点对账必然非空。
4. 更严重的是，回滚目标本身没有「分支祖先」校验。`state_version` 是项目级单调值，但 `branch_no` 没有谱系表；一个来自已放弃分支的 `target_version` 也能被接受，导致 supersede 掉错误区间的 Delta。

另外，M1 §9 用「`seq` 大于目标点」筛选要 supersede 的 Delta，但 `seq` 是全局 `BIGSERIAL`（schema.sql:475），`target_version` 是项目级 `state_version`（schema.sql:487）。这两个序列不同，跨项目并发时 `seq > target_version` 不是「该项目的版本之后」。

**影响**

- 「状态库是小说本身」「回滚可重放恢复」缺少可证明的实现。
- M1 的核心验收项 T-REPLAY 无法按文通过。
- 若按现状实现，回滚可能污染审计历史，或让作者无法再查看/恢复被放弃的版本。

**建议修正**

1. 明确版本模型是**线性版本 + 分支谱系**，而不是单纯 supersede：
   - 新增 `narrative_branches(id, project_id, parent_branch_id, fork_state_version, reason, created_at)`。
   - `state_deltas.branch_no` 必须写入实际分支；`projects.current_branch` 只是指针。
   - `rollback_records` 记录 `source_branch_no`、`target_branch_no`、`target_state_version`，并校验目标版本是当前分支的祖先。
2. 重放语义按用途拆分：
   - `replay_current(project)`：只重放当前分支、未 superseded 的 Delta。
   - `replay_as_of(project, version)`：允许重放历史分支上「当时有效」的 Delta；superseded 只影响当前态，不删除历史可重放性。
   - 若坚持「历史版本只靠快照」，必须明确 FR-ST-01 的「任意版本」不包含被回滚放弃的版本，并修改 T-REPLAY。
3. 回滚筛选条件改为 `state_version > target_state_version`（同项目），不要用 `seq` 比较。
4. 回滚本身产生的 `system_auto` Delta 必须显式定义：它属于新分支的第 1 条，还是只写 `rollback_records`？PRD 5.6 要求写，M1 §9 未写，需要统一。

**迁移/接口影响**

- 新增 `narrative_branches` 表；`state_deltas`/`rollback_records` 增加分支字段。
- `replay_to` 的语义需要重新定义，可能拆成两个方法。
- M1 T-REPLAY 需要按「当前分支版本」与「历史分支版本」分别定义期望。

**验证方式**

- 构造 v1(A) → v2(B) → rollback(v1) → v3(C) → rollback(v3)。
- 断言：`replay_current` 等于当前表；`replay_as_of(v2)` 能恢复 v2；非祖先 target 被拒绝；跨项目 `seq` 不参与判断。

**状态**：未解决。**这是 M1 编码前的第一阻断项。**

---

### P0-02：M1 可执行契约与 Schema 不一致，提交事务无法按文档落库

**涉及文档/位置**

- M1 §3.1（`DeltaDraft` / `DeltaItemIn`）、§5 步骤 6/10/11、§6 Projector 映射表。
- `schema.sql:34`、`:45`、`:378-396`、`:473-518`、`:499-518`。

**文档事实（可直接对照的硬冲突）**

| M1 写法 | Schema 实际 | 后果 |
|---|---|---|
| `DeltaDraft.source: Literal["system_option","custom_input","review_fix","rollback","system_loop_reset"]`（M1 §3.1） | `delta_source` 枚举只有 `system_option/user_custom/system_auto/system_loop_reset`（schema.sql:45） | `custom_input`、`review_fix`、`rollback` 三种来源 INSERT 直接失败；`system_auto` 反而没有对应入参 |
| `state_deltas.state_version_after`（M1 §5 步骤 6、11） | 列名是 `state_version`（schema.sql:487）；`state_version_after` 在 `chapters` 上（schema.sql:389） | 写日志/回填字段不存在 |
| `chapters.status = goal_reached`（M1 §5 步骤 10） | `chapter_status` 无 `goal_reached`（schema.sql:34） | 目标达成时 UPDATE 枚举失败 |
| `seq = 项目内递增`（M1 §5 步骤 6） | `seq BIGSERIAL UNIQUE` 是全局序列（schema.sql:475） | 项目内不连续；T-ROLLBACK「新提交 seq 连续」不成立 |
| `DeltaItemIn.note`（M1 §3.1） | `delta_items.reason`（schema.sql:515）；PRD A.9 也是 `reason` | 字段丢失或写入错误列 |
| `character / status·core_fear·current_goal·emotion`（M1 §6） | `characters` 只有 `status`、`core_fear`、`core_desire`、`flaw`、`arc` 等；没有 `current_goal`、`emotion`（schema.sql:184-202） | Projector handler 无法实现 |
| `character / power_state → characters.power_state`（M1 §6） | `characters` 无 `power_state`；只有 `plugin_data JSONB`（schema.sql:199） | 同上 |
| `relationship / trust·stance·secrets ... (from,to,fact_key)`（M1 §6） | `character_relationships` 只有 `relation_type`、`affinity`、`note`、`last_changed_chapter`；无 `fact_key`（schema.sql:204-217） | upsert 键不存在 |
| `item_holding / acquired·consumed·lost·transferred`（M1 §6） | `delta_items` 注释的字段是 `gain/lose/use/destroy/transfer`（schema.sql:509） | 白名单不一致，提交被拒或语义漂移 |
| `foreshadow / planted·advanced·revealed·abandoned`（M1 §6） | 注释字段是 `plant/reinforce/reveal/close`（schema.sql:510） | 同上 |
| `truth_fragment ... truth_fragments.revealed_level`（M1 §6） | `truth_fragments` 无 `revealed_level`；只有 `revealed_chapter`（schema.sql:341-355） | Projector 目标列不存在 |
| `goal / progress → goals.progress (0–100)`（M1 §6） | `goals` 无 `progress`；只有 `structural_completion NUMERIC(4,3)` 0–1（schema.sql:292） | 目标进度无法投影 |
| `character_knowledge.known_at_chapter=当前章`（M1 §6） | 存在 `known_at_chapter`，但同时有 `known_at_loop` 与 `retention`（schema.sql:219-233） | 需明确当前轮次来源，否则循环题材会写错作用域 |

**评审结论**

这不是「文档笔误」级别的问题，而是**没有一份被双方共同引用的字段字典**。M1 把 Projector 描述成「每个 `(entity_type, field)` 一个 handler」，但 Schema 没有为这些组合提供列；`delta_items` 的白名单只存在于注释里，没有数据库函数或约束。

按 M1 原样实现，最乐观的结果是大量 handler 写成 `plugin_data` 或 `arc` 的自由 JSON，最坏的结果是每个 handler 自行发明语义，导致重放与当前表不可对账。

**影响**

- M1 的提交事务从第 4 步（结构校验）开始就与 Schema 不一致。
- 重放器与 Projector 无法共享同一套 apply 逻辑，P0-01 的对账问题会被放大。
- `review_fix` / `rollback` 来源缺失，意味着「校审后修复」与「回滚说明 Delta」无法按 PRD 记账。

**建议修正**

1. 建立唯一事实源 `docs/contracts/delta_field_dictionary.yaml`（或 Python 常量），至少包含：
   - `entity_type`
   - `field`
   - 目标表/列
   - `to_value` JSON Schema
   - CAS 规则（比较列/合并方式）
   - 是否允许新建实体
   - 是否可 offstage
2. 由该字典生成三处：
   - `delta_items` 的 DB 校验函数（至少校验 `entity_type × field` 合法）；
   - Pydantic 判别联合；
   - M1 Projector 注册表。
3. 字段命名二选一，不要三套：
   - 建议保留 Schema/PRD A.9 的 `reason`，删除 M1 的 `note`；
   - `delta_source` 增加 `custom_input`/`review_fix`/`rollback`，或把 M1 改成 `user_custom`/`system_auto` 并明确 review_fix 用哪个值。
4. `state_deltas` 统一用 `state_version`；`chapters.state_version_after` 保留为章级缓存，不要混用。
5. 章节目标达成不要复用 `chapter_status` 的非法值：新增 `ready_to_render` 状态，或用 `chapters.goal_reached_at` 字段 + `directing` 状态表达。
6. `seq` 明确为全局提交序号；项目内顺序用 `(project_id, state_version)`。若产品需要「项目内连续 seq」，改成 `project_seq` 并加 `UNIQUE (project_id, project_seq)`。

**迁移/接口影响**

- 枚举 `ALTER TYPE ... ADD VALUE`（不可回滚，需要迁移策略）。
- `delta_items` 增加校验函数/触发器。
- M1 的 `DeltaDraft` 与 `DeltaItemIn` 需要 breaking change。
- 前端/接口契约需要同步。

**验证方式**

- 契约测试：对每个 `(entity_type, field)` 生成一条最小 Delta，断言能提交、能投影、能重放、能对账。
- 负例：白名单外组合、错误枚举、错误列名全部在写库前被拒绝。
- Schema 与 Pydantic 枚举一致性测试。

**状态**：未解决。**这是 M1 编码前的第二阻断项。**

---

### P0-03：规划版本、baseline 与运行时 StateView 的作用域未闭合

**涉及文档/位置**

- PRD FR-ST-01、5.6 注、7.6；M1 §3.2 `StateView`、§8 重放范围、`ensure_baseline`。
- `schema.sql:264-277`（`plan_versions`）、`:96-118`（`projects`）、`:583-597`（`state_snapshots`）。

**文档事实**

- `plan_versions` 只有 `plan_snapshot JSONB`，没有 `is_current`，`projects` 没有 `current_plan_version_id`。
- `goals/chapters/scenes/beats` 没有 `plan_version_id`。
- `state_snapshots` 没有 `plan_version_id`。
- M1 §3.2 的 `StateView` 包含 `goal_progress`；§8 又说「重放范围仅运行时状态，规划工件不在范围内」。
- PRD FR-ST-01 说 baseline 是「规划批准时生成的运行时初始状态快照」，但 `goals` 的结构完成度会在后续 Delta 中变化。

**评审结论**

`goal_progress` 同时被当作「规划工件」和「运行时状态」，这是当前最容易被忽略的语义裂缝：

1. 如果 replay 不包含 goals，那么 `StateView.goal_progress` 无法从日志重建，`reconcile` 必然在 goal 表上产生 diff。
2. 如果 replay 包含 goals，那么 baseline 必须包含规划批准时的 goals 初始值，但 `plan_versions` 与 `state_snapshots` 没有关联，无法知道 baseline 对应哪一版规划。
3. 规划重跑（replan）后，旧的 `scenes/beats` 是否保留？新的 Delta 指向哪个 Beat？`plan_versions` 只是快照，没有行级有效性标记，无法回答。
4. `ensure_baseline` 是「规划批准时」调用，但 M1 没有定义规划批准的动作、幂等键或与 `plan_versions` 的绑定。

**影响**

- 「任意版本对账 diffs 为空」在 replan 后无法保证。
- 回滚到旧章节时，可能把新规划的 Scene/Beat 与旧状态混用。
- 目标进度（`structural_completion`）与规划版本脱钩，校审/定稿无法判断用的是哪一版章纲。

**建议修正**

1. 给 `plan_versions` 增加 `is_current`（部分唯一索引 `(project_id) WHERE is_current`）或 `projects.current_plan_version_id`。
2. 给 `goals/chapters/scenes/beats` 增加 `plan_version_id`，或至少给 `scenes/beats` 增加 `plan_version_id` 并在 Delta/Spec 中记录来源。
3. 给 `state_snapshots` 增加 `plan_version_id`；baseline 必须记录「基于哪一版规划」。
4. 明确 `StateView` 的边界：
   - 方案 A（推荐）：`StateView` 只含运行时状态；`goal_progress` 单独由 PlanningService 读取，ReconcileReport 分「运行时」与「规划」两段。
   - 方案 B：`StateView` 含 goals，则 goals 的创建/初始值必须进入 baseline，且 replan 必须生成新的 baseline 或迁移规则。
5. 定义 replan 的语义：旧 plan version 保留、旧 Scene/Beat 标记 `superseded`、新 Delta 只能引用当前 plan 的 Beat。

**迁移/接口影响**

- 新增列/索引；`StateView` 契约变更。
- `reconcile` 返回结构可能需要分段。
- `ensure_baseline` 需要接收 `plan_version_id`。

**验证方式**

- 规划 v1 → baseline → 推进 → replan v2 → 继续推进 → 回滚到 v1。
- 断言：旧 Scene/Beat 不被新 Delta 引用；对账能区分运行时与规划差异；baseline 能指出所属 plan version。

**状态**：未解决。

---

### P0-04：「每条 DeltaItem 恰有一个 enact 主呈现」与 offstage / 延迟呈现冲突

**涉及文档/位置**

- PRD 7.6（呈现方式四选一、offstage 不进 Spec、主呈现可晚于状态生效）。
- M1 §5 步骤 9（本事务内校验「每条 item 恰一个主呈现 + ≥1 主呈现存在」）。
- `schema.sql:565-578`（`beat_delta_items`）。

**文档事实**

- PRD 7.6：`offstage` 明细「不进入任何 Spec 的 facts_to_present，但状态照常生效」。
- PRD 7.6：状态生效时点与呈现时点解耦，主呈现 Beat 可以排在本场靠后位置。
- Schema 只保证「至多一个 primary」，注释明确「至少一个由 StateService 在分配事务内延迟校验」。
- M1 步骤 9 要求在本 Delta 的提交事务内完成 Spec 派生并校验「每条 item 恰一个主呈现」。

**评审结论**

三个约束不能同时成立：

1. `offstage` 明细按定义永远没有主呈现；若执行「每条 item 恰一个」的校验，所有 offstage Delta 都会被拒绝。
2. 跨场/跨 Beat 的延迟呈现意味着提交时可能还没有目标 Beat；若必须在同一事务内分配，就只能强行塞进当前场景，违反「呈现时点解耦」。
3. 若放宽到「提交后最终必须有」，则需要一个可查询的 `presentation_state`（pending/assigned/offstage），否则无法知道哪些 item 还没分配，也无法在章渲染前做门禁。

**影响**

- 按 M1 实现，offstage 机制不可用，或校验被静默绕过。
- 按 PRD 实现，M1 的「恰一个」验收无法通过。
- 章渲染可能漏写已生效的状态变化，或把幕后事件强行演出来。

**建议修正**

1. 给 `delta_items` 增加 `presentation_requirement`：`must_enact | may_mention | offstage`，或从 `field` 推导。
2. 给 `beat_delta_items` 增加分配状态；或者新增 `delta_item_presentations(delta_item_id, status, beat_id, mode)`。
3. 把不变量拆成两个：
   - **提交时**：`offstage` 不得有 primary；非 offstage 的 item 允许 `pending`。
   - **章渲染前**：所有 `must_enact` 的 item 必须恰有一个 primary，且 `mode='enact'`；`offstage` 必须零个。
4. 在 `ReviewService` 或 `RenderService` 的章级门禁中执行第二类校验，而不是在 Delta 提交事务中。

**迁移/接口影响**

- `delta_items` / `beat_delta_items` 增加字段；Spec 派生接口需要返回 pending 列表。
- M1 步骤 9 的验收条件需要改写。

**验证方式**

- offstage Delta 能提交，且不进入 Spec。
- 延迟呈现：提交时 pending，章渲染前未分配则拒绝渲染。
- 两个 primary、primary+mention、primary 非 enact 均被拒绝。

**状态**：未解决。

---

### P0-05：跨项目隔离仍有组合外键未覆盖

**涉及文档/位置**

- PRD 6.2「关键实体组合外键」、10 章安全。
- `schema.sql:520-542`（`choice_options`）、`:649-680`（`review_reports`/`review_issues`）、`:565-578`（`beat_delta_items`）、`:473-495`（`state_deltas`）。

**文档事实与缺口**

| 表/列 | 现状 | 缺口 |
|---|---|---|
| `beat_delta_items.beat_id` | `REFERENCES beats(id)` | 只保证 Beat 存在，不保证 `delta_item` 与 Beat 同项目 |
| `beat_delta_items.delta_item_id` | `REFERENCES delta_items(id)` | 同上；可把 A 项目的 DeltaItem 分配到 B 项目的 Beat |
| `review_reports` | 无 `project_id` | 无法用组合外键约束章节归属；跨项目报告只能靠应用层 |
| `review_issues.beat_id` | `REFERENCES beats(id)` | Beat 可以属于另一章节/另一项目 |
| `choice_options.session_id` | `REFERENCES director_sessions(id)` | 未校验 session 属于同一 `project_id` |
| `choice_options.turn_id` | `REFERENCES director_turns(id)` | 未校验 turn 属于同一 session |
| `choice_options.state_delta_id` | `REFERENCES state_deltas(id)` | 未校验 delta 属于同一项目 |
| `state_deltas.session_id` | `REFERENCES director_sessions(id)` | 未校验 session 属于同一项目 |
| `review_reports.chapter_version_id` | 组合外键到 `chapter_versions(chapter_id,id)` | 已修复；但 `review_reports` 本身没有项目约束 |

**评审结论**

v1.2.1 的组合外键覆盖比 v1.2 明显更好，但仍不是「全面防护」。`beat_delta_items` 是最危险的一处：它同时连接 DeltaItem 与 Beat，却没有 `project_id`/`chapter_id`，数据库无法阻止跨项目分配。`review_reports` 缺 `project_id` 则使「校审报告只属于本项目」只能靠服务层。

**影响**

- 一个 repository 查询漏加 `project_id` 就能造成跨项目数据污染。
- 与 PRD「关键实体组合外键」的安全承诺不一致。
- 审计导出时可能把其他项目的正文/报告带入。

**建议修正**

1. `beat_delta_items` 增加 `project_id`、`chapter_id`，并用组合外键：
   - `(project_id, beat_id) → beats(project_id, id)`
   - `(project_id, chapter_id) → chapters(project_id, id)`
   - `(project_id, delta_item_id) → delta_items(project_id, id)`（需给 `delta_items` 加 `UNIQUE (project_id, id)`）
2. `review_reports` 增加 `project_id NOT NULL`，并用 `(project_id, chapter_id)`、`(project_id, chapter_version_id)` 组合外键。
3. `review_issues` 增加 `chapter_id`/`project_id`，或改成通过 `report_id` 反查并加触发器校验 Beat 归属。
4. `choice_options` / `state_deltas` 的 session/turn/delta 关联增加组合外键：
   - `director_sessions` 增加 `UNIQUE (project_id, id)`
   - `director_turns` 增加 `UNIQUE (session_id, id)` + `project_id`
   - `state_deltas` 增加 `UNIQUE (project_id, id)`
5. 所有 repository 强制带 `project_id`/`user_id`，并加跨项目集成测试。

**迁移/接口影响**

- 多张表加列/唯一约束/组合外键；需要数据回填。
- 若已有数据，先做孤儿/跨项目扫描。

**验证方式**

- 构造双项目 fixture，逐表尝试跨项目 INSERT，全部应失败。
- 服务层查询测试：伪造 `project_id` 不能读到他人数据。

**状态**：未解决。**数据安全 P0。**

---

## 5. P1 问题

### P1-01：硬规则的 `rule_type/params` 没有存储契约

**证据**

- PRD 7.7：每条 hard 规则必须映射到八类之一，并给出结构化参数，「存入该规则的 `rule_type/params`」。
- PRD A.6 `WorldBibleDraft.rules` 的 required 只有 `name/content/hard`，properties 只有 `name/content/hard/exceptions`。
- `schema.sql:146` 注释为 `[{id,name,content,hard,exceptions[]}]`，没有 `rule_type/params`。
- M1 §7 假设「WorldBuilder 侧已映射为 `rule_type+params`」。

**结论**：三份文档对同一条规则的形状不一致。若按 A.6 生成，运行时拿不到 `rule_type`，八类判定器无法分发；若按 PRD 7.7 生成，Schema 注释与 A.6 又不要求这些字段。

**建议**：把 `rule_type` 设为 enum/字符串必填，`params` 按规则类型给 JSON Schema；A.6 增加 required；`world_bibles.rules` 加应用层校验与版本号；未知类型在圣经确认时拒绝。

**验证**：八类规则各一条正例/反例；缺 `rule_type` 的草稿不能确认。

**状态**：未解决。

---

### P1-02：`beat_render_runs` 缺 `chapter_version_id`，血缘与唯一性范围不对

**证据**

- `beat_render_runs` 有 `render_job_id/project_id/chapter_id/beat_id/spec_id/spec_version/state_version/content`，但没有 `chapter_version_id`（schema.sql:709-728）。
- 唯一索引是 `(beat_id) WHERE is_current`（schema.sql:728），不是按章节版本。
- `chapter_versions.beat_map` 是自由 JSONB。

**结论**：无法从数据层回答「当前 `chapter_version` 由哪些 Beat run 组成」，也无法在重渲染后保留旧版本的 Beat 级血缘。每次新章版本都必须手动把所有旧 run 置非 current，容易漏。

**建议**：增加 `chapter_version_id`（可空，组装前为空）；唯一索引改为 `(chapter_version_id, beat_id) WHERE is_current` 或 `(chapter_id, beat_id, chapter_version_id)`；`chapter_versions.beat_map` 改为由 run 聚合生成或加校验。

**验证**：同一章两个版本各自拥有完整 run 集合；旧版本 run 不被新版本覆盖。

**状态**：未解决。

---

### P1-03：`chapter_versions.state_version` 可空，定稿血缘不完整

**证据**

- `chapter_versions.state_version BIGINT` 可空（schema.sql:636）。
- `review_reports` 绑定 `chapter_version_id`，但没有直接记录 `state_version`；只能间接取。
- `beat_render_specs` 没有 `plan_version_id`。

**结论**：一条正文版本可以在不知道基于哪版状态的情况下存在；定稿/校审可能把不同状态版本的正文与报告混在一起。

**建议**：`chapter_versions.state_version` 改为 NOT NULL（或至少在定稿时强制非空）；`beat_render_specs` 增加 `plan_version_id`；`review_reports` 增加 `state_version` 快照字段，便于审计。

**验证**：定稿 API 拒绝 `state_version IS NULL` 的正文版本；报告与正文的状态版本一致。

**状态**：未解决。

---

### P1-04：`delta_items` 归属触发器只覆盖 6 类实体

**证据**

- `validate_delta_item_project()` 只处理 `character/item_holding/thread/foreshadow/truth_fragment/goal`；`relationship/knowledge/timeline/world` 直接 `RETURN NEW`（schema.sql:854-883）。
- 注释承认这些由 StateService 校验 + 巡检覆盖。

**结论**：数据库最后一道防线对四类实体缺失。对 `timeline` 尤其危险，因为事件可以引用其他项目的时间线。

**建议**：为 `relationship` 校验 `(project_id, from_character/to_character)`；为 `knowledge` 校验 `character_id` 归属；为 `timeline` 校验 `cause_event_id`/`scene_id` 归属；为 `world` 校验 `project_id` 对应 `world_bibles`。无法用单表触发器表达的，用约束触发器或统一归属表。

**验证**：四类实体各构造跨项目样本，全部被拒绝。

**状态**：未解决。

---

### P1-05：M1 的验收测试不可按文执行（迁移缺失、T-RECOVERY 越界、T-CONC 期望冲突）

**证据**

1. `schema.sql:11` 引用 `migrations/001_to_v1.2.1.sql`，仓库不存在；T-BUILD 要求「迁移路径各一遍」。
2. M1 头部称「schema.sql v1.2.1（41 表，已真库验证）」；schema 头部引用 `DDL执行测试报告-v1.2.md`，仓库不存在。
3. M1 §1 明确「渲染执行 worker 在 M3；M1 只提供入队原语」，但 T-RECOVERY 要求「渲染入队后杀 worker 进程（模拟）」并验证「job 可被重新抢占续跑」。
4. T-CONC 要求「20 并发提交（同键/异键混合）；异键按锁顺序全落」，但 §5 步骤 3 的 `expected_state_version` 乐观锁会让基于同一版本的异键请求得到 `VERSION_CONFLICT`，不可能「全落」。
5. T-ROLLBACK 要求「新提交 seq 连续」，但 `seq` 是全局 `BIGSERIAL`，跨项目/其他写操作会插队。

**结论**：测试计划混合了 M1 与 M3 的范围，且至少两处期望与事务设计矛盾。按文执行会得到「测试失败但实现正确」或「为了让测试过而弱化锁」两种坏结果。

**建议**：把 T-RECOVERY 拆成 M1「快照损坏降级重放 + 事务中断」与 M3「worker 抢占续跑」；T-CONC 明确每个请求的 `expected_state_version`，分别断言成功/冲突；T-ROLLBACK 改用 `(project_id, state_version)` 连续性；补交迁移文件与 DDL 执行报告，或删除「已真库验证」表述。

**验证**：测试计划中的每条命令都能在仓库内找到对应脚本/迁移；失败期望与错误码一致。

**状态**：未解决（证据链缺口）。

---

### P1-06：PRD 7.5 与 FR-REN-01/A.8 对 Narrator 输入的表述冲突

**证据**

- PRD 7.5 节点表：Narrator 输入为「本 Beat 的 Delta + 上一 Beat 尾段 ≤300 字 + 出场角色语言」。
- PRD FR-REN-01 与 A.8：Narrator「输入只有 BeatRenderSpec；Spec 的 facts_to_present 必须全部呈现」。
- `beat_render_specs.spec` 已包含 `facts_to_present/must_include/must_not_include`。

**结论**：这是渲染契约的核心分歧。若 Narrator 直接读 Delta，会绕过「只认 Spec」的呈现分配，导致 offstage 事件被写出或 mention 被演成事实。

**建议**：以 A.8/FR-REN-01 为准，7.5 表格改为「BeatRenderSpec（内含本 Beat 需呈现的 facts）+ 上一 Beat 尾段 + 角色语言」；在 M1/M3 契约测试中禁止 Narrator 入参出现 `state_deltas`。

**验证**：Narrator 请求体 schema 只接受 Spec；传入 Delta 被拒绝。

**状态**：未解决。

---

### P1-07：append-only 触发器与 FK 删除动作冲突（策略禁止硬删，但 Schema 未表达）

**证据**

- `usage_records.user_id ON DELETE CASCADE`、`project_id ON DELETE SET NULL`（schema.sql:120-131）。
- `trg_guard_usage` 禁止 UPDATE/DELETE（schema.sql:821-829）。
- `state_deltas.project_id ON DELETE CASCADE`，同时 `guard_delta_log` 禁止 DELETE（schema.sql:473-495, 796-819）。
- 删除 `users`/`projects` 会触发 FK 动作，再被 append-only 触发器拒绝。

**结论**：PRD/schema 头部已声明「projects/users 只归档不硬删」，因此这是**策略与 DDL 不一致**，不是当前运行故障。但数据库仍允许 `DELETE`，一旦有人执行就会得到难以理解的触发器错误；备份/清理脚本也可能踩坑。

**建议**：把 FK 改为 `ON DELETE RESTRICT`；`users/projects` 加 `archived_at` 与禁止 DELETE 的触发器；或明确「硬删只能由 DBA 在维护窗口禁用触发器后执行」，并写进运维手册。

**验证**：删除被引用的项目/用户应返回明确的「必须归档」错误，而不是 append-only 异常。

**状态**：待决策（策略已定，DDL 未跟上）。

---

### P1-08：章节生命周期缺少「目标达成待渲染」状态

**证据**

- `chapter_status` 为 `outlined/directing/rendered/reviewing/fixing/finalized/published/invalidated`（schema.sql:34）。
- PRD 5.2：每轮 COMMITTED 后计算结构完成度，达标则进入 RENDERING 并锁定推进入口。
- M1 §5 步骤 10 直接写 `goal_reached`，但枚举无此值。

**结论**：生命周期无法表达「推进已完成、尚未渲染」这一关键门禁状态。用 `rendered` 表达会误导（正文还没生成），用 `directing` 又无法阻止继续推进。

**建议**：新增 `ready_to_render`（或 `goal_reached`）状态，并定义合法转移：`directing → ready_to_render → rendered → reviewing → fixing → reviewing → finalized → published`；`invalidated` 可从任意非终态进入。用触发器或服务层状态机表约束。

**验证**：状态机单测覆盖所有合法/非法转移；未 `ready_to_render` 的章节不能入队渲染。

**状态**：未解决。

---

### P1-09：`usage_records` 与渲染任务的幂等/血缘关联不足

**证据**

- `usage_records` 有 `request_id`、`provider`、`prompt_template/version`，但没有唯一约束，也没有 `render_job_id`/`beat_run_id`。
- `beat_render_runs.usage_record_id` 只指向一次调用；一次 Beat 渲染可能包含重试，无法表达多次 usage。
- PRD FR-BIL-01 要求「同幂等键重试不重复记账」。

**结论**：成本可以按项目汇总，但无法可靠回答「这次渲染任务一共花了多少、重试了几次、是否重复记账」。

**建议**：`usage_records` 加 `UNIQUE (provider, request_id)`（`request_id` 可空时用部分索引）；增加 `render_job_id`、`attempt`、`unit_price_micros`；渲染任务与 usage 一对多，靠 `render_job_id` 聚合；幂等键冲突时复用首次记录。

**验证**：同一 `request_id` 重复写入被拒绝或复用；一次重试产生两条 usage 但归属同一 job。

**状态**：未解决。

---

### P1-10：当前版本指针缺失（plan / world bible）

**证据**

- `world_bibles.current_version` 没有 FK 指向 `world_bible_versions(project_id, version)`（schema.sql:142-157）。
- `plan_versions` 没有 `is_current`，`projects` 没有 current plan 指针。
- `world_bible_versions` 只是快照，无法知道哪一版是当前生效版（除 `current_version` 整数）。

**结论**：圣经/规划可以出现「当前版本号指向不存在的版本」或「两处各自认为自己是当前」的状态。

**建议**：`world_bibles` 用 `(project_id, current_version)` 组合外键；`plan_versions` 加 `is_current` 部分唯一索引；所有读取当前版本的查询走同一视图。

**验证**：删除/回退版本时当前指针必须同步；插入两个 current 被唯一索引拒绝。

**状态**：未解决。

---

### P1-11：性能与成本指标仍无测量基线

**证据**

- PRD 10 章：导演选项 P95 ≤ 8s、试演 ≤ 4s、单 Beat ≤ 6s、状态落库 ≤ 500ms；13 章 M3 才验收。
- PRD 11 章：单万字成本 ≤ 套餐月费摊薄收入的 10%，但套餐价格未定。
- 当前无 benchmark、无并发模型、无供应商延迟数据。

**结论**：这些是**目标**，不是已验证能力。状态落库 500ms 在单项目咨询锁串行下需要实测；8s 选项生成取决于强档模型与三层上下文。

**建议**：M1 先建立状态提交的基准（单项目串行/多项目并发/Delta 条数 1/10/50）；M3 再测 LLM 延迟与成本。报告中区分「实测」「估算」「未验证」。

**验证**：`bench/` 脚本与结果文件；每次发布记录环境、模型、上下文大小。

**状态**：未验证（正常，但不应写成已达成）。

---

## 6. P2 问题

| ID | 问题 | 证据/建议 |
|---|---|---|
| P2-01 | `truth_fragments.required_foreshadow_ids` 是 JSON 数组，无引用完整性 | 改为关联表或在 reveal 时校验 |
| P2-02 | `chapter_chunks` 无 `(chapter_id, chunk_seq)` 唯一约束，无 `chapter_version_id`，HNSW 索引被注释 | 重渲染后可能召回过期片段；加唯一约束与版本关联 |
| P2-03 | `review_reports` 无 `(chapter_version_id, round)` 唯一约束 | 同一版本同一轮可重复报告 |
| P2-04 | `render_jobs` 无「每章/每 Beat 至多一个活跃任务」的部分唯一索引 | 并发入队可能重复渲染 |
| P2-05 | `state_deltas.superseded_by` 无 FK 指向 `rollback_records` | 审计链可断 |
| P2-06 | `rollback_records.invalidated_chapter_ids` 是 JSON 数组 | 无引用完整性；建议关联表 |
| P2-07 | `state_snapshots.checksum` 可空，校验算法未定义 | baseline/回滚依赖快照时应强制 |
| P2-08 | 缺少 `updated_at` 自动维护触发器 | 多表 `updated_at` 可能不更新 |
| P2-09 | `analytics_events` 无 append-only/去重约束 | 事件流可被误改；指标不可复现 |
| P2-10 | `delta_items.entity_key` 无唯一约束 | 同一 Delta 内新建实体键可重复 |
| P2-11 | `projects.title` 可空、`seed_idea` 无长度上限 | 产品/校验不一致 |
| P2-12 | `state_deltas` 无 `created_by`/actor 字段 | M1 `commit_delta(actor_user_id)` 参数未持久化，审计只能靠 session 推断 |
| P2-13 | `beat_render_specs` 无 `plan_version_id` | 与 P0-03 相关，Spec 无法指向规划版本 |
| P2-14 | JSONB 字段普遍缺 `jsonb_typeof` CHECK | `rules/power_system/tone/predicted_delta/spec/snapshot` 等可写入任意类型 |
| P2-15 | 快照异步「只登记意图」但没有 outbox/任务表 | 进程崩溃后意图丢失；快照缺失虽可重放，但无法追踪 |

---

## 7. M1 ↔ Schema 契约矩阵（实现前必须逐项冻结）

> 图例：✅ 一致；⚠️ 名称/语义不一致；❌ Schema 无对应列/枚举。

| 契约点 | M1 | Schema | 判定 |
|---|---|---|---|
| Delta 来源 | `system_option/custom_input/review_fix/rollback/system_loop_reset` | `system_option/user_custom/system_auto/system_loop_reset` | ❌ |
| Delta 状态版本列 | `state_version_after` | `state_version` | ❌ |
| Delta 内顺序 | 项目内递增 `seq` | 全局 `BIGSERIAL` | ⚠️ |
| DeltaItem 备注 | `note` | `reason` | ❌ |
| 章节目标达成 | `chapters.status=goal_reached` | 枚举无此值 | ❌ |
| 角色字段 | `current_goal/emotion/power_state` | 仅 `core_desire/plugin_data` 等 | ❌ |
| 关系字段 | `trust/stance/secrets` + `(from,to,fact_key)` | `relation_type/affinity/note`，无 `fact_key` | ❌ |
| 物品动作 | `acquired/consumed/lost/transferred` | 注释 `gain/lose/use/destroy/transfer` | ⚠️ |
| 伏笔动作 | `planted/advanced/revealed/abandoned` | 注释 `plant/reinforce/reveal/close` | ⚠️ |
| 真相碎片 | `revealed_level` | 无此列 | ❌ |
| 目标进度 | `goals.progress` 0–100 | `structural_completion` 0–1 | ❌ |
| 新建实体 | `entity_key` + Projector 建行 | 有 `entity_key`，但无 create field/handler 定义 | ⚠️ |
| 主呈现 | 本事务内「恰一个」 | 仅「至多一个」+ check | ⚠️ |
| 重放范围 | 仅运行时状态 | `StateView` 含 `goal_progress` | ❌ |
| 回滚筛选 | `seq > target` | `seq` 全局 / `state_version` 项目级 | ❌ |
| 回滚分支 | 新分支继续 seq，重放忽略 branch | 有 `branch_no`，无谱系表 | ⚠️ |
| 规划版本 | `plan_versions` 独立版本化 | 无 current 指针、无行级关联 | ⚠️ |
| 渲染血缘 | `beat_render_runs` 按 Beat current | 无 `chapter_version_id` | ⚠️ |

**这张表就是「契约冻结」的输入。** 在它全部变成 ✅ 或明确的 ⚠️（有书面决策）之前，不建议开始写 Projector/committer 的业务代码。

---

## 8. 架构与实施建议

### 8.1 保留的设计

以下机制方向正确，不应在实现时推翻：

- 状态优先、正文后渲染。
- 决策层 / Delta 层 / Spec 层三层契约。
- Delta 日志作为事实源、快照作为缓存。
- 确定性规则包 + 有限规则类型，而不是通用表达式 DSL。
- 单项目咨询锁 + 版本乐观锁 + 幂等键。
- 逐 Beat 渲染 + 任务持久化 + 单 current 版本。
- 规划工件独立版本化（`plan_versions`），不塞进 Delta 日志。

### 8.2 建议的模块边界（M1 只做前三层）

```text
API (FastAPI, thin)
  ↓
StateService (facade)
  ├─ committer     事务边界、锁、幂等、版本
  ├─ validator     结构/白名单/归属/ActionContract
  ├─ rules         8 个确定性判定器
  ├─ projector     状态表唯一写者 + CAS
  ├─ specs         BeatRenderSpec + 呈现分配
  ├─ replayer      纯函数重放 + 对账
  ├─ snapshots     baseline/检查点/checksum
  └─ rollback      预览/执行/分支
  ↓
SQLAlchemy models / PostgreSQL 16
```

**铁律**：状态表唯一写入口是 Projector；LLM 永远不直接写库；正文渲染不改变状态。

### 8.3 技术栈

沿用 PRD 定稿，不切换：

- Python 3.12 + FastAPI + Pydantic v2 + SQLAlchemy 2.0 async + Alembic
- PostgreSQL 16 + pgvector
- Celery + Redis（M3 渲染/校审；M1 不需要 worker）
- React + TypeScript（后续）

### 8.4 实施顺序（修订版）

| 阶段 | 内容 | 完成标准 |
|---|---|---|
| 0 | 契约冻结：字段字典、枚举、状态机、版本/分支语义 | 第 7 节矩阵全部有结论；P0-01/02/03 有书面方案 |
| 1 | 环境与迁移基线：PG16 + pgvector、Alembic、`schema.sql` 可执行、迁移文件 | 空库建库成功；41 表；迁移可重复执行 |
| 2 | 状态内核：committer/projector/rules/replayer/reconcile | T-BUILD、T-RULES、T-REPLAY（按新语义）通过 |
| 3 | 回滚与分支：branch 表、祖先校验、snapshot 降级 | T-ROLLBACK 通过；非祖先目标被拒绝 |
| 4 | Spec 与呈现：延迟分配、offstage、章级门禁 | 呈现不变量测试通过 |
| 5 | 渲染/校审（M3）：render_jobs、beat_render_runs、review | 断点续渲、幂等、版本血缘 |
| 6 | Director/LLM（M2）：Option/ActionContract/试演 | Fake Gateway 端到端 |

**注意**：PRD 的里程碑是 M1 第 3 周、M2 第 5 周、M3 第 8 周。以当前契约缺口和单人心力估算，这个排期偏乐观；建议先把 M1 的「契约冻结 + 状态内核」做扎实，再承诺 M3 日期。

---

## 9. 需要确认的业务决策

| ID | 决策 | 为什么不能由实现自行决定 | 建议 |
|---|---|---|---|
| D1 | 被回滚放弃的版本是否仍需可重放？ | 决定是否保留 superseded 历史、是否引入分支谱系 | 需要。至少能通过快照/分支历史查看，不能静默丢失 |
| D2 | 规划工件是否进入 `StateView`？ | 决定 baseline 内容与对账口径 | 运行时与规划分开；`goal_progress` 单列 |
| D3 | `goal_progress` 用 0–1 还是 0–100？ | 决定 Projector/前端/校审口径 | 沿用 Schema 的 0–1，M1 改 |
| D4 | 时间循环的章节编号与 Scene/Beat 作用域 | 决定是否给 chapters/scenes/beats 加 `loop_iteration` | 章节连续编号；Scene/Beat 加 loop 维度 |
| D5 | 主呈现的「最终」时点 | 决定 offstage/延迟呈现的校验位置 | 章渲染前，而非 Delta 提交时 |
| D6 | 硬规则是否允许自然语言直通？ | 决定规则包边界与圣经确认门槛 | 不允许；映射不了就降为软设定 |

---

## 10. 本轮实际修改、运行与测试状态

### 10.1 实际修改

| 文件 | 类型 | 说明 |
|---|---|---|
| `README.md` | 新增 | 项目入口：当前状态、文档地图、目标技术栈、环境要求、阻断项 |
| `docs/review/PRD_SCHEMA_REVIEW.md` | 新增 | 本复审报告 |
| `docs/architecture/SYSTEM_ARCHITECTURE.md` | 新增 | 目标架构、模块职责、数据流、事务与边界（草案） |
| `docs/architecture/DECISIONS.md` | 新增 | ADR 与待决事项 D1–D6 |
| `docs/architecture/IMPLEMENTATION_PLAN.md` | 新增 | 分阶段计划、验收门槛、测试矩阵、当前状态 |

**未修改**：

- `docs/PRD-AI商业网文共创平台.pdf`
- `docs/schema.sql`
- `docs/M1-StateService接口与模块设计.pdf`

没有创建应用代码、迁移、测试或环境配置。

### 10.2 可运行情况

**当前没有可运行项目。** 环境探针结果：

| 项 | 目标 | 本机 |
|---|---|---|
| Python | 3.12 | 3.13.7（3.12 未安装） |
| PostgreSQL | 16 | 14.23 运行中 |
| pgvector | 必需 | 未发现 |
| Redis | Celery 依赖 | 未安装 |
| Docker | 可选 | CLI 存在，daemon 未运行 |
| 后端依赖 | FastAPI/Pydantic/SQLAlchemy/Alembic/Celery | 未安装 |
| Node | React/TS | v22.22.0 可用 |

### 10.3 测试报告

**未运行任何数据库或应用测试。** 原因：

1. 仓库没有迁移、代码或测试。
2. 本机没有 PostgreSQL 16 + pgvector。
3. 本轮为文档复审，未获要求执行环境安装或迁移。

因此：

- 不能说「Schema 已在真库验证」——只能说「文档声称已验证，但仓库内没有可复核的证据」。
- 不能说「M1 测试通过」。
- 不能说「实现完成」。

---

## 11. 下一阶段建议

### 立即（不依赖业务决策）

1. 建立 `docs/contracts/delta_field_dictionary.yaml`，把第 7 节矩阵变成机器可读契约。
2. 修正 M1 与 Schema 的硬冲突：`delta_source`、`state_version`、`reason`、`goal` 进度、章节状态、`seq` 语义。
3. 补交 `migrations/001_to_v1.2.1.sql` 与 DDL 执行报告，或删除「已真库验证」表述。
4. 搭建 PG16 + pgvector 的可重复开发环境（Docker Compose 或本机安装），先让 `schema.sql` 在目标版本真实执行。

### 需要决策后

5. 分支/回滚历史模型（D1）。
6. StateView 与规划版本边界（D2/D3）。
7. 呈现不变量的最终时点（D5）。
8. 时间循环作用域（D4）。

### 不建议现在做的

- 不要在契约矩阵未冻结前生成大量 Pydantic/SQLAlchemy 模型；否则会把字段漂移固化。
- 不要先接真实 LLM；先用 Fake Gateway 打通状态闭环。
- 不要把 `docs/schema.sql` 直接改写成「最终版」；应通过迁移表达变更，保留原始设计可追溯性。

---

## 12. 附：本轮证据索引

| 主题 | 位置 |
|---|---|
| `delta_source` 枚举 | `docs/schema.sql:45` |
| `chapter_status` 枚举 | `docs/schema.sql:34` |
| `state_deltas.seq` / `state_version` | `docs/schema.sql:475`、`:487` |
| `chapters` 状态与版本列 | `docs/schema.sql:378-396` |
| `delta_items` 白名单注释 / `reason` | `docs/schema.sql:499-518` |
| `beat_delta_items` 主呈现约束 | `docs/schema.sql:565-578` |
| `beat_render_specs` 版本/current | `docs/schema.sql:544-563` |
| `beat_render_runs` | `docs/schema.sql:709-728` |
| `chapter_versions.state_version` | `docs/schema.sql:636` |
| `review_reports` / `review_issues` | `docs/schema.sql:649-680` |
| `plan_versions` | `docs/schema.sql:264-277` |
| `usage_records` 与 append-only 触发器 | `docs/schema.sql:120-131`、`:821-829` |
| `validate_delta_item_project` | `docs/schema.sql:854-883` |
| `world_bibles.rules` | `docs/schema.sql:146` |
| M1 DeltaDraft / source | M1 §3.1 |
| M1 提交事务 13 步 | M1 §5 |
| M1 Projector 映射 | M1 §6 |
| M1 重放/对账 | M1 §8 |
| M1 回滚 | M1 §9 |
| M1 测试计划 | M1 §12 |
| PRD 任意版本重放 | PRD FR-ST-01、5.6 |
| PRD 呈现规则 | PRD 7.6 |
| PRD 硬规则包 | PRD 7.7 |
| PRD Narrator 契约 | PRD FR-REN-01、A.8；冲突处 7.5 |
| PRD 里程碑 | PRD 13 |
