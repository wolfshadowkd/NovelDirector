# 导演台交互流程 Review（2026-10-28）

> 评审对象：`frontend/src/components/DirectorDesk.tsx`、`backend/app/services/director.py`、
> `backend/app/api/routes_director.py`、`backend/app/services/render.py`（渲染闸门）。
> 对照基准：PRD v1.3.2 §15.6（导演台页）、§7.1–7.4、FR-DIR-01～14；
> 《单章推进时序说明（整改对照件）》§2 一轮标准步骤、§4 渲染闸门、§6 验收清单（10 项）。
> 证据来源：`backend/logs/llm.jsonl`、`backend/logs/noveldirector.log`、
> 运行库 `noveldirector`（session `86960b60`，project `997365f9`）。
> 本轮只评审、给方案，未改代码。
>
> **2026-10-28 已执行完毕**（D1–D6 全部落地）：见文末 §8「执行结果」。
> 后端 `115 passed`，前端 `tsc -b` + `vite build` 通过。

---

## 0. 一句话结论

**乱在状态归属，不在视觉。** 三处同时写同一份"本轮选项 / 轮次 / 基线版本"：
`useEffect([stateVersion])`、提交后的 `loadOptionsForSession()`、服务端 `director_turns` 的自增计数。
没有唯一事实源，于是每次提交都出现「提示一闪而过 / 选项闪断 / 误报 stale / 版本对不上」。

比"乱"更严重的是两条**数据完整性**问题，日志里都能直接看到：
1. **自定义推进**：模型输出因 schema 不匹配被静默丢弃，兜底桩把作者的原话整段写成了
   `character.current_goal`；
2. **选项生成**：5 次 Director 调用的 prompt **字节完全相同**——prompt 里根本没有状态值，
   所以"下一轮选项由新状态驱动"在结构上不可能成立。

严重度：**P0 5 条 / P1 6 条 / P2 6 条**，其中 4 条直接违反验收清单的硬条款。

---

## 1. 验收清单 10 项逐条判定

| # | 检查项 | 通过标准 | 现状 | 证据 |
|---|---|---|---|---|
| 1 | 多轮循环 | 可连续推进 ≥3 轮；无"选一次即渲染" | ⚠️ 循环在，但**手动收束可零提交解锁渲染** | `test_director_multi_turn_flow.py:110-131` |
| 2 | 选项来源 | Director 实时生成；**代码中无固定四模板拼装** | ❌ 有，且是 LLM 失败/假模型时的默认路径 | `director.py:640-641`、`:217` |
| 3 | 选项数量与构成 | 3 选项 + 自定义（等权） | ⚠️ LLM 3 个、兜底 4 个；自定义是独立 Card | `director.py:547`、`DirectorDesk.tsx:775` |
| 4 | 状态驱动 | 第 N+1 轮上下文含第 N 轮新状态（日志可查） | ❌ **5 次调用 prompt 完全相同** | 见 §2.2 |
| 5 | 试演与摘要 | 确认前有试演 + **人话**摘要；未确认不落库 | ⚠️ 有，但摘要是裸字段名；试演单次 22–32s | `DirectorDesk.tsx:689-693` |
| 6 | 自定义通道 | 经 DeltaExtractor + **同一套硬校验**，违规被拦并给规则 | ❌ 契约是桩、`passed_filter` 硬编码 TRUE、模型结果被丢弃 | 见 §2.3 |
| 7 | 渲染闸门 | 未达标时入口不可用并**注明缺项** | ❌ 只判 `status='directing'`；不判覆盖率；无缺项清单 | `Manuscript.tsx:279`、`render.py:134-191` |
| 8 | Spec 完整性 | 每条 DeltaItem 恰一个主呈现 | ✅ 闸门里做了 | `render.py:159-191` |
| 9 | 状态可见性 | 状态/目标树/伏笔/下一轮选项 四项可见变化 | ❌ 只有目标树 | `DirectorDesk.tsx:799-856` |
| 10 | 会话恢复 | 切走再回原样恢复 | ⚠️ 会话能恢复，**暂存选择与提示丢失**，恢复即误报 stale | `DirectorDesk.tsx:98-126` |

