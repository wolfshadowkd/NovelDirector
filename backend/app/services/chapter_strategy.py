"""章节策略服务（P2 / P3）。

职责边界：
- **只产出策略**（目标 / 冲突 / 锚点 / 场景功能位 / 钩子指向），不产出任何情节；
- 锚点池从本章局面要素派生，不新造一套 ID 空间——`anchor_id` 就是 `affordance_id`，
  这样"这一锚有没有碰过"直接读 `divergence.fulfillments`，不需要
  额外维护一张对照表（两处存必然漂移）；
- 收敛判定全部由代码完成：`slack` 决定三个选项必须满足什么，不合格就回灌重试。

为什么收敛要写成代码：日志里模型被要求"注意收敛"时，三案依旧各写各的，
最后一场还在开新坑。`slack` 是一个可以判定的数字，而"叙事重力"不是。
"""

from __future__ import annotations

import logging
from typing import Any, Iterable, Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed
from app.schemas.arc_blueprint import ChapterBlueprint, WordWindow
from app.schemas.chapter_strategy import (
    SLOT_LABELS,
    ChapterAnchor,
    ChapterStrategy,
    ChapterStrategyOptions,
    ConvergenceState,
    anchor_closure,
    anchor_states,
    convergence_state,
    default_slot_plan,
)
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.prompt_format import render_inline

logger = logging.getLogger("noveldirector.chapter_strategy")


STRATEGY_SYSTEM_PROMPT = """你是商业网文共创系统的章节策略节点（Chapter Strategist）。

## 你的产物是什么
你**不写情节**。你只决定「这一章用什么方式去论证一件事」，让后面的场景导演在
这个框架内逐场发挥。

## 硬规则
1. 三组策略必须在**论证方式**上不同，而不是措辞不同：
   - 可以不同的维度：本章目标的重心（拿到东西 / 摆脱追捕 / 改变关系 / 守住秘密）、
     核心冲突的轴（人 vs 人 / 人 vs 环境 / 人 vs 自己 / 人 vs 规则）、
     节奏形状（缓起急收 / 一路加压 / 反转收束）。
   - 不允许只是把同一组目标和冲突换个说法。
2. `chapter_goal` 必须是一句**可判定真假**的事实（"她拿到了那把钥匙"），
   不是感受（"她感到不安"）。
3. `central_conflict` 必须写清：谁要什么、谁在拦、用什么方式拦。
4. `anchor_ids` 只能取自给出的【锚点池】，且必须是锚点池的子集。
   不要新增锚点，不要改锚点 id。
5. `scene_budget` 只能在给定区间内取值。
6. `scene_slots` 的数量必须等于 `scene_budget`：
   - 第一场固定 `open`，最后一场固定 `converge`；
   - 中间从 `probe`（试探交涉）/ `escalate`（加压）/ `cost`（付出代价）/ `turn`（反转）里选；
   - 每个 slot 的 `function` 只写"这一场要完成什么工作"，**禁止写具体人物动作**。
7. `hook_target` 只写章末钩子的**性质**（卡在什么状态上算钩子成立），不要写具体画面、不要替作者定结局。
8. `divergence` 说明"选这组策略，本章读起来会是什么样"，三组必须互不相同。

## 输出 JSON Schema
只输出合法 JSON（首字符 `{`，尾字符 `}`，禁止 Markdown 围栏）：
{
  "strategies": [
    {
      "strategy_id": "S1 | S2 | S3",
      "title": "string（8~16 字，概括这组的论证方式）",
      "chapter_goal": "string（可判定真假的本章终局事实）",
      "central_conflict": "string（谁要什么 / 谁在拦 / 怎么拦）",
      "anchor_ids": ["string（取自锚点池）"],
      "scene_budget": "integer（在给定区间内）",
      "scene_slots": [
        {"index": 1, "kind": "open", "function": "string（本场要完成的工作，不写情节）"}
      ],
      "hook_target": "string（章末钩子的性质标准，不写具体画面）",
      "tone": "string",
      "risk": "string（选它的代价/风险）",
      "divergence": "string（选它本章读起来是什么样）"
    }
  ]
}"""


# ---------------------------------------------------------------------------
# 锚点池与默认策略（确定性，不花模型调用）
# ---------------------------------------------------------------------------


