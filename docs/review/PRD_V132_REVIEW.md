# PRD v1.3.2 对照评审（2026-10-27）

> 评审对象：`docs/PRD-AI商业网文共创平台.pdf`（v1.3.2，27 页）、`docs/schema.sql`（v1.3.2 全量定义，41 表）、
> `docs/002_to_v1.3.sql`；对照 `backend/`、`frontend/` 现状与运行库实测。
> 方法：先从变更记录提取 v1.3.1 / v1.3.2 的新增与修改条款 → 逐条对照代码与 DDL → 用真库 introspect 验证 →
> 对可疑实现做复现。本轮**只评审，不改代码**。
> 基线：`pytest` **75 passed**、Alembic head `0007`、前端 `npm run build` 通过。

---

## 1. 一句话结论

v1.3.1 / v1.3.2 一共只加了 4 个 FR 和 2 处口径澄清，但**其中 3 个（作者意图控制面、章篇幅档位、偏航软提示）
在代码里没有任何落点**；已经写好的正文直改（FR-REN-05）把「必须拒绝」实现成了「提示后照常保存」，
而且事实对账因为**类型读错**实际上是空转——这是本轮最严重的问题。

更麻烦的是 `docs/schema.sql` v1.3.2 声称是「唯一事实源」，却和运行库**双向漂移**：它没有我们已经实现的
1 张表和 20 张表上的扩展列，我们也没有它的 3 个新列。照这份 DDL 重建库，应用会直接起不来。

---

## 2. 本次版本到底改了什么

| 条款 | 类型 | 要求摘要 | DDL 影响 |
|---|---|---|---|
| **FR-REN-05** | 新增（v1.3.2 A） | 未定稿正文可直接改字；保存**落新版本**（来源标 `manual_edit`）；保存时跑第二层事实对账，**删改事实的编辑被拒**并逐条定位；已定稿不适用 | `chapter_versions` 需能记来源（文档 DDL **没有**该列） |
| **FR-ONB-08** | 新增（v1.3.2 B） | 章节级 `length_preset`（compact/standard/rich），取值落平台区间（番茄 2000/2250/2500，起点 2000/2500/3000）；Planner 按档位反推 Beat 数与每拍字数，**不许写死拍数**；章长硬校验仍以 Profile 区间为准；可改档（仅未定稿）；衔接拍子仅限无新事实 | `chapters.length_preset` |
| **FR-DIR-14** | 新增（v1.3.2 C） | 每轮 Delta 提交后比对本章规划，明显偏离时给**可忽略**的第二层软提示（注明偏离点+规划原文），不拦截；忽略留痕 `analytics_events` | 无（`analytics_events` 可承载） |
| **15.8 钩子检查** | 修改（v1.3.2 C） | 校审第二层**固定包含一条**「规划钩子兑现」检查 | 无 |
| **15.1 原则 3** | 澄清（v1.3.2 A） | 「改字不改剧情 / 改剧情不改字」以**是否改变事实**为界，两条边界不互相松动 | 无 |
| **FR-DIR-13** | 新增（v1.3.1） | 作者意图 `author_intent` + 当前焦点 `current_focus`；注入 Planner/Director 上下文；导演台常驻显示；保存即生效不走升版 | `projects.author_intent`、`projects.current_focus` |

> 说明：v1.3.1 的「6.0 编排模式决议」「第 13 章探索项」「明确不采纳项」是决策记录，不产生代码要求。

---

## 3. 逐条核对

图例：✅ 已实现 ｜ 🟡 部分 ｜ ❌ 缺失