**4 项不通过、4 项部分通过。** 不是打磨问题，是流程骨架与设计不一致。

---

## 2. 日志与库里的真实轨迹

### 2.1 六分钟内的实际请求（`noveldirector.log`）

| 时刻 | 请求 | 耗时 |
|---|---|---|
| 10:34:47 | `POST /options`（开章） | 5.6s |
| 10:37:08 | `POST /custom` | 4.4s |
| 10:38:56 | `POST /preview`（option `769fdbe4`） | **21.8s** |
| 10:40:01 | `POST /preview`（**同一个** `769fdbe4`） | **30.6s** |
| 10:40:05 | `POST /options` | 8.6s |
| 10:40:08 | `POST /preview`（**还是** `769fdbe4`） | **32.0s** |
| 10:40:19 | `POST /select` | 0.1s |
| 10:40:39 | `POST /preview`（新 option `984eddf9`） | 22.0s |

读出来的三件事：

1. **同一个选项被预演三次，合计 84 秒。** 没有按 `option_id` 缓存，也没有 in-flight 去重。
2. **六分钟只提交了 1 次。** 最重的交互（试演 84s）和最轻的交互（提交 0.1s）完全倒置。
3. 提交后没有"正在生成下一轮"的骨架，只有一次 8.6s 的静默等待。

### 2.2 选项 prompt 是"状态盲"的（验收 #4 的直接反证）

5 次 Director 调用的 messages 做 md5，**全部相同**（`96af8988`），横跨 10:34:47 → 10:40:26，
中间还夹了一次状态提交：

```
2026-10-28T10:34:47  96af8988
2026-10-28T10:37:13  96af8988
2026-10-28T10:39:16  96af8988
2026-10-28T10:40:05  96af8988
2026-10-28T10:40:26  96af8988
```

（这 5 次 LLM 调用只对应 2 条 `POST /options`，其余应是前端切走/取消后仍跑完的请求。
不论如何，**prompt 内容一致**这一点不受影响。）

原因在 `_generate_director_options_llm` 的上下文清单（`director.py:517-527`）：

```
【当前章节】第N章《标题》
【本章大纲目标】goal_text
【在场角色】名字(role), ...
【进行中剧情线】名字, ...
【作者意图】...
```

**只有名字，没有任何状态值**：没有 `current_goal`、没有关系数值、没有持有、没有未回收伏笔、
没有 must_happen 清单、没有上一轮的提交摘要。`load_state()` 虽然被调用了，但它的内容
基本没进 prompt。所以第 2 轮和第 1 轮的选项只能靠"重新抽卡"产生差异——这正是"选项看起来
永远差不多、只能不停换一批"的根因。

### 2.3 自定义推进：模型输出被丢弃，桩把原话写进角色目标

`DeltaExtractor` 的 prompt 只有两行（`director.py:872-877`）：作者输入 + 章节 ID，
**没有状态、没有输出 Schema、没有实体 ID 列表**。模型只能自由发挥，实际返回：

```json
{"state_delta": {"summary": "...", "items": [{"type": "character_goal", "target": "林寻", ...}]}}
```

而代码只认顶层 `items`：

```python
draft_data = res.parsed_json if (isinstance(res.parsed_json, dict) and "items" in res.parsed_json) \
             else fake_llm.custom_delta(...)      # director.py:893-897
```

`{"state_delta": {...}}` 没有顶层 `items` → **静默落到 fake_llm**。于是 4.4 秒的模型调用是空转，
真正落库的是桩函数的结果：