def derive_anchor_pool(
    blueprint: ChapterBlueprint | dict[str, Any],
    *,
    scene_budget: int,
) -> list[ChapterAnchor]:
    """从本章局面卡派生锚点池。

    唯一来源是 `scene_affordances`：摆在桌面上的物理要素，**没有顺序**，
    所以每个锚点的窗口都是整章 `[1, scene_budget]`——作者什么时候碰它都合法。

    为什么不再有第二个来源：旧版把 `waypoints` 也并进来，而路标写的是「必须发生
    的事」，于是锚点池等于「按顺序摊开的待办清单」。模型为了对齐它们，把路标
    原句抄进三个选项里，交互就退化成播片。要素没有「完成」这回事，只有「碰没碰」。
    """
    cb = blueprint.model_dump() if isinstance(blueprint, ChapterBlueprint) else dict(blueprint or {})
    budget = max(1, int(scene_budget))

    pool: list[ChapterAnchor] = []
    seen: set[str] = set()

    for i, raw in enumerate(cb.get("scene_affordances") or [], start=1):
        aff = raw if isinstance(raw, dict) else {"label": str(raw)}
        aid = str(aff.get("affordance_id") or "").strip()
        label = str(aff.get("label") or aff.get("detail") or "").strip()
        if not label:
            continue
        # 要素 id 不做严格校验：它只是引用标识，重复时补序号，不因此丢内容。
        if not aid:
            aid = f"af_{i}"
        if aid in seen:
            aid = f"{aid}_{i}"
        seen.add(aid)
        detail = str(aff.get("detail") or "").strip()
        pool.append(
            ChapterAnchor(
                anchor_id=aid,
                label=label if not detail or detail == label else f"{label}：{detail}",
                # 无顺序要素：整章都能碰
                window=[1, budget],
                substitutes=[],
                must_hit=False,
            )
        )
    return pool


def derive_default_strategy(
    blueprint: ChapterBlueprint | dict[str, Any],
    *,
    scene_budget: int | None = None,
    anchors: Sequence[ChapterAnchor] | None = None,
) -> ChapterStrategy:
    """不用模型也能得到一组成立的策略。

    存在的理由：章节上下文在**任何**入口都可能被打开（刷新、断点恢复、老数据）。
    如果默认策略必须靠一次模型调用才能有，那么"打开一个旧章节"就会变成一次
    几十秒的等待，或者一次必然的失败。默认策略只复用蓝图里已经写好的东西。
    """
    budget = int(scene_budget or _estimated_turns_of(blueprint))
    budget = max(2, min(6, budget))
    pool = list(anchors or derive_anchor_pool(blueprint, scene_budget=budget))
    cb = blueprint.model_dump() if isinstance(blueprint, ChapterBlueprint) else dict(blueprint or {})
    guardrails = cb.get("commercial_guardrails") or {}
    # 钩子只取**性质**（hook_requirement），不再把旧版那句写死的章末画面
    # 当成策略的 `hook_target`——它会把三组策略的收尾全绑在同一帧画面上。
    hook_target = str(guardrails.get("hook_requirement") or "")
    window = None
    raw_window = guardrails.get("word_window") or cb.get("word_window")
    if isinstance(raw_window, dict):
        try:
            window = WordWindow.model_validate(raw_window)
        except Exception:  # noqa: BLE001 - 坏窗口不如没有窗口
            window = None
    return ChapterStrategy(
        strategy_id="S0",
        title=str(cb.get("working_title") or "本章默认策略"),
        chapter_goal=str(cb.get("chapter_goal") or ""),
        central_conflict=str(cb.get("active_conflict_and_pressure") or ""),
        anchor_ids=[a.anchor_id for a in pool],
        scene_budget=budget,
        scene_slots=default_slot_plan(budget),
        hook_target=hook_target,
        word_window=window,
        tone="",
        risk="",
        divergence="",
        source="derived",
    )


def _estimated_turns_of(blueprint: ChapterBlueprint | dict[str, Any]) -> int:
    if isinstance(blueprint, ChapterBlueprint):
        return int(blueprint.estimated_turns)
    return int((blueprint or {}).get("estimated_turns") or 3)