| # | 条款 | 要求 | 现状 | 证据 | 判定 |
|---|---|---|---|---|---|
| 1 | FR-REN-05 | 未定稿可直改、落新版本、不触发 Delta | 有 `POST /polish`，写 `chapter_versions` 新版本并切 `is_current`，不碰 `state_deltas` | `services/render.py:1326`、`api/routes_render.py:149`、`Manuscript.tsx:326` | ✅ |
| 2 | FR-REN-05 | 定稿后入口关闭 | 后端 409，前端按钮 `!immutable` 隐藏 | `render.py:1340-1352`、`Manuscript.tsx:326` | ✅ |
| 3 | FR-REN-05 | **删改事实的编辑被拒** | 只回 `facts_check.passed=false` 并**照常保存**，HTTP 200 | `render.py:1387-1391`、`Manuscript.tsx:345-353`（文案「已保存为新版本」） | ❌ |
| 4 | FR-REN-05 | 事实对账真的在跑 | `facts_to_present` 实际是**对象数组**，代码只收 `isinstance(f, str)` → `all_facts` 恒为空 → `passed` 恒为 true | `render.py:1376-1380` vs 真库 `beat_render_specs.spec` | ❌ **空转** |
| 5 | FR-REN-05 | 被拒时逐条定位到 Beat | `missing_facts` 是扁平字符串数组，无 `beat_id`/spec 关联 | `render.py:1381-1385` | ❌ |
| 6 | FR-REN-05 | 来源标 `manual_edit` | 只写 `render_params.reason`（调用方传中文「创作者直接修改」）；`chapter_versions` 无 `source` 列 | `render.py:1424-1428`、`docs/schema.sql` 的 `chapter_versions` | 🟡 |
| 7 | FR-ONB-08 | `chapters.length_preset` 三档 | 列不存在（文档有、库没有、代码零引用） | 真库 introspect；`docs/schema.sql:392` | ❌ |
| 8 | FR-ONB-08 | Planner 按档位反推 Beat 数 | fake 规划器把 2–3 拍**写死在 prompt 模板里**；`word_target_level` 读的是**不存在的列**，永远回落 standard，且档位名是 `extended` 而非 `rich` | `services/onboarding.py:527-529`、`render.py:279` | ❌ |
| 9 | FR-ONB-08 | 章长硬校验以 Profile 区间为准 | 唯一相关检查在 `fake_llm` 里硬编码 `1800–4000` 且 `hard: False`；真实模型路径 `hard_checks` 由模型返回、prompt 根本没要求 | `fake_llm.py:248-252`、`render.py:573-586` | ❌ |
| 10 | FR-ONB-08 | 可改档（仅未定稿） | 无章节更新端点，无 UI | `api/routes_render.py` 无 PATCH | ❌ |
| 11 | FR-ONB-08 | 衔接拍子仅限无新事实 + 提交管线校验 | 有 `POST /beats/transition`，Spec 直接写死 `facts_to_present: []`；但「提交管线校验」不存在，且 rollback 重建 Spec 时会覆盖手写 Spec | `render.py:1452-1540`、`state/presentation.py:197-240` | 🟡 |
| 12 | FR-DIR-14 | 每轮提交后偏航软提示 | 无任何实现（无比较、无字段、无 UI、无事件） | 全仓 `drift/偏航` 零命中 | ❌ |
| 13 | FR-DIR-14 | 忽略留痕 `analytics_events` | 无 `drift_hint_shown` / `drift_hint_ignored` 事件 | `services/analytics.py` 调用点仅 6 种 | ❌ |
| 14 | 15.8 | 第二层固定「规划钩子兑现」检查 | 只在 prompt 里提了一句「评估 hook 时请核查」，产物只有 `dimensions.hook` 分数；无独立检查项 | `render.py:530-545`、`render.py:636-675` | ❌ |
| 15 | 15.8 | 钩子检查能拿到「本章规划指定的钩子」 | `chapter.get("hook_text")` —— `chapters` 表**没有这一列**（文档和库都没有），永远回落成通用文案 | `render.py:523`、真库 `chapters` 列清单 | ❌ |
| 16 | FR-DIR-13 | `author_intent` / `current_focus` 两列 | 不存在 | 真库 introspect；`docs/schema.sql:117-118` | ❌ |
| 17 | FR-DIR-13 | 注入 Planner / Director 上下文 | Director prompt 只有章节目标/在场角色/剧情线；Planner 无 project_id 入参 | `director.py:479-500`、`onboarding.py:486` | ❌ |
| 18 | FR-DIR-13 | 圣经页两个可编辑文本区 + 导演台常驻显示 | 无 UI | `StatePanel.tsx`、`DirectorDesk.tsx` | ❌ |
| 19 | 15.1 原则 3 | 直改与微调以「是否改变事实」为界 | 文案已在（`Manuscript.tsx:360`），但边界靠第 3 条那个空转的对账兜底 | 同 #3/#4 | 🟡 |

**统计**：✅ 2 项、🟡 3 项、❌ 14 项。其中 #3/#4/#9 属于「看起来实现了、其实没生效」的伪实现，危害高于纯缺失。

---

## 4. P0（必须修，且是「文档与实现互相矛盾」级别）

### 4.1 `docs/schema.sql` 与运行库双向漂移

`schema.sql` 头部写着「本文件为全量定义（41 表），是唯一事实源」。实测（真库 `information_schema` 对比）：

**文档有、库没有（3 列，全是 v1.3.x 新增）**

| 表 | 列 | 后果 |
|---|---|---|
| `projects` | `author_intent` | FR-DIR-13 无法落库 |
| `projects` | `current_focus` | 同上 |
| `chapters` | `length_preset` | FR-ONB-08 无法落库 |

**库有、文档没有（1 表 + 20 张表上的扩展列）**