| 字段 | 落库值 |
|---|---|
| `character.current_goal` | `林寻和陈默在末世中逃亡，面临生存危机。重点突出末世的恶劣环境，林寻和陈默和好友羁绊，铺垫后续陈默为救林寻牺牲` |
| `thread.progress` | `0.05` |
| `timeline.add_event.summary` | 同上整段 |

**作者写的是一句导演指令，系统把它当成了主角的目标。** 这不是"体验问题"，是把脏数据写进了
唯一事实源。而且 `state_deltas.user_custom_input` 是空的——连原文都没留，事后无法追责。

### 2.4 `turn_no` 的语义（`director_turns`）

```
turn_no | stage            | expected_state_version
1       | options_generated| 0
2       | delta_validating | 0      ← 一次自定义提交
3       | options_generated| 1
```

- **1 次提交 = 3 个 turn。** `turn_no` 记的是"生成过几次选项"，UI 却当 `Round #N` 展示
  （`DirectorDesk.tsx:383`、`:557`）。`test_director_multi_turn_flow.py:47` 把这个语义
  写进了断言，等于把错误固化。
- `stage` 枚举有 6 个值（`options_generated / option_previewed / delta_validating /
  delta_confirmed / committed / rejected`），代码只写前两个、**从不推进**。
- `UNIQUE(session_id, turn_no)` + `_next_turn_no = MAX+1` 且不加锁（`director.py:122-128`）：
  双击"生成选项"会撞唯一键，一次请求直接失败。

### 2.5 恢复即误报 stale

`get_active_session` 回吐 `options_state_version = 最后一个 turn 的 expected_state_version`
（`director.py:1062`），这里是 **1**，而 `projects.state_version` 已是 **2**。
前端 `stale = optionsVersion !== stateVersion`（`DirectorDesk.tsx:70`）→ 一进页面红条 +
"确认推进此步"禁用（`:581-585`、`:704`）。唯一出路是点"刷新选项"，又一次 LLM 调用。

---

## 3. 问题清单

### P0-1 自定义推进链路是坏的（数据污染）

四个缺陷叠在一条链路上：

1. **Schema 不匹配且静默降级**：模型返回 `{state_delta:{items}}`，代码只认顶层 `items`，
   直接落桩（`director.py:893-897`）。没有日志、没有告警、没有"降级"标记。
2. **桩函数把原话当状态**：`fake_llm.custom_delta` 把整段输入塞进 `current_goal`（§2.3 表格）。
3. **不做硬过滤**：选项行 `passed_filter` 硬编码 `TRUE`，`action_contract` 是手搓桩
   （`actors=[主角], referenced_threads=[], target_entities=[]`），**从不调用
   `validate_action_contract`**（对比系统选项路径 `director.py:652-655`）。
4. **不预览、不确认、直接落库**：拿到 draft 就 `commit_delta`（`director.py:951`）。

对照件 §2-③⑥ 要求自定义输入走同一套校验并在确认前给试演；§6-6 要求"违规输入被拦并给出
具体规则"。现在它是全流程唯一的**无校验入口**，也是唯一**跳过确认**的入口。

### P0-2 选项 prompt 不含状态，每轮必然同质

见 §2.2。验收 #4"第 N+1 轮选项的上下文含第 N 轮提交后的新状态（日志可查）"——
日志恰恰证明它**不含**。这不是"模型不够聪明"，是上下文清单漏了整整一层。

### P0-3 选项接口不返回"它依据的版本"，前端只能猜

`POST /options` 返回裸数组（`routes_director.py:51-62`），而服务端明明把版本写进了 turn
（`director.py:610-624`）。前端只好 `setOptionsVersion(stateVersion)` 用父组件 prop 顶替
（`DirectorDesk.tsx:153`）；而 `onChanged()` 是异步刷新，紧接着执行的
`loadOptionsForSession` 拿到的几乎必然是**刷新前的旧值**。后果：乐观锁传错版本 → 409，
或父组件刷新后 `stale` 立刻变真 → 误报红条。