def scene_budget_range(
    blueprint: ChapterBlueprint | dict[str, Any],
) -> tuple[int, int]:
    """允许的策略场景数区间。

    只允许 ±1 的弹性：完全放开会让"这一章写不完就再加一场"变成常态，
    而那正是章节永远收不住尾的机制。
    """
    base = _estimated_turns_of(blueprint)
    return max(2, base - 1), min(6, base + 1)


def clamp_scene_budget(blueprint: ChapterBlueprint | dict[str, Any], value: Any) -> int:
    low, high = scene_budget_range(blueprint)
    try:
        budget = int(value)
    except (TypeError, ValueError):
        budget = _estimated_turns_of(blueprint)
    return max(low, min(high, budget))


# ---------------------------------------------------------------------------
# 策略校验
# ---------------------------------------------------------------------------


def validate_strategy_anchors(
    strategies: Iterable[ChapterStrategy],
    pool: Sequence[ChapterAnchor],
) -> list[str]:
    """策略引用的锚点必须真的存在。"""
    known = {a.anchor_id for a in pool}
    errs: list[str] = []
    for s in strategies:
        unknown = [aid for aid in s.anchor_ids if aid not in known]
        if unknown:
            errs.append(
                f"策略 {s.strategy_id} 引用了锚点池里没有的锚点：{'、'.join(unknown)}"
            )
        if not s.anchor_ids:
            errs.append(f"策略 {s.strategy_id} 没有使用任何锚点，本章将无法收束到单元目标")
    return errs


def validate_option_intents(options: Sequence[Any]) -> list[str]:
    """选前三案的结构校验：只查「三条路是不是真的不同」。

    选前不再有 state_deltas、代价 id、锚点推进——那些都在选定之后才推演。
    所以这里只查三件事：
    * 三条路的 `action_intent` 不能同义（同一句话换三种说法等于只有一条路）；
    * `strategy_type` 不能撞车；
    * 每条路都必须说得出「打算干什么」，空意图的选项作者点不出意义。

    同义判定用字符二元组（Jaccard ≥ 0.8）：比"完全相同"宽一点，能抓到
    "亮出编号硬顶规程" vs "亮出编号顶回去"这种改写，又不会误杀真正不同的路。
    """
    errs: list[str] = []
    if len(options) < 2:
        return errs

    def _bigrams(text: str) -> set[str]:
        clean = "".join(ch for ch in (text or "") if not ch.isspace())
        return {clean[i : i + 2] for i in range(len(clean) - 1)}

    seen_types: dict[str, str] = {}
    for opt in options:
        oid = str(getattr(opt, "option_id", "?"))
        intent = str(getattr(opt, "action_intent", "") or "").strip()
        if len(intent) < 8:
            errs.append(f"选项 {oid} 的 action_intent 太短或为空：作者看不出这条路要干什么")
        stype = str(getattr(opt, "strategy_type", "") or "")
        if stype and stype in seen_types:
            errs.append(
                f"选项 {oid} 与 {seen_types[stype]} 的 strategy_type 都是「{stype}」，三条路必须各有各的走法"
            )
        elif stype:
            seen_types[stype] = oid

    for i in range(len(options)):
        for j in range(i + 1, len(options)):
            a = _bigrams(str(getattr(options[i], "action_intent", "") or ""))
            b = _bigrams(str(getattr(options[j], "action_intent", "") or ""))
            if not a or not b:
                continue
            same = len(a & b) / len(a | b)
            if same >= 0.8:
                errs.append(
                    f"选项 {getattr(options[i], 'option_id', '?')} 与 "
                    f"{getattr(options[j], 'option_id', '?')} 的 action_intent 是同一件事的两种说法"
                )
    return errs


# ---------------------------------------------------------------------------
# 提示词
# ---------------------------------------------------------------------------