- 表：`narrative_branches`（分支模型，`docs/contracts/versioning.md` 明确写了，PRD 的 DDL 里却没有）
- 列（节选，全量见附录 A）：`projects.archived_at`、`projects.current_plan_version_id`、
  `chapters.plan_version_id`、`chapters.goal_reached_at`、`goals.plan_version_id`、`goals.progress`、
  `scenes/beats.plan_version_id`、`chapter_versions.plan_version_id`、`state_deltas.payload_hash`、
  `state_deltas.actor_user_id`、`state_snapshots.checksum`、`delta_items.presentation_requirement/presentation_state`、
  `characters.current_goal/emotion/power_state`、`character_relationships.trust/stance/secrets`、
  `usage_records.render_job_id/attempt/idempotency_key` 等

**枚举回退**：`docs/schema.sql:36` 的 `chapter_status` 只有 8 个值，**丢掉了** `goal_reached` 和
`ready_to_render`（真库 10 个值，`docs/contracts/enums.md` 也写的是 10 个）。

结论：这份 DDL 是「v1.2.1 基线 + v1.3/v1.3.1/v1.3.2 补丁」重新拼的，把我们前几轮为满足 PRD 行为
（幂等 409、快照校验、计划版本、分支 fork、目标达成）而加的扩展**全部抹掉了**。谁按它建库，
`chapter_versions(plan_version_id)` 之类第一条 INSERT 就会报错。

**建议**：把扩展列回写进 `schema.sql`（它们不是可选项，是已实现行为的依赖），并在文件头标注
「本文件含实现扩展，扩展项见附录 A」；`goal_reached` / `ready_to_render` 补回枚举。

### 4.2 FR-REN-05 的「拒绝」被实现成「提示」，而且对账是空转

两处叠加：

1. **类型读错 → 对账永远通过**。`render.py:1376` 遍历 `spec["facts_to_present"]` 时只接受字符串，
   而 Spec 里存的是对象（`{entity_type, field, from_value, to_value, presentation}`，真库可验）。
   于是 `all_facts` 恒为空、`passed` 恒为 `true`。现有用例 `test_polish_and_transition_beat.py:40`
   断言的是 `total_facts >= 0`——**恒真断言**，所以一直绿灯。
2. **即使查出来也不拒绝**。`facts_check.passed=false` 只回给前端显示一条黄色提示，版本照样落库
   （`render.py:1414`）。PRD 写的是「被拒并定位提示」，属于**硬拒绝**，不是警告。

**建议**：按 Beat 分段做对账（`chapter_versions.beat_map` 有 beat 与文本偏移），逐条返回
`{beat_id, beat_seq, fact: {...}, reason: "missing"|"contradicted"}`，命中即 `422 HARD_VALIDATION_FAILED`
并携带该列表；`render_params.source = "manual_edit"`；把 `test_polish_and_transition_beat.py` 的
恒真断言改成「删掉一条事实 → 422 + 定位到具体 Beat」。

### 4.3 章长硬校验根本不存在

FR-REV-01 把「章长」列进第一层硬校验，FR-ONB-08 又强调「档位不绕过硬校验，始终以 Profile 区间为准」。
现状：

- fake 路径：`chapter_length` 硬编码 `1800–4000` 且 `hard: False`（`fake_llm.py:248-252`），
  因为 `hard_passed` 只统计 `hard: True` 的字典项，这条**永远不影响结果**；
- 真实路径：`hard_checks` 完全由模型 JSON 决定，而 prompt 没要求输出 `hard_checks` → 通常是 `{}` →
  `hard_passed = bool(content)`，等于只检查「正文非空」。

后果：第一层对章长**完全不设防**——853 字的章节也能通过 `hard_passed`（`chapter_length` 是 `hard:false`
的软项），能否定稿只剩「总分 ≥70」这一道。等 FR-ONB-08 落地，档位就是空话：没有硬校验，
档位只是提示词里的一句话。

**建议**：在 `review_chapter` 用 `platform_profiles.chapter_word_min/max` 计算
`hard_checks["chapter_length"] = {words, min, max, preset, target, in_range, hard: True}`，
让 `hard_passed` 真实生效；同时给 `finalize_chapter` 加一道兜底（硬检查未过不许定稿）。

> ⚠️ 连锁影响：改完后，现有 fake 数据（3–4 拍 × 约 250 字 ≈ 550–1100 字）**全部定不了稿**。
> 必须同批把 fake 规划器改成按档位出拍数、fake 渲染器补足到每拍目标字数，否则等于把校验写成永远失败。
> 这条是本轮工作量最大、也最容易被漏掉的一环。

### 4.4 `length_preset` 没有落点，还留了一段死代码

`render.py:279` 读 `chapter.get("word_target_level")`——这一列在**任何地方都不存在**
（文档、迁移、真库全无），所以永远回落 `standard`；档位字典用的键是 `compact/standard/extended`，
与 PRD 的 `compact/standard/rich` 不一致；字数区间 `200-350/350-500/500-750` 也和 PRD 的
「每 Beat 200–400 字」冲突。这段代码给了「已经支持档位」的错觉，实际是死分支。