**锁的基准值来自猜测，不是来自响应。** 这是流程最硬的一处错误。

### P0-4 UI 状态有两个写入者

```
useEffect([projectId, chapter.id, stateVersion])   // A：版本一变就重置
  setSession(null); setOptions([]); setStagedOption(null);
  setNotice(""); setError(""); setDriftHint(null);  // ← 把刚显示的"已提交"清掉
  → getActiveSession()

confirmCommitStaged()                              // B：提交后自己再生成一次
  onChanged();                                      // 触发 A
  setNotice("第 N 轮推进已提交…");
  await loadOptionsForSession(session.id);          // 又写一遍 options
```

A 与 B 都写 `options / optionsVersion / session`，谁后到谁赢。体感：提交成功 → 绿条闪一下消失
→ 选项清空 → 空白 8 秒 → 重新出现（可能还带红条）。**这就是"交互流程是乱的"最直接的来源。**

### P0-5 手动收束伪造 100% 完成度，闸门形同虚设

`conclude_session` 无条件写 `goals.structural_completion = 1.0, progress = 100.0,
status='achieved'`（`director.py:1096-1104`）。于是"开章 → 零提交 → 手动收束 → 渲染"完全通，
`test_director_multi_turn_flow.py:110-131` 正是在断言它。

对照件 §4 第一条是"结构完成度达标（must_happen 全覆盖是硬条件）"。现在被一个按钮绕过，
而且**把指标本身写脏了**：此后所有"100%"都不可信，校审与复盘也读不到真实值。

### P1-6 LLM 选项的文字与状态变更按数组下标配对

```python
baseline = _option_specs(state, chapter)      # 固定模板
for i, opt in enumerate(llm_options[:3]):
    base = baseline[i % len(baseline)]        # ← 按下标配，不按语义
    items = base["items"]; contract = base["action_contract"]
```
（`director.py:545-557`）

LLM 只贡献 `title/description/type/scores`，**`items` 与 `action_contract` 永远是模板的**。
两层后果：① 点"向某人交底"可能落"推进主线"的三条 item；② 硬过滤校验的是模板契约 →
`passed_filter` 对 LLM 选项**恒真**，FR-DIR-03 等于没实现。

运行库里有痕迹：turn 3 第一个选项的 `scores` 恰好等于模板默认值
`{hook:8.4, emotion:7.2, payoff:7.8, risk:0.4}`，说明那次 LLM 的分数没被采用，整条退化成模板。

### P1-7 试演同步阻塞 22–32s，无缓存、无去重、无取消

`preview_option` 每次直连 Actor 节点（`director.py:717-764`），没有 `option_id` 缓存，
也没有 in-flight 合并——同一个选项被点了三次、花了 84 秒（§2.1）。
前端 `handleStageOption` 没有请求序号：**快速点 A 再点 B，A 的响应可能后到并覆盖 B 的试演**
（`DirectorDesk.tsx:186-203`）。

### P1-8 三栏变两栏，脚本卡流整块缺失

PRD §15.6：左＝目标树，中＝推进主区，右＝双模式栏（推进期只有试演与**场景脚本卡**）。
现状 `desk-grid` 是 `1fr + 300px` 两栏（`styles.css:1259`），目标树被塞进中栏顶部；
右栏"已推进节拍流"列的是 **Delta 摘要**，还标成 `Beat #N`（`DirectorDesk.tsx:809-831`）——
Delta 不是 Beat，一条 Delta 可派生多个 Beat。

更要紧的是：**后端没有 beats/specs 的读接口**（`app/api/` 下无相关路由）。FR-DIR-12 要求
"派生结果以场景脚本卡呈现，作者可调呈现顺序与 must_not_include"，现在从 API 到 UI 都是空的。
这是本次评审里**唯一整块缺失的功能**。

### P1-9 评分只有四维、裸键名、无量表、不排序