def build_strategy_block(
    strategy: ChapterStrategy,
    state: ConvergenceState,
    anchors: Sequence[ChapterAnchor],
    *,
    fulfilled_ids: set[str] | None = None,
    exit_state: Any = None,
    at_last_scene: bool = False,
    honor_slot_plan: bool = True,
) -> str:
    """给场景导演看的「本章策略」段。

    刻意把「第几场 / 功能位 / 余量」写在最前面：导演台最容易犯的错不是想不出
    三个方案，而是把第 4 场的戏提前到第 2 场演完，然后第 4 场无事可做。

    v4.0 起"本场是不是最后一场"不再由余量决定：余量用尽只意味着"这一场必须往收束上走"，
    真正的收尾由 `exit_state`（字数窗口 + 钩子就绪）判定。两个口径分开写进提示词，
    否则模型会在第 3 场就把整章讲完，或者在第 6 场还在开新坑。

    `honor_slot_plan=False`（策略层关闭时的默认路径）：不再写"本场功能位"。
    没人亲手选过策略，那张 1→2→3→4→5 的功能位表就是一条自己给自己发的轨道——
    日志 d31e9d9b 里正是它把刚砍掉的"死路标"又装了回去。此时只保留场次软预算、
    锚点窗口与收尾判定，先碰哪个要素交给作者这一回合的选择。
    """
    done = {str(x) for x in (fulfilled_ids or set())}
    states = anchor_states(anchors, used_scenes=state.used_scenes, fulfilled_ids=done)
    label_map = {a.anchor_id: a for a in anchors}
    status_cn = {
        "open": "未到窗口",
        "due": "本场可落地",
        "missed": "窗口已过",
        "fulfilled": "已落地",
        "deferred": "已顺延",
    }

    lines = [
        "## 本章策略（已选定，是约束不是建议）",
        f"- 策略：{strategy.strategy_id}「{strategy.title}」",
        f"- 本章目标：{strategy.chapter_goal}",
        f"- 核心冲突：{strategy.central_conflict}",
        f"- 场景进度：第 {state.next_scene} / {state.scene_budget} 场（软预算）",
    ]
    if state.slot_kind and honor_slot_plan:
        lines.append(
            f"- 本场功能位：{state.slot_kind} —— "
            f"{state.slot_function or SLOT_LABELS.get(state.slot_kind, '')}"
        )
    lines.append(f"- 收敛余量（slack={max(0, state.slack)} 场）：{state.requirement}")
    if exit_state is not None:
        window = getattr(exit_state, "word_window", None)
        chars = int(getattr(exit_state, "current_chars", 0) or 0)
        if window is not None:
            lines.append(
                f"- 字数窗口：{window.min}~{window.max}，已写约 {chars} 字"
            )
        lines.append(
            f"- 本章能否在此收尾：{'可以' if getattr(exit_state, 'can_close', False) else '还不能'}——"
            f"{getattr(exit_state, 'reason', '')}"
        )
    if at_last_scene:
        lines.append(
            "- **这一场是回合软预算内的最后一拍**：三个方案都必须落在本章目标上并收出一个钩子；"
            "不要在结尾把冲突解决干净——断章要断在读者最想翻下一页的那一帧。"
        )

    lines.append("- 锚点窗口：")
    for st in states:
        anchor = label_map.get(st.anchor_id)
        subs = st.substitutes or (anchor.substitutes if anchor else [])
        extra = f"；可替代：{'、'.join(subs)}" if subs else ""
        lines.append(
            f"  - {st.anchor_id}「{st.label}」窗口 第{st.window[0]}~{st.window[1]}场 · "
            f"{status_cn.get(st.status, st.status)}{extra}"
        )
        if st.status == "missed":
            # 窗口已过又没声明替代项时，至少要把"还能走哪条路"说出来。
            # 否则作者跑偏一次，这个锚点就永远到不了了——而那正是
            # "章节永远收不住"的机制。
            alts = resolve_substitutes(list(anchors), missed_id=st.anchor_id)
            alt_ids = [
                a.anchor_id
                for a in alts
                if a.anchor_id not in done and a.anchor_id != st.anchor_id
            ]
            if alt_ids:
                lines.append(
                    f"    → 这一锚窗口已过，不要再补演；改走：{'、'.join(alt_ids[:3])}"
                    "（或把它留作章末压力）"
                )

    if strategy.hook_target:
        lines.append(f"- 本章钩子指向：{strategy.hook_target}")
    if strategy.tone:
        lines.append(f"- 基调：{strategy.tone}")

    if honor_slot_plan:
        lines.append(
            "- 使用约束：三个方案都必须落在「本场功能位」上，不要越位演后面场次的功能；"
            "窗口已过的锚点不要再试图补演（补演会让本章变成流水账），"
            "需要时改用它的替代锚点，或把未落地的锚点转成章末压力。"
        )
    else:
        lines.append(
            "- 使用约束：没有「第几场该做什么」的轨道——三个方案各自踩不同的局面要素即可；"
            "越靠后的场次越该往收束上走，但先碰哪个要素、要不要现在就用掉出口，由这一回合的选择决定。"
            "窗口已过的锚点不要再补演，需要时改用替代锚点，或把它转成章末压力。"
        )
    return "\n".join(lines)