---

## 5. P1（功能缺失，按 PRD 明确要求）

### 5.1 FR-DIR-13 作者意图控制面（v1.3.1，整条缺失）

缺四件：两列 DDL、读写接口、圣经页两个文本框、Director/Planner 上下文注入，外加导演台常驻显示。
注意一个实现约束：`generate_story_plan()` 现在**不接收 `project_id`**（向导在建项目之前调用），
所以「注入 Planner」只在**重规划**路径成立；向导阶段应允许在第 1 步顺手填 `author_intent`（写进草稿
`setup_state`，`complete` 时落到 `projects`），否则新书第一版规划永远拿不到意图。

### 5.2 FR-DIR-14 偏航软提示（v1.3.2 C，整条缺失）

需要三块：

1. **比较器**：每轮 `commit_delta` 后，取本章 `goals.must_happen` 的未覆盖项 + 本轮 `delta_items`，
   复用 `state/service.py:188 _match_must_happen()` 判断「本轮是否推进了任何未覆盖项」；
   一条都没命中且本轮条目数 > 0 → 判为偏离候选。
2. **返回通道**：`CommitResult`（`schemas/contracts.py:68`）加 `drift_hint: {points, planned_text, hint_id} | None`，
   `select_option` / `custom_input` 填充；`director_turns` 不用改表（提示是派生结果）。
3. **留痕与忽略**：`analytics_events` 记 `drift_hint_shown` / `drift_hint_ignored`（带 `turn_no`、
   `chapter_id`、`uncovered_items`），忽略走一个 `POST /sessions/{sid}/drift/{hint_id}/ignore`。
   「连续偏航只累计不升级」= 只计数、不产生任何拦截分支。

⚠️ 现有 `_match_must_happen` 是「任一 token 命中即算覆盖」，做偏航判定会**偏保守**（少报），
可以接受；但别顺手拿它去做 4.2 的事实对账——那需要按 Beat 的严格匹配。

### 5.3 校审第二层「规划钩子兑现」检查

除了没做，还卡在数据上：`render.py:523` 读 `chapters.hook_text`，而这张表**没有该列**，
所以模型拿到的永远是兜底文案「章末必须留有强悬念」。真正的规划钩子在 `goals.promised_payoff`
（onboarding 用章纲 `hook_text` 写入，`onboarding.py:999`）与 `goals.hook_type`。

建议：从 `goals` 取 `promised_payoff`/`hook_type`，产出一条**固定**的第二层检查项
（`dimension=hook`，`check_key=planned_hook_payoff`，带 `confidence` 与证据句），与其它 issue 一样
可「接受/忽略」；不要只留在 prompt 里让模型自由发挥。

### 5.4 Beat 数写死，与档位要求正面冲突

`onboarding.py:527-529 / 613-615 / 654-656` 在 prompt 模板里把 3 拍、2 拍写死，模型照抄；
真库实测多为 3–4 拍（个别长章 12 拍），成稿 550–2164 字。FR-ONB-08 明确「不许写死拍数」。

建议新增 `services/length.py`：

```python
PRESET_FACTOR = {"compact": 0.0, "standard": 0.5, "rich": 1.0}

def chapter_target(profile_min, profile_max, preset) -> dict:
    target = round(profile_min + (profile_max - profile_min) * PRESET_FACTOR[preset])
    beats = max(4, min(12, round(target / 350)))      # 每拍 200–400，取中值 350
    return {"target_words": target, "beat_count": beats,
            "beat_words": round(target / beats)}
```

Planner 用它生成 `beat_count` 个 Beat；Narrator 用 `beat_words` 做 word_guide；`review` 用它算
`in_range`（区间仍取 Profile 的 min/max，档位只决定目标值，不改变区间）。番茄 `2000/2250/2500`、
起点 `2000/2500/3000` 正好是 min / 中值 / max，**不需要给 `platform_profiles` 加列**。

---

## 6. P2（一致性、可维护性）

| # | 问题 | 位置 | 建议 |
|---|---|---|---|
| 1 | `chapter_versions` 无「来源」列，FR-REN-05 要求标 `manual_edit` | `docs/schema.sql` | 加 `source VARCHAR(20) DEFAULT 'render'`，与 `render`/`polish`/`rerender`/`rollback` 对齐；同时回写文档 |
| 2 | 字数口径不一致：polish 用 `len(content)`，重渲染用「去掉空白后的长度」 | `render.py:1438` vs `render.py:883` | 统一成一个 `count_words()`，否则档位硬校验会被空白/标点影响 |
| 3 | 回滚重建 Spec 会覆盖衔接拍子的手写 Spec（`focus`/`delta_summary` 丢失） | `state/presentation.py:197-240` | `rebuild_beat_specs` 对 `beat_type='transition'` 特判，保留 `facts_to_present: []` 与 `focus` |
| 4 | 「提交管线校验衔接拍子无事实」不存在 | `state/service.py` | `commit_delta` 落 Spec 后断言：`beat_type='transition'` ⇒ `facts_to_present == []`，否则 422 |
| 5 | 7.5 上下文清单未同步 FR-DIR-13（PRD 自身矛盾：正文说「列入 7.5 两节点清单」，表格里没有） | PRD 7.5 | 文档侧补两行；代码侧按 5.1 注入 |
| 6 | `IMPLEMENTATION_PLAN.md:79` 仍写 `head=0006` | 文档 | 改成 `0007`（下一轮 0008） |
| 7 | 校审面板只渲染 `dimensions` + `issues`，`hard_checks` / `text_checks` 没上屏 | `Manuscript.tsx:493-515` | 15.8 要求「三层分栏」；新加的章长硬检查与钩子检查都需要呈现位 |