`Object.entries(option.scores)` 直接渲染 `hook/emotion/payoff/risk` 四个英文键
（`DirectorDesk.tsx:743-748`）。PRD §15.6 要求"六维评分（雷达或条形，**评分量表须标注满分值**）"，
§7.3 给了 6 项加权公式并要求后端合成总分排序。现在缺两维、无总分、无排序，
`risk`（0–1）还和 0–10 的分混排。

### P1-10 `turn_no` 语义错位，UI 当"轮次"展示

见 §2.4。用户看到 `Round #3` 但只推进了 1 轮。这让"3–8 轮收束"不可验证，也让成本核算失真。

### P1-11 被过滤的选项仍然展示

`option-blocked` 样式 + 内联 `filter_reason`（`DirectorDesk.tsx:720-722`、`:750-752`）。
PRD §15.6 明确"被过滤掉的选项**不展示**，但留『已过滤 N 项』入口可查原因"。
现在既展示、又没有那个 N。

### P2（不阻塞，但持续制造摩擦）

| # | 问题 | 位置 |
|---|---|---|
| 12 | "生成选项 / 刷新选项 / 换一批"三个按钮语义重叠，只有后者计费 | `DirectorDesk.tsx:562-567` |
| 13 | 生成期间中栏空白无骨架（`Empty` 在 `busy==="options"` 时被隐藏） | `:615-617` |
| 14 | 两个"前往正文渲染"入口（banner + 右栏） | `:609`、`:852` |
| 15 | `isGoalReached` 的 `\|\|`/`&&` 无括号 | `:71` |
| 16 | 重 roll 章上限 4，PRD 写 5；超限 409 而非约定错误码 4001 | `config.py:32`、`director.py:159` |
| 17 | 偏航条用了不存在的 `check-warn` 类；伏笔预警不在导演台左栏（FR-DIR-10） | `DirectorDesk.tsx:409`、`styles.css:634` |

---

## 4. 目标流程 vs 现状

| 步 | 目标（对照件 §2） | 现状 | 差距 |
|---|---|---|---|
| ① 组装上下文 | 状态 + 目标 + 未回收伏笔 + 近章摘要 | 只有目标 + 角色名 + 线名 | **缺状态层** |
| ② 生成选项 | LLM 发散，禁止模板拼装 | LLM 出文案 + **模板出状态变更** | 半拼接 |
| ③ 过滤 | 按选项自带契约确定性过滤 | LLM 选项校验的是**模板契约** | 过滤失效 |
| ④ 展示 | 3 选项 + 自定义等权；六维评分标量表 | 3 选项 + 独立 Card；四维裸键名 | 不符 |
| ⑤ 预览 | 试演 + **人话**摘要 | 试演有；摘要是 `character【current_goal】` | 不符 |
| ⑥ 决策 | 确认 / 重 roll / 自定义（**同样过 ③**） | 自定义不过 ③，且直接落库 | **破口** |
| ⑦ 提交 | 单事务 → Delta → 投影 → Spec → **脚本卡** | 前四步有；脚本卡无 | 缺一环 |
| ⑧ 收束 | 完成度达标才解锁 | 手动收束可伪造达标 | **破口** |

**状态归属（"乱"的根）：**

```
现状：三个写入者争同一份 UI 状态
  useEffect[stateVersion] ──┐
  confirmCommitStaged ──────┼──> session / options / optionsVersion / notice
  getActiveSession 恢复 ────┘

目标：单一事实源 + 单向数据流
  服务端返回 {options, state_version, round_no}   ← 唯一真相
        │
        ▼
  useDirectorSession（一个 hook 持有全部派生状态，只暴露 actions）
        │
        ▼
  组件只读渲染
```

---

## 5. 修改方案

分 6 批。**D1/D2 是数据正确性，必须先做**；D3 是闸门；D4 是体验重构（依赖 D1 接口）。

### D1 自定义推进链路（后端）