def build_strategy_user_prompt(
    *,
    chapter_no: int,
    blueprint: ChapterBlueprint | dict[str, Any],
    anchors: Sequence[ChapterAnchor],
    budget_low: int,
    budget_high: int,
    arc_block: str = "",
    pressure_block: str = "",
    previous_chapter_tail: str = "",
    previous_summaries: Sequence[str] = (),
) -> str:
    cb = blueprint.model_dump() if isinstance(blueprint, ChapterBlueprint) else dict(blueprint or {})
    guardrails = cb.get("commercial_guardrails") or {}
    exit_hook = guardrails.get("hook_requirement") or (cb.get("exit_hook") or {}).get("hook_target") or ""
    parts: list[str] = []
    if arc_block:
        parts.append(arc_block)
        parts.append("")
    parts.append(
        f"""## 章节坐标
- 第 {chapter_no} 章《{cb.get("working_title") or ""}》
- 本章目标（蓝图给定，必须被策略承接）：{cb.get("chapter_goal") or ""}
- 入场前提：{cb.get("entry_premise") or ""}
- 既有冲突与压力：{cb.get("active_conflict_and_pressure") or ""}
- 章型：{cb.get("chapter_type") or "mixed"}（决定对白与动作的配比）
- 目标字数：{cb.get("target_word_count") or 2500}
- 章末钩子性质标准（蓝图给定）：{render_inline(exit_hook)}
- 场景数区间：{budget_low}~{budget_high} 场"""
    )
    parts.append("")
    parts.append("## 桌上的局面要素（锚点池：只能引用这些 id；碰不碰、先碰哪个由策略决定）")
    for a in anchors:
        parts.append(f"- {a.anchor_id}：{a.label}")
    if previous_summaries:
        parts.append("")
        parts.append("## 前几章已发生的事（必须继承，不得与之矛盾）")
        for line in previous_summaries[-6:]:
            text = str(line or "").strip()
            if text:
                parts.append(f"- {text[:200]}")
    if previous_chapter_tail.strip():
        parts.append("")
        parts.append("## 上一章结尾（本章从这里接）")
        parts.append(previous_chapter_tail.strip()[-600:])
    if pressure_block:
        parts.append("")
        parts.append(pressure_block)
    parts.append("")
    parts.append(
        "请给出 3 组在**论证方式**上真正不同的章节策略 JSON。"
        "不要写具体情节，不要写人物动作。"
    )
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# 生成
# ---------------------------------------------------------------------------