---

## 7. 修改方案（按批次，建议顺序执行）

### 批次 1：DDL 对齐（半天）

- 新增 `migrations/versions/0008_prd_v132_columns.py` + `app/db/contract_fixes_0008.sql`：
  ```sql
  ALTER TABLE projects ADD COLUMN IF NOT EXISTS author_intent TEXT;
  ALTER TABLE projects ADD COLUMN IF NOT EXISTS current_focus TEXT;
  ALTER TABLE chapters ADD COLUMN IF NOT EXISTS length_preset VARCHAR(10)
      NOT NULL DEFAULT 'standard' CHECK (length_preset IN ('compact','standard','rich'));
  ALTER TABLE chapter_versions ADD COLUMN IF NOT EXISTS source VARCHAR(20) NOT NULL DEFAULT 'render';
  ```
- 回写 `docs/schema.sql`：补上述 4 列 + `narrative_branches` + 附录 B 的扩展列 + 枚举两值；
  文件头改成「含实现扩展」。
- 验收：`alembic upgrade head` 到 `0008`；`test_contracts` 断言 head=`0008`、表数 43；
  用 `docs/schema.sql` 在空库建一遍，能跑通 `alembic stamp head` 之外的最小冒烟（建项目→提交 Delta）。

### 批次 2：FR-REN-05 改成真拒绝（1 天）

- `render.py::polish_chapter_content`：
  - 用 `spec` + `beat_map` 把正文按 Beat 切段，逐 Beat 校验 `facts_to_present`（对象数组），
    匹配规则改为「实体名 + 字段值关键 token 全覆盖」而非「任一命中」；
  - 任一事实缺失/被改写 → `raise HardValidationFailed("polish would drop planned facts", details={violations})`，
    `violations[i] = {beat_id, beat_seq, entity_type, field, to_value, reason}`；
  - 通过时写 `render_params.source="manual_edit"` + `chapter_versions.source='polish'`；
  - 字数统一走 `count_words()`。
- 前端 `Manuscript.tsx`：错误分支渲染 violations（按 Beat 分组），删掉「已保存为新版本」的提示文案。
- 测试：删事实 → 422 且 `details.violations[0].beat_id` 正确；只改错别字 → 200 + `source='polish'`；
  定稿后 → 409。

### 批次 3：FR-ONB-08 档位（1.5 天，含 fake 数据调整）

- `services/length.py`（新）：`chapter_target()`；Planner prompt 用 `beat_count` 生成 Beat；
  `complete_onboarding` 写 `chapters.length_preset`（向导第 5 步可选，默认 standard）。
- `render.py`：删掉 `word_target_level` 死分支，改用 `length_preset` + `chapter_target()` 生成 word_guide。
- `review.py/render.py`：`chapter_length` 硬检查（`hard: True`，区间取 Profile）。
- `PATCH /api/projects/{pid}/chapters/{cid}`：只允许 `length_preset`，仅 `outlined/directing/goal_reached`
  可改，改后返回新的 `beat_count` 建议；前端在导演台章头 + 规划子视图各放一个三档选择器。
- `fake_llm.render_beat` 接受 `target_words` 并补足；`fake_llm` 规划模板按 `beat_count` 出拍。
- 验收：`word_count` 落在 Profile 区间；换档后 Beat 数变化；3 拍定不了稿、7 拍能定稿。

### 批次 4：FR-DIR-13 + FR-DIR-14（1.5 天）

- `GET/PATCH /api/projects/{pid}/intent`（或并入 `PATCH /projects/{pid}`）：读写 `author_intent`/`current_focus`，
  写 `analytics_events('author_intent_updated')`。
- Director prompt 注入两段（为空则不注入，行为不变）；Planner 重规划路径注入。
- `StatePanel`（圣经页顶部）两个 textarea + 保存；`DirectorDesk` 目标树上方常驻「当前焦点」一行，可就地编辑。
- `CommitResult.drift_hint` + `select_option`/`custom_input` 计算 + `POST .../drift/{hint_id}/ignore`；
  前端主区顶部可忽略提示条（视觉等级低于一切拦截，文案不出现「违规/拦截」）。