1. **给 DeltaExtractor 补上下文与 Schema**：注入当前状态摘要（角色 id/name/status、
   未回收线、近 3 轮 Delta 摘要）+ 实体 ID 白名单；输出改为
   `DeltaDraft` 的正式 Schema（`entity_type/entity_id/field/to_value/reason`），
   用 Pydantic 校验。
2. **禁止静默降级**：Schema 不匹配时返回 422 + `details={raw, violations}`，
   并打 `source='extractor_failed'` 埋点；只有作者显式选择"用规则模板代替"才走桩，
   且选项行标 `degraded=true`，UI 明示。
3. **走同一套硬校验**：把 `custom_input` 的桩契约换成由 draft 反推的真实契约
   （`actors` 取 items 里出现的 character，`referenced_threads` 取 thread items），
   然后调用 `validate_action_contract`；`passed_filter` 不再硬编码。
4. **补确认环节**：`POST /custom` 拆成两步——
   `POST /custom/draft` 返回 `{draft, preview, violations}`（不落库），
   `POST /custom/commit` 带 `draft_id` 才提交。与系统选项的"试演→确认"对齐。
5. **留原文**：`state_deltas.user_custom_input` 必须写入作者原文（现在为空）。

验收：输入"林寻和陈默在末世中逃亡…"这类导演指令，落库的 `current_goal` 不得是原话整段；
非法输入返回具体冲突点；`user_custom_input` 非空。

### D2 选项上下文与契约（后端）

1. **上下文补齐**（FR-DIR-09 / 验收 #4）：prompt 增加
   - 主角当前 `current_goal / emotion / 持有`；
   - 未回收伏笔（名称 + 承诺回收章 + 重要度）；
   - 本章 `must_happen` 清单与已完成项；
   - 最近 3 轮 Delta 的 `summary`；
   - 上一轮选项的标题（避免重复给同一批）。
   验收断言：提交一次后，第二次生成的 prompt 与第一次**不相同**（md5 变化）。
2. **选项输出契约**：`{type,title,description,risk_warning,scores{6 维},items[],action_contract{}}`
   全字段由 LLM 产出并校验；缺 `action_contract` 的选项直接丢弃（FR-DIR-03 末句）。
3. **删掉 `baseline[i % len]` 按位兜底**。LLM 失败走显式降级：
   `source='rule_template'` + UI 角标"规则选项"，允许一键重试。
4. **评分**：按 §7.3 合成总分并排序，`scores` 存原始分 + `total` + `weights_version`。
5. **过滤后不下发**，返回 `filtered_count`；新增 `GET /sessions/{id}/filtered` 供抽屉查询。

验收：构造"引用已死角色"的选项，接口不再返回它且 `filtered_count=1`；
LLM 返回乱序类型时 item 与标题语义一致。

### D3 闸门与完成度（后端）

1. `conclude_session` **不再写** `structural_completion=1.0 / progress=100`；改为写
   `goals.completion_detail.manual_conclude = {at, by, coverage_at_time}`，
   章节置 `goal_reached` 但保留真实完成度。
2. `_render_gate` 增加：`structural_completion >= 0.9 且 must_happen 覆盖率 == 1.0`，
   或存在 `manual_conclude`（显式越权、二次确认、留痕）；外加"章末钩子已有 spec"。
   失败返回结构化缺项：`{missing:["must_happen:3/5","hook_spec"], completion:0.62}`。
3. 前端渲染按钮读这个结构：未达标时**禁用 + 列缺项**，不再"点了才 409"。
4. `max_rerolls_per_chapter` 改 5；超限错误码统一 `4001`。

### D4 接口与状态归属（后端 + 前端）

1. `POST /options|/reroll|/custom` 统一返回
   `{options, state_version, round_no, turn_id}`；前端删掉 `setOptionsVersion(stateVersion)`
   的猜测，改用响应值。