async def generate_chapter_strategies(
    session: AsyncSession,
    *,
    chapter_no: int,
    blueprint: ChapterBlueprint | dict[str, Any],
    anchors: Sequence[ChapterAnchor],
    arc_block: str = "",
    pressure_block: str = "",
    previous_chapter_tail: str = "",
    previous_summaries: Sequence[str] = (),
    user_id: str | None = None,
) -> list[ChapterStrategy]:
    """生成 3 组章节策略，并在代码层校验。

    校验失败会把违规原因回灌重试一次。两次都不合格就抛错——给作者三组看起来
    不同、其实一样的策略，比让他重试一次糟糕得多，因为那会让他以为"选过了"。
    """
    low, high = scene_budget_range(blueprint)
    user_prompt = build_strategy_user_prompt(
        chapter_no=chapter_no,
        blueprint=blueprint,
        anchors=anchors,
        budget_low=low,
        budget_high=high,
        arc_block=arc_block,
        pressure_block=pressure_block,
        previous_chapter_tail=previous_chapter_tail,
        previous_summaries=previous_summaries,
    )

    response: GatewayResponse | None = None
    extra = ""
    last_errors: list[str] = []
    for _attempt in range(2):
        try:
            response = await model_gateway.chat_completion(
                node="strategist",
                task_name=f"构思章节策略 (Chapter Strategist 第{chapter_no}章)",
                messages=[
                    {"role": "system", "content": STRATEGY_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt + extra},
                ],
                session=session,
                user_id=user_id,
                prompt_template="chapter_strategy_v1",
                prompt_version="v1.0",
                temperature=0.8,
                max_tokens=8192,
                response_format={"type": "json_object"},
                schema_validator=ChapterStrategyOptions,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("章节策略生成失败: %s", exc)
            if not (response and response.provider == "fake"):
                raise HardValidationFailed(f"章节策略: 模型生成失败: {exc}，请重试")

        if not (response and response.parsed_json):
            if response is not None and response.provider == "fake":
                break
            raise HardValidationFailed("章节策略: 模型未返回有效 JSON，请重试")

        output = (
            response.parsed_json
            if isinstance(response.parsed_json, ChapterStrategyOptions)
            else ChapterStrategyOptions.model_validate(response.parsed_json)
        )
        strategies = list(output.strategies)
        last_errors = validate_strategy_anchors(strategies, anchors)
        if not last_errors:
            for s in strategies:
                object.__setattr__(s, "scene_budget", clamp_scene_budget(blueprint, s.scene_budget))
            return strategies
        logger.info("章节策略: 锚点校验失败（%s 处），回灌重试", len(last_errors))
        extra = (
            "\n\n【重试】上一次的策略有以下问题，请重新输出完整 JSON：\n- "
            + "\n- ".join(last_errors)
        )

    if last_errors:
        raise HardValidationFailed(
            "章节策略: 生成的策略没有正确引用锚点池，已连续两次打回：\n- "
            + "\n- ".join(last_errors[:4])
        )

    # fake provider 兜底：给一组确定性策略，让端到端流程仍能走通。
    return [derive_default_strategy(blueprint, anchors=anchors)]


# ---------------------------------------------------------------------------
# 结算
# ---------------------------------------------------------------------------


def settle_anchors(
    anchors: Sequence[ChapterAnchor],
    *,
    used_scenes: int,
    fulfilled_ids: set[str],
) -> dict[str, Any]:
    """章末结算：返回锚点状态与未落地锚点的处置方式。"""
    states = anchor_states(anchors, used_scenes=used_scenes, fulfilled_ids=fulfilled_ids)
    closure = anchor_closure(list(anchors), states)
    return {
        "states": [s.model_dump(mode="json") for s in states],
        "closure": closure,
    }


def summarize_strategy(strategy: ChapterStrategy) -> dict[str, Any]:
    """给前端/断点用的策略快照（场景功能位展开成可读文本）。"""
    data = strategy.model_dump(mode="json")
    data["slot_plan"] = [
        {
            "index": s.index,
            "kind": s.kind,
            "function": s.function,
            "label": SLOT_LABELS.get(s.kind, s.kind),
        }
        for s in strategy.scene_slots
    ]
    return data


def resolve_substitutes(
    anchors: Sequence[ChapterAnchor],
    *,
    missed_id: str,
) -> list[ChapterAnchor]:
    """窗口已过的锚点还能换成谁。

    先看它自己声明的替代项；没有就退化为「窗口还开着的其它锚点」——
    作者跑偏之后，能把本章拉回单元目标的只剩这些。
    """
    by_id = {a.anchor_id: a for a in anchors}
    anchor = by_id.get(missed_id)
    if anchor is None:
        return []
    declared = [by_id[s] for s in anchor.substitutes if s in by_id]
    if declared:
        return declared
    return [a for a in anchors if a.anchor_id != missed_id]


def convergence_for(
    strategy: ChapterStrategy,
    anchors: Sequence[ChapterAnchor],
    *,
    used_scenes: int,
    fulfilled_ids: set[str],
) -> ConvergenceState:
    return convergence_state(
        strategy, list(anchors), used_scenes=used_scenes, fulfilled_ids=fulfilled_ids
    )