- 测试：`must_happen` 未覆盖时提交无关 Delta → 有 hint 且 200；忽略后 `analytics_events` 有
  `drift_hint_ignored`；`author_intent` 为空时 prompt 与改动前一致。

### 批次 5：校审钩子检查 + 三层分栏（1 天）

- 从 `goals.promised_payoff`/`hook_type` 取规划钩子，生成固定 issue（`check_key='planned_hook_payoff'`），
  带 `confidence` + 证据句；无规划钩子时给「未规划钩子」的显式条目而不是静默跳过。
- `Manuscript` 校审面板改成三层：第一层 `hard_checks` 逐项 pass/fail、第二层 `text_checks` + issues
  （可接受/忽略）、第三层量表分（标满分值与来源）。
- 测试：有 `promised_payoff` 时必然出现该条检查；三层数据都上屏。

### 批次 6：文档同步

`SYSTEM_ARCHITECTURE.md`（长度档位、意图控制面、偏航提示、钩子检查）、`DECISIONS.md`（ADR-016
「事实对账按 Beat 严格匹配」、ADR-017「档位只改目标不改区间」）、`IMPLEMENTATION_PLAN.md`（批次 F +
测试数 + head 0008）、`contracts/enums.md`、`contracts/project_lifecycle.md`（意图字段）、
本文件的「修复状态」小节。

---

## 8. 回归测试清单

| 用例 | 断言 |
|---|---|
| `test_polish_rejects_fact_removal` | 删一条事实 → 422；`details.violations` 定位到 `beat_id` |
| `test_polish_allows_wording_only` | 只改措辞 → 200；新版本 `source='polish'`；旧版本仍 `is_current=false` |
| `test_polish_after_finalize` | 409（已有，保留） |
| `test_polish_counts_dict_facts` | 直接断言 `total_facts == 该章 Spec 事实条数`（防再次空转） |
| `test_length_preset_derives_beat_count` | compact/standard/rich 三档 → Beat 数单调递增；每拍字数 ∈ [200,400] |
| `test_chapter_length_hard_check_blocks_finalize` | 字数低于 Profile 下限 → `hard_passed=false` 且 finalize 409 |
| `test_length_preset_patch_only_unfinalized` | 定稿章 PATCH → 409 |
| `test_transition_beat_has_no_facts_in_commit` | 构造带事实的 transition → 422 |
| `test_drift_hint_returned_and_ignorable` | 无关 Delta → `drift_hint` 非空；ignore 后事件落库 |
| `test_author_intent_injected_into_prompts` | fake 记录 messages → 含 `author_intent`/`current_focus` 文本；为空时不含 |
| `test_review_has_planned_hook_check` | 有 `promised_payoff` → issues 必含 `planned_hook_payoff` |
| `test_schema_doc_matches_live` | 解析 `docs/schema.sql` 与 `information_schema` 比对列集合（防再次漂移） |

---

## 9. 验收命令

```bash
cd backend && .venv/bin/alembic upgrade head          # 期望 0008
.venv/bin/python -m pytest -q                          # 期望 75 + 新增
cd ../frontend && npm run build                        # tsc + vite
# 文档一致性（建议做成测试，见上表最后一条）
.venv/bin/python -m pytest tests/test_contracts.py -q
```

---

## 10. 与上一轮的关系

- 上一轮（`PRD_V13_UI_REVIEW.md`）把第 15 章 31 项定为 ✅10 / 🟡8 / ❌13，并明确「不做」任务中心、
  版本对比、分支对比、圣经升版影响报告、模型档位、导出范围。**这些仍然没做，本轮不重复计入**。
- 本轮新增的 4 个 FR 里，FR-REN-05 与「衔接拍子」在 v1.3.2 定稿前就已被部分实现（有 API、有 UI、
  有 5 个用例），但实现与最终条款有 3 处冲突（#3/#4/#6），属于**需要返工**而不是新增。
- 本轮最重要的不是「又缺 4 个功能」，而是**文档自称唯一事实源却和库对不上**（4.1）与
  **对账空转**（4.2）。这两条不修，后面每加一个功能都会继续积累「文档说的和跑的不是一回事」。

---

## 附录 A：库有、文档没有的扩展列（全量）

```
beat_delta_items          chapter_id, project_id
beat_render_runs          chapter_version_id
beats                     plan_version_id
chapter_versions          plan_version_id
chapters                  goal_reached_at, plan_version_id
character_relationships   secrets, stance, trust
characters                current_goal, emotion, power_state
delta_items               presentation_requirement, presentation_state
director_turns            project_id
goals                     plan_version_id, progress
plan_versions             is_current
projects                  archived_at, current_plan_version_id
review_issues             chapter_id, project_id
review_reports            project_id, state_version
rollback_records          rollback_delta_id, source_branch_no, target_branch_no
scenes                    plan_version_id
state_deltas              actor_user_id, payload_hash
state_snapshots           checksum, plan_version_id
truth_fragments           revealed_level
usage_records             attempt, idempotency_key, render_job_id
表                        narrative_branches
枚举                      chapter_status.goal_reached / ready_to_render
```