2. 拆开"轮次"与"生成次数"：`director_turns` 只记**推进轮**（一次 commit 一行），
   `stage` 按 `delta_validating → delta_confirmed → committed/rejected` 真实推进；
   选项生成不再插 turn。`_next_turn_no` 改 `SELECT ... FOR UPDATE` 锁 session 行。
3. 抽 `useDirectorSession(projectId, chapterId)` hook，内部持有全部派生状态，只暴露
   `start/generate/reroll/stage/commit/custom/conclude`；组件内禁止 `setOptions` 这类写操作。
   `useEffect` 只在 `[projectId, chapterId]` 上重置，**不再依赖 `stateVersion`**；
   提交后由 hook 用响应里的新版本生成下一轮，**只此一条路径**。

验收：连续提交 3 轮，绿条不消失、选项不闪断、`Round` 单调 +1、无 409；
刷新页面后 `Round` 与状态版本一致，不出现 stale 红条。

### D5 三栏与脚本卡（前端 + 新路由）

```
┌──────────────┬────────────────────────────┬────────────────────┐
│ 左：目标树     │ 中：推进主区                 │ 右：双模式          │
│ 书/卷/章/场    │  ① 本轮目标与完成度           │ 推进期：            │
│ 完成度进度条   │  ② 3 选项 + 自定义（同排等权） │  试演（缓存）        │
│ must_happen   │  ③ 暂存确认条（试演+人话摘要）  │  场景脚本卡流        │
│ 勾选状态       │  ④ 偏航提示（最低视觉等级）    │ 渲染期：正文         │
│ 伏笔预警       │                            │                    │
└──────────────┴────────────────────────────┴────────────────────┘
```

1. 目标树独立成左栏（数据已有，挪位 + 补伏笔预警 FR-DIR-10）。
2. 自定义输入上移到选项区同排，与 3 张卡等权。
3. 暂存确认固定在选项区**下方**（避免点击后页面跳动）；摘要改人话
   （`林寻 · 目标：完成「第1章…」`），字段名收进 `<details>`。
4. 试演：`option_id` 缓存 + 8s 超时降级（先显示摘要与"重试"）+ 请求序号防覆盖。
5. 按钮收敛：未开＝「开启导演会话」；进行中＝「换一批（剩 N 次）」+「卡住了？换个方向」
   （FR-DIR-08 常驻入口）+「手动收束」（次级菜单，带未达标警告）。
6. 新增 `GET /chapters/{id}/script-cards`（按场景聚合 beats + specs + delta_items）与
   `PATCH /beats/{id}/spec`（只许改 `presentation_order` / `must_not_include`）。

验收：提交一轮后右栏出现对应卡；拖动调序重载仍保持；试图改事实被 422 拒绝。

### D6 观测（后端）

1. `analytics_events` 补 `round_started / round_committed / option_previewed(ms)`；
2. `usage_records` 的导演轮次按 `round_no` 归属，别把"生成次数"算成轮次成本；
3. 运行日志页按 `round_no` 展开。

---

## 6. 执行顺序与影响面

| 批次 | 内容 | 文件 | 风险 |
|---|---|---|---|
| D1 | 自定义链路 | `director.py`、`schemas/contracts.py`、`fake_llm.py`、`api.ts` | 中（拆成两步接口） |
| D2 | 选项上下文与契约 | `director.py`、`schemas/contracts.py` | 高（prompt 与 Schema 变化，需真实模型回归） |
| D3 | 闸门与完成度 | `director.py`、`render.py`、`Manuscript.tsx`、`config.py` | 中（改 2 个既有测试断言） |
| D4 | 接口版本 + hook | `routes_director.py`、`api.ts`、`DirectorDesk.tsx` | 中 |
| D5 | 三栏 + 脚本卡 | `DirectorDesk.tsx`、`styles.css`、新路由 | 中（新功能） |
| D6 | 观测 | `analytics.py`、日志页 | 低 |