> **已全部修复（批次 M）**：以上列/表/枚举已逐条补进 `docs/schema.sql`，并新增
> `backend/tests/test_schema_doc_contract.py` 与真库 `information_schema` 逐表、
> 逐列、逐类型、逐枚举比对，任何一侧再漂移都会直接失败。
> 复核时发现本清单有一处多报：`state_snapshots.checksum` 文档本来就有，实际缺的
> 只有 `plan_version_id`；同时补上本清单漏记的 `presentation_requirement` /
> `presentation_state` 两个枚举类型整体缺失（文档只写了列，没定义类型）。

## 附录 B：本轮复现记录

| 复现 | 命令/位置 | 结果 |
|---|---|---|
| 对账空转 | `beat_render_specs.spec->'facts_to_present'` 实查 | 对象数组，`isinstance(f, str)` 全部跳过 |
| 章长未拦截 | `render.py:573-586` + `fake_llm.py:248-252` | `chapter_length` 是 `hard:false`，`hard_passed` 只看「正文非空」 |
| 拍数写死 | `onboarding.py:527-529` | prompt 模板固定 3 拍；真库每章 3–4 拍 |
| 死代码 | `render.py:279` | `word_target_level` 全仓仅此一处，列不存在 |
| 钩子兜底 | `render.py:523` | `chapters` 无 `hook_text` 列，永远用默认文案 |
| 文档漂移 | `docs/schema.sql` vs `information_schema` | 文档缺 3 列、库缺 1 表 + 20 表扩展列、枚举少 2 值 |
| 基线 | `pytest -q` | 75 passed |

---

## 11. 修复状态（2026-10-27 实施完毕）

本节记录 §3 逐条核对的落地结果。**结论：19 项全部处理 —— 17 项从 ❌/🟡 转为 ✅，
另 2 项（#11 衔接拍子的提交管线断言、#17 Planner 侧意图注入）转为「✅ 但带遗留项」，
判定依据与未做部分见 11.1 备注与 11.3。**
后端 `pytest -q` 从 75 passed 升到 **85 passed**（批次 M 后为 **93 passed**），
前端 `npm run build` 通过。

### 11.1 逐条结果

| # | 条款 | 原判定 | 现判定 | 落点 |
|---|---|---|---|---|
| 1 | 未定稿可直改、落新版本 | ✅ | ✅ | `render.polish_chapter_content` |
| 2 | 定稿后入口关闭 | ✅ | ✅ | 后端 409 + 前端 `immutable` |
| 3 | 删改事实的编辑被拒 | ❌ | ✅ | 422 `HardValidationFailed`，`details.violations[]` 逐条带 `beat_id/beat_seq/field`，不落新版本 |
| 4 | 事实对账真的在跑 | ❌ 空转 | ✅ | 新增 `services/facts.py`；`facts_to_present` 按对象数组解析；抽不出文本的事实进 `unverifiable` 并回报 |
| 5 | 被拒时逐条定位到 Beat | ❌ | ✅ | 违规归属到拥有该事实的 Beat（整篇比对，避免段落切片误杀） |
| 6 | 来源标 `manual_edit` | 🟡 | ✅ | `chapter_versions.source='polish'` + `render_params.source='manual_edit'`；重渲染写 `'rerender'` |
| 7 | `chapters.length_preset` 三档 | ❌ | ✅ | 迁移 0008 + `CHECK IN ('compact','standard','rich')` |
| 8 | Planner 按档位反推 Beat 数 | ❌ | ✅ | `services/length.py::beat_plan()` 单一事实源；Planner 样例与兜底大纲都由它生成 |
| 9 | 章长硬校验以 Profile 区间为准 | ❌ | ✅ | `review_chapter` 服务端计算并覆盖模型自报值，`hard:true`；`fake_llm` 的假区间删除 |
| 10 | 可改档（仅未定稿） | ❌ | ✅ | `PATCH /api/projects/{pid}/chapters/{cid}` + 导演台章头切换 |
| 11 | 衔接拍子仅限无新事实 | 🟡 | ✅ | `_presentation_beat` 排除 `beat_type='transition'`；`rebuild_beat_specs` 对带事实的衔接拍子抛 422；Spec 由 `_write_transition_spec` 保留不被重建 |
| 12 | 每轮提交后偏航软提示 | ❌ | ✅ | `services/drift.py::detect_drift()`，`CommitResult.drift_hint`，永不抛错 |
| 13 | 忽略留痕 `analytics_events` | ❌ | ✅ | `drift_hint_shown` / `drift_hint_ignored` + `POST /chapters/{cid}/drift/ignore` |
| 14 | 第二层固定「规划钩子兑现」 | ❌ | ✅ | `text_checks.hook_payoff`，未兑现生成 high 级问题单 |
| 15 | 钩子检查拿到规划钩子 | ❌ | ✅ | 改读 `goals.promised_payoff` / `hook_type`（`chapters` 确实没有 `hook_text`） |
| 16 | `author_intent` / `current_focus` | ❌ | ✅ | 迁移 0008 + `GET/PATCH /intent` |
| 17 | 注入 Planner / Director 上下文 | ❌ | ✅ | Director 三个 prompt 都注入；Planner 侧 `generate_story_plan` 新增 `project_id`，读 `author_intent/current_focus` 并置于提示词最前（兜底模板读不懂意图，代码里明说） |
| 18 | 圣经页可编辑 + 导演台常驻 | ❌ | ✅ | `StatePanel` 两个 textarea；`DirectorDesk` 章头常驻 |
| 19 | 直改与微调以事实为界 | 🟡 | ✅ | 边界由 #3/#4 的真实拦截兜底，文案已一致 |

### 11.2 实施中发现、原 review 未列的问题

| 问题 | 现象 | 处理 |
|---|---|---|
| fake 渲染填充下限过高 | `render_beat` 固定填充到 520 字，6 拍章冲到 3200 字，直接超出番茄 2500 上限 → 加了硬校验后所有章都定不了稿 | 填充目标改为「每拍预算」，与 `beat_plan` 同源 |
| demo 章节末拍不再是 cliffhanger | 拍数从 4 变 6 后取 beat_pool 前 6 项，末拍变成 reflection，`_chapter_structural_completion` 的 hook 权重整段归零（0.9/0.433 两条用例红） | 末拍固定为 cliffhanger |
| 段落切片对齐不可靠 | 首版按段落切分后比对事实，作者删掉一段就整体错位，产生误杀 | 改为整篇比对，违规仍归属到 Beat |
| `chapter_versions.source` 文档缺失 | v1.3.2 的 `schema.sql` 没定义该列，FR-REN-05 无落点 | 迁移 0008 补列，`docs/schema.sql` 同步补定义 |

### 11.3 遗留项处理结果（批次 M，2026-10-27）

四项全部落地，后端从 85 passed 升到 **93 passed**：

| # | 原遗留 | 处理 | 证据 |
|---|---|---|---|
| 1 | Planner 未注入 `author_intent` | `generate_story_plan(..., project_id=)` 读 `projects.author_intent/current_focus`，意图块放在提示词最前（题材/篇幅约束之前）；`OnboardingPlanGenerateRequest.project_id` 透传；向导规划步新增篇幅档位选择器并带 `project_id` | `tests/test_planner_intent.py`（3 例）：意图进提示词、无 project_id 时不注入、档位改变 Beat 数 |
| 2 | 衔接拍子的提交管线断言 | 比原设想更严重：衔接拍子按「本章 seq+1」挂在场景末尾，正是 `_presentation_beat` 的默认落点，**下一笔 Delta 会把事实挂到它身上并覆盖 `focus`**。修法：`_presentation_beat` 排除 `beat_type='transition'`；`rebuild_beat_specs` 对带事实的衔接拍子抛 422；Spec 由 `_write_transition_spec` 保留；`create_transition_beat` 与重建路径共用 `transition_spec()` | `test_transition_beat_creation_flow` 扩展为「提交后事实不落到衔接拍子 + Spec 不被重建 + 人为挂事实则 422」；回退 `beat_type` 过滤可让该用例变红 |
| 3 | `docs/schema.sql` 与真库漂移 | 补齐 20 张表缺列、`narrative_branches` 整表、2 个枚举类型、2 处枚举取值；文档在空库上 `psql -f` 一次跑通（42 表）；新增契约测试逐表/列/类型/枚举比对 `information_schema` | `tests/test_schema_doc_contract.py`（2 例）；删一列或改一个枚举值即失败 |
| 4 | 偏航阈值需要校准 | 三个阈值移入 `Settings`（`drift_ratio` / `drift_match_threshold` / `drift_new_entity_threshold`），模块内不留第二份默认值；`drift_hint.threshold` 回报本次标准；标定方法写进 ADR-018 | `tests/test_drift_calibration.py`（3 例）：改设置即改判定 |

> 说明：阈值本身仍是未标定的启发式数字——本轮做的是「让它可标定、可回溯」，
> 真正的数值要等 `drift_hint_shown` / `drift_hint_ignored` 有真实数据后再定。
> 这一点写在 `core/config.py` 的注释与 ADR-018 里，不假装已验证。