**必须同步改的测试**：
- `test_director_multi_turn_flow.py` 的 `turn_no == 2/3/4`（改 `round_no`）；
- `test_manual_session_conclude_unlocks_render_gate`（改为"未达标收束需显式越权，完成度不被篡改"）；
- 新增：`test_custom_input_schema.py`（模型输出乱形状 → 422，不静默落桩）、
  `test_director_prompt_state.py`（提交后 prompt md5 必变）。

---

## 7. 暂不做

1. 左栏目标树的书/卷级进度聚合——等卷纲数据补齐。
2. 试演流式输出——先做缓存与超时降级，收益更大且不依赖模型。
3. 六维里的"人物弧光贴合 / 伏笔平衡"自动打分——先把字段与量表补齐，算法下一轮。
4. 移动端三栏折叠——桌面端跑通再说。

---

## 8. 执行结果（2026-10-28）

### 8.1 落地清单

| 批次 | 状态 | 落点 |
|---|---|---|
| D1 自定义推进链路 | **完成** | `services/director_context.py`（新）、`director.py::draft_custom_input/commit_custom_option/_coerce_custom_payload/_contract_from_items`、`routes_director.py`（`/custom/draft`、`/custom/commit`）、`state_deltas.user_custom_input` |
| D2 选项上下文与契约 | **完成** | `director.py::_generate_director_options_llm/compose_scores/_sort_options/_bundle`、`/filtered` |
| D3 闸门与完成度 | **完成** | `director.py::conclude_session`（不再写 `structural_completion=1.0`）、`render.py::render_gate_report`、`GET /render-gate`、`RerollBudgetExhausted(4001)`、`max_rerolls_per_chapter=5`、`Manuscript.tsx` 显示 missing 清单 |
| D4 接口版本 + hook | **完成** | `/options` `/reroll` 返回信封、迁移 `0009`（`round_no`）、`hooks/useDirectorSession.ts`（新，唯一写入口）、`api.ts`/`types.ts` |
| D5 三栏 + 场景脚本卡 | **完成** | `DirectorDesk.tsx` 重写（三栏 + 3 卡 + 内联自定义输入 + 伏笔预警）、`GET /script-cards`、`PATCH /beats/{id}/spec`、`styles.css` |
| D6 观测 | **完成** | `analytics.py`（+3 事件）、`usage_records.round_no`（迁移 `0010`）、`LogViewerModal.tsx` 按轮分组 |

### 8.2 验证

```bash
cd backend && .venv/bin/python -m pytest -q
# 115 passed, 2 warnings

cd frontend && npx tsc -b && npx vite build
# 成功（dist 376 kB / gzip 112 kB）

# 开发库迁移
alembic upgrade head   # 0008 → 0010
```

新增/改写的测试：

- 新增 `test_custom_input_schema.py`：模型输出 `{state_delta:{items}}` 可识别；
  形状仍不对 → 422 且带 `details.raw`，**不落桩**；`current_goal` 不被作者原话污染。
- 新增 `test_director_prompt_state.py`：提交前后 prompt md5 必变（旧实现 5 个 prompt
  字节完全相同，md5 `96af8988`）。
- 新增 `test_director_desk_api.py`：`/filtered`、`/custom/draft`、`/custom/commit`、
  `/render-gate`、`/script-cards`、`PATCH /beats/{id}/spec`。
- 改写 `test_director_multi_turn_flow.py`：`round_no` 语义（提交后 +1，reroll 不加）。
- 改写 `test_manual_session_conclude_unlocks_render_gate`：手动收束不改完成度，
  闸门以 `manual_conclude` 放行。

### 8.3 仍未做（与 §7 一致）

- 左栏目标树只到「本章 must_happen + 进行中剧情线」，书/卷级聚合未做。
- 试演是整体返回 + 缓存，不是流式。
- 六维分数由模型自评，未做「人物弧光/伏笔平衡」的算法校验。
- 三栏在 <1180px 折叠为单栏，移动端未专门设计。
