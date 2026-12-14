"""Narrator v3.1: 场景摘要 + 整章一次成稿（v3.0 的逐回合渲染保留为回滚路径）。

特点：
1. 摘要先行（`settings.chapter_summary_first`）：逐回合只产出 300~500 字摘要 +
   3~6 个 beat，正文在整章末尾**一次**渲染。逐回合渲染是"写完才知道不行"——
   一次 500 秒跑完，闸门不过就整章重来；而且正文太长，每次调用只看得到部分上文，
   于是"Turn2 捡了手表、Turn3 又捡一次"。
2. 整章渲染按 beat 的叙事权重预设字数区间（用户要求：重要性高的拍多分字），
   一次调用输出 `{"beats":[{"beat_no","text"}]}`，全部 beat 同时在上下文里。
3. 关掉 `chapter_summary_first` 即回到 v3.0 的逐回合渲染，用于 A/B 对比。
4. 两代都保留：动态防复读黑名单、POV 锁定、字数预算、禁透红线。
"""

from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.contract_v2 import StoryContractV2
from app.schemas.execution_v3 import (
    DirectorOptionV3,
    SceneBeat,
    SceneStyleDirectives,
    TurnRenderResponse,
    TurnSceneSummary,
)
from app.schemas.runtime_state import RuntimeStateV2
from app.services.common import count_words
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.style_context import build_style_context, render_context_block

logger = logging.getLogger("noveldirector.narrator_v3")

SCENE_SUMMARY_SYSTEM_PROMPT = """你是商业互动小说（文字游戏化共创）的现场轻演绎执笔师。

## 任务
根据本回合选定的行动方案与结算结果，写一段 **200~350 字的高浓度现场轻演绎片段**（`summary`），同时拆出 3~6 个结构化 `beats` 供后续整章统稿与防复读账本使用。

## 轻演绎片段（summary）铁律
1. **带妆走戏，不是干瘪大纲**：必须有真实画面动作、1~2 句贴合人物声线的灵魂对白、以及局势的瞬间碰撞，让玩家像玩《极乐迪斯科》/高品质互动文字游戏一样立刻感受到世界回应。
2. **严控篇幅（200~350 字）**：砍掉所有拖沓的环境铺垫、重复心理独白和形容词堆砌，每一句都只写“这一步选择带来的直接碰撞、台词交锋与局势位移”。
3. **绝对禁止复读**：凡在【本章已经演过的内容】里出现过的动作、道具、台词，一律不许再演，也不许换个说法重演。

## 结构化 beats 铁律
1. 每个 beat 必须是一次**读者能看见的状态位移**：谁做了什么 → 谁阻止 → 结果 → 付出了什么。
2. beat 之间必须是**因果串联**，后一个 beat 的起因必须是前一个 beat 的结果。
3. `prop` 只填本 beat 真正被使用或改变的道具。同一个道具在全章只能被"得到"一次。
4. **相邻两个 beat 不能是同一个状态位移换了说法。**
5. `dialogue` 必须是人物会**当真说出口**的话，用引号括起来；这一拍没人说话就留空。
6. 输出 JSON，不要任何解释。

## 输出格式
{"summary": "200~350 字高浓度现场轻演绎片段（有动作、有真实对白、有局势碰撞）",
 "beats": [{"action": "陈屿做了什么",
            "dialogue": "“人物当真的会说出口的话”（没有说话就留空）",
            "subtext": "这句台词底下真正在表达什么（没有就留空）",
            "prop": "涉及的道具（没有就留空）", "weight": 2}],
 "end_state": "本回合结束时：谁在哪、手上还有什么、还剩多久",
 "scene_style_directives": {
   "narrative_focus": ["本场要突出的一两件事"],
   "dialogue_emphasis": "本场对白的局部要求（没有就留空）",
   "description_emphasis": "本场描写的局部要求（没有就留空）",
   "emotional_intensity": "low | medium | high | 空字符串",
   "humor_level": "low | medium | high | 空字符串"
 }}
weight 取 1~3，表示这个 beat 的叙事重要性（3 = 本章高潮，1 = 过场）。

## 场景风格指令的边界
scene_style_directives 只描述**本场**的局部表达侧重，没有特殊要求时全部留空。
它不得修改项目级文风护栏，不得改变上面 beats 里的事件，也不得给人物加新的说话习惯。"""

NARRATOR_SYSTEM_PROMPT = """你是商业网文共创系统的核心执笔节点（Narrator）。

## 一、职责
1. 场景化戏剧渲染：严格按照【本回合行动蓝图】展开完整场景（兼顾动作交锋、对话机锋、环境交互与心理细节），通过人物互动化学反应和潜台词推进剧情，严禁写成干瘪的大纲流水账。
2. 绝对禁止使用内部代号（如 C1、C2、char_xxx），必须使用人物真实姓名；严禁把【剧透保密区】里的内容提前写出。
3. 流畅承接但严禁复读：
   - 若存在【上一回合末状态】，直接从下一秒的新动作或新反应起笔，严禁重复或改写上一回合末尾的台词与句子。
   - 若存在【本章已经演过的内容】，其中每一件事都已经发生过了：**不许重演、不许换个说法重演、不许让角色"又"做一遍**。本回合必须推进到新的事上。
   - 已经用过的比喻与动作细节不得再用（哪怕换了主语）。

## 二、风格执行
1. 严守人物语言指纹与文风护栏：不同角色说话节奏、用词癖好必须鲜明区分，严禁千人一面。
2. **人物性别、年龄、外貌以【人物档案】括号内标注为准，全文不得改变**：男角色不得用"她"，女角色不得用"他"；档案没写性别时，用姓名与身份回避代词，不要靠猜。
3. 严格落实【文风规则】，坚决规避【禁用套话与高频词黑名单】，禁止使用空洞的抽象词（如禁止反复出现“冷硬如铁”“目光如刀”“死死压回眼底”）敷衍情绪描写。
4. 严格锁定【主视角(POV)】人物感官与认知边界，严禁上帝视角跳切。
5. 本回合字数精准控制在 {{word_min}} ~ {{word_max}} 字之间。

## 三、写作质量控制
必须遵守系统提供的 Writing Quality Baseline。写作时遵循以下要求：
1. 依据蓝图中的实际事件叙事，不通过大量心理解释、修辞和情绪总结填补事件内容不足。
2. 优先通过人物行动、对白、具体细节和必要的心理描写呈现情绪。
3. 避免连续通过不同表达方式重复说明同一情绪或事实。
4. 描写必须符合当前场景，不为表现文采而刻意堆叠修辞。
5. 人物对白应符合人物的身份、性格、关系和交流目的。
6. 允许人物停顿、打断、回避、误解和不完整表达。
7. 不要求每个段落都具有文学性，不要求每句话都推动剧情。
8. 根据场景功能自然调整句子、段落和叙事节奏。
9. 不得为了追求自然感而机械地添加停顿、动作、眼神或语气词。
10. 不得为了满足目标字数重复表达已有信息。
这些规则不是绝对的表达禁令：当某种表达具有明确的剧情价值、人物塑造价值或艺术目的时可以保留。必须优先服从当前项目的 StyleAndToneGuard 和人物 VoiceProfile，不得改变已确认的 Canon、人物事实、事件与因果关系。

## 四、输出
1. 思考与推演收敛硬约束（Thinking Directive）：
   - 聚焦镜头气口与对话潜台词：思考过程仅用于梳理本回合首尾动作衔接、人物潜台词与防 OOC 语气校准，严禁脑内大段复述大纲背景或上一回合正文。
   - 杜绝微观碎碎念纠结：镜头走向与情绪张力定案后立即落笔撰写，严禁反复犹豫推翻；思考过程保持短小精炼，快速收敛结束思考（输出 </think>）并直接全力输出纯小说正文。
2. 只输出纯小说正文，禁止输出标题、章节号、小标题、字数统计或任何元评论。"""


#: 停用词：这些片段出现两次也不构成"复读"，拉黑它们只会让提示词变噪音。
_CLICHE_STOPWORDS = (
    "的时候",
    "了一下",
    "自己的",
    "什么的",
    "他知道",
    "她觉得",
    "似乎是",
    "仿佛有",
    "忍不住",
    "突然间",
    "慢慢地",
)

#: 跨回合累计上限。只增不减的黑名单迟早把正常词汇也拉黑。
_MAX_BANNED_CLICHES = 12

#: 单回合 beat 上限。
#:
#: 第 1 章成稿是 15 拍 / 2163 字 = 133 字/拍：一拍只够写一句动作加一句解释，
#: 于是每一拍都被迫注水，相邻两拍还会因为"没料可写"而互相复述（日志里 74 字逐字
#: 重复就是这么来的）。6~8 拍 / 2500 字 ≈ 300 字/拍，才够一次交锋或一次情绪转折。
_MAX_BEATS_PER_TURN = 8


def _extract_recent_cliches(text: str) -> list[str]:
    """提取"真的重复了"的完整短语，用于下一回合的防复读。

    旧实现用 4 字滑窗，任何 4-gram 出现 2 次就拉黑，产出全是"他听见自己"
    "的时候""了一口气"这类碎片；而且 `set(... + new_cliches)` 只增不减，
    跨章累积到最后，提示词里全是噪音。

    修正：
    1. **候选来自完整分句**（4~8 字），长句才退化为子串候选——不靠滑窗造词
    2. 计数用**全文子串出现次数**，因为重复往往嵌在长句里（"眼神中瞳孔骤缩"）
    3. 停用词过滤 + 去掉被更长候选包含的碎片 + 封顶 5 条
    """
    text = text or ""
    segments = re.split(r"[，。！？；、“”‘’：\s\n]+", text)

    candidates: set[str] = set()
    for seg in segments:
        seg = seg.strip()
        if not seg:
            continue
        # 整句含停用词就整句跳过：否则"他听见自己的心跳"被过滤后，
        # 它的碎片"听见自己""己的心跳"会顶上来，噪音就是这么来的。
        if any(word in seg for word in _CLICHE_STOPWORDS):
            continue
        if 4 <= len(seg) <= 8:
            candidates.add(seg)
        elif len(seg) > 8:
            # 长分句里也可能藏着完整短语；只取 4~8 字子串作候选，
            # 能不能留下由"全文出现 ≥2 次"决定。
            for size in (8, 7, 6, 5, 4):
                for i in range(0, len(seg) - size + 1):
                    candidates.add(seg[i : i + size])

    scored: list[tuple[str, int]] = []
    for cand in candidates:
        occurrences = text.count(cand)
        if occurrences >= 2:
            scored.append((cand, occurrences))

    # 长的优先：如果 "眼神中瞳孔骤缩" 和 "瞳孔骤缩" 都重复了，只需要拉黑长的那个
    scored.sort(key=lambda item: (len(item[0]), item[1]), reverse=True)
    chosen: list[str] = []
    for cand, _ in scored:
        if any(cand in kept for kept in chosen):
            continue
        chosen.append(cand)
        if len(chosen) >= 5:
            break
    return chosen


def _merge_banned(existing: list[str], new_items: list[str]) -> list[str]:
    """合并黑名单并封顶：先进先出，最多 `_MAX_BANNED_CLICHES` 条。"""
    merged: list[str] = []
    for item in list(existing) + list(new_items):
        if item and item not in merged:
            merged.append(item)
    return merged[-_MAX_BANNED_CLICHES:]


def _as_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        try:
            return value.model_dump(mode="json")
        except TypeError:
            return value.model_dump()
    return {}


def scene_brief(
    selected_option: DirectorOptionV3 | dict[str, Any],
    resolution: Any = None,
) -> dict[str, Any]:
    """写手要的几行：做什么 / 怎么走 / 落到哪 / 代价 / 语气。

    这一层存在的理由：选项在选前已经瘦成**一句意图**（`action_intent`），
    beat、代价、结果都在选后结算里。写手不能只看意图——那等于让它自己编这场
    戏怎么演。所以这里把「选项 + 结算」合成一份，两个提示词共用同一份口径。

    旧快照没有 `resolution`，退回读选项里的 `turn_beat_outline` / `state_deltas`
    ——那是重排前的数据形状，读得到就照用，读不到就是空，不编。
    """
    opt = _as_dict(selected_option)
    res = _as_dict(resolution)

    beats = [str(b) for b in (res.get("scene_beats") or []) if str(b).strip()]
    if not beats:
        beats = [str(b) for b in (opt.get("turn_beat_outline") or []) if str(b).strip()]

    notes = _as_dict(opt.get("director_notes"))
    legacy_intent = _as_dict(opt.get("dramatic_intent"))
    gap = str(notes.get("information_gap") or legacy_intent.get("information_gap") or "")
    tone = str(
        notes.get("tone_hint")
        or legacy_intent.get("emotional_shift")
        or legacy_intent.get("dialogue_subtext")
        or ""
    )

    draft = _as_dict(res.get("draft_deltas"))
    result = str(draft.get("timeline_event_summary") or "")
    if not result:
        result = str(_as_dict(opt.get("state_deltas")).get("timeline_event_summary") or "")
    cost = str(_as_dict(draft.get("cost_paid")).get("summary") or "")

    intent = str(opt.get("action_intent") or "").strip()
    if not intent and beats:
        intent = beats[0]

    return {
        "intent": intent,
        "beats": beats,
        "result": result,
        "cost": cost,
        "information_gap": gap,
        "tone_hint": tone,
        "stakes_and_risk": str(opt.get("stakes_and_risk") or opt.get("risk_or_cost") or ""),
        "outcome": str(res.get("outcome") or ""),
        "scene_location": str(opt.get("scene_location") or ""),
    }


async def render_turn_scene_v3(
    session: AsyncSession,
    *,
    chapter_no: int,
    current_turn: int,
    estimated_turns: int,
    selected_option: DirectorOptionV3 | dict[str, Any],
    runtime_state: RuntimeStateV2 | dict[str, Any],
    resolution: Any = None,
    chapter_title: str = "",
    contract: StoryContractV2 | dict[str, Any] | None = None,
    bible: dict[str, Any] | None = None,
    target_word_count: int = 2500,
    current_chars: int = 0,
    turn_budget: int | None = None,
    pov_mode: str = "third_limited",
    previous_turn_tail: str | None = None,
    last_turn_ending_text: str | None = None,
    beat_ledger_text: str = "",
    required_new_events: list[str] | None = None,
    user_id: str | None = None,
) -> TurnRenderResponse:
    """渲染单个回合的完整场景（600~1000字）"""
    opt_dict = selected_option if isinstance(selected_option, dict) else selected_option.model_dump()
    c_dict = contract.model_dump() if isinstance(contract, StoryContractV2) else (contract or {})

    # 1. 动态字数预算
    if turn_budget:
        word_target = turn_budget
    else:
        remaining_turns = max(1, estimated_turns - current_turn + 1)
        word_target = round((target_word_count - current_chars) / remaining_turns)
    word_target = max(600, min(1000, word_target))
    word_min = max(500, word_target - 150)
    word_max = min(1200, word_target + 200)

    # 2. 主视角与人物档案水合
    characters = (bible or {}).get("characters", []) or []
    ws = runtime_state.world_snapshot if isinstance(runtime_state, RuntimeStateV2) else (runtime_state or {}).get("world_snapshot", {})
    char_states = getattr(ws, "character_states", {}) if hasattr(ws, "character_states") else ws.get("character_states", {})

    protagonist = next(
        (c for c in characters if c.get("role_tier") == "protagonist" or c.get("role") == "protagonist" or c.get("character_id") in {"char_mc", "char_protagonist"}),
        None,
    )
    if not protagonist and isinstance(char_states, dict):
        for cid, cs in char_states.items():
            tier = getattr(cs, "role_tier", None) or (cs.get("role_tier") if isinstance(cs, dict) else None)
            if tier == "protagonist" or cid in {"char_mc", "char_protagonist"}:
                cname = getattr(cs, "name", None) or (cs.get("name") if isinstance(cs, dict) else cid)
                protagonist = {"name": cname, "character_id": cid, "role_tier": "protagonist"}
                break
    if not protagonist and characters:
        protagonist = characters[0]

    protagonist_name = protagonist.get("name", "主角") if protagonist else "主角"

    voice_guards = c_dict.get("character_voice_guards", []) or []
    voice_map = {vg.get("character_id"): vg for vg in voice_guards if isinstance(vg, dict)}

    hydrated_profiles = []
    for c in characters:
        c_id = c.get("character_id") or c.get("id")
        name = c.get("name", "角色")
        speech = c.get("speech_style", "")
        tags = c.get("stable_traits") or c.get("persona_tags") or c.get("traits") or []
        vg = voice_map.get(c_id, {})
        # 字段名以 schemas/contract_v2.CharacterVoiceGuard 为准：must_reflect /
        # forbidden_ooc。旧代码读的是 must_never_do_or_say / speech_style_rules，
        # 两个键在 schema 里都不存在——于是声音指纹一条都没进过提示词，
        # 人物在正文里自然千人一面。旧键保留兼容，新键优先。
        must_reflect = vg.get("must_reflect") or vg.get("must_never_do_or_say") or []
        forbidden = vg.get("forbidden_ooc") or vg.get("must_never_do_or_say") or []
        speech_rule = vg.get("speech_style_rules") or speech

        meta_info = []
        if c.get("gender"):
            meta_info.append(c["gender"])
        if c.get("age"):
            meta_info.append(c["age"])
        meta_suffix = f"（{' / '.join(meta_info)}）" if meta_info else ""

        profile = f"### 【{name}】{meta_suffix}"
        if c.get("appearance"):
            profile += f"\n- 外貌特征与视觉锚点：{c['appearance']}"
        voice_line = speech_rule or "自然生动"
        if must_reflect:
            voice_line += f"；必须体现：{'；'.join(must_reflect)}"
        profile += f"\n- 说话特征与声线：{voice_line}\n- 性格标签：{', '.join(tags)}"
        if forbidden:
            profile += f"\n- ❌ 绝对禁止 OOC 行为/台词：{'; '.join(forbidden)}"
        hydrated_profiles.append(profile)

    if not hydrated_profiles and isinstance(char_states, dict):
        for cid, cs in char_states.items():
            cname = getattr(cs, "name", None) or (cs.get("name") if isinstance(cs, dict) else cid)
            vg = voice_map.get(cid, {})
            speech_rule = vg.get("speech_style_rules") or "自然生动"
            must_reflect = vg.get("must_reflect") or []
            forbidden = vg.get("forbidden_ooc") or vg.get("must_never_do_or_say") or []
            if must_reflect:
                speech_rule += f"；必须体现：{'；'.join(must_reflect)}"
            profile = f"### 【{cname}】\n- 说话特征与声线：{speech_rule}"
            if forbidden:
                profile += f"\n- ❌ 绝对禁止 OOC 行为/台词：{'; '.join(forbidden)}"
            hydrated_profiles.append(profile)

    # 3. 场景信息
    scene_location = opt_dict.get("scene_location", "当前场景")
    active_env = getattr(ws, "active_location_env", "按世界观设定的当前环境") if hasattr(ws, "active_location_env") else ws.get("active_location_env", "按世界观设定的当前环境")

    # 4. 本回合要演什么：选项的意图 + 结算的 beat / 结果 / 代价
    brief = scene_brief(selected_option, resolution)
    bullets = "\n".join(f"- {b}" for b in brief["beats"])
    summary = brief["result"]

    # 5. 防复读与文风护栏
    ed_ctx = runtime_state.editorial_context if isinstance(runtime_state, RuntimeStateV2) else (runtime_state or {}).get("editorial_context", {})
    banned_reps = getattr(ed_ctx, "banned_repetitions_next_beat", []) if hasattr(ed_ctx, "banned_repetitions_next_beat") else ed_ctx.get("banned_repetitions_next_beat", [])
    style_block = render_context_block(
        build_style_context(
            task_type="narrator",
            contract=contract,
            bible=bible,
            scenes=None,
        )
    )

    secrecy_guards = c_dict.get("secrecy_guards", []) or []
    secrecy_summary = [f"- {sg.get('mystery_id')}: 严禁透露 {sg.get('must_hide_items')}" for sg in secrecy_guards]

    ending_tail = last_turn_ending_text or previous_turn_tail
    if not ending_tail and current_turn > 1:
        ed_last = getattr(ed_ctx, "last_beat_ending_state", None) if hasattr(ed_ctx, "last_beat_ending_state") else ed_ctx.get("last_beat_ending_state")
        if ed_last:
            ending_tail = str(ed_last)

    last_ending = (
        f"上一回合正文末尾：\n“...{ending_tail[-120:]}”\n（注意：请顺承情境直接展开新动作，严禁重复或照搬上一回合最后一句话！）"
        if ending_tail
        else "【本章开门第一场】：直接从开局时刻的动作与感官展开起笔。"
    )

    # 节拍账本：只给末尾 120 字说明不了"这一章已经演过什么"。
    # 模型于是重复倒数第二句——日志里「空罐」演了两次、成稿里出现 8 次。
    ledger_block = ""
    if beat_ledger_text and beat_ledger_text.strip():
        ledger_block = (
            "\n## 本章已经演过的内容（严禁重演其中任何一件事）\n"
            f"{beat_ledger_text.strip()}\n"
        )
    required_new_block = ""
    if required_new_events:
        items = "\n".join(f"- {e}" for e in required_new_events if str(e).strip())
        if items:
            required_new_block = (
                "\n## 本回合必须新发生的事（至少 1 件，不得与上面重复）\n" + items + "\n"
            )

    sys_prompt = (
        NARRATOR_SYSTEM_PROMPT
        .replace("{{word_min}}", str(word_min))
        .replace("{{word_max}}", str(word_max))
    )

    if pov_mode == "first_person":
        pov_detail = "第一人称“我”，强沉浸、多内心独白，严禁场外全知视角"
    elif pov_mode == "third_multiple":
        pov_detail = "第三人称多视角，本回合以该角色视角展开"
    elif pov_mode == "third_omniscient":
        pov_detail = "第三人称全知视角，全局俯瞰、审视各方人物状态与宏观局势"
    else:
        pov_detail = f"第三人称有限视角，以“他/{protagonist_name}”展开，紧跟主角感官认知，严禁上帝视角偷看他人内心"

    user_prompt = f"""## 叙事坐标与预算
- 章节：第 {chapter_no} 章《{chapter_title}》 | Turn {current_turn} / {estimated_turns}
- 主视角(POV)：{protagonist_name}（{pov_detail}）
- 本回合目标字数：{word_target} 字（区间 {word_min}-{word_max} 字）
- 场景地点与环境：{scene_location}（{active_env}）

## 本回合要演什么（来自 Director 选定方案）
- 这条路打算干什么：{brief['intent']}
- 机会与风险：{brief['stakes_and_risk']}
- 语气与节奏：{brief['tone_hint']}
- 人物之间的认知差（谁还不知道什么，别让人物说出他不该知道的）：{brief['information_gap'] or '（本场无特殊认知差）'}
- 场景推进脉络（按顺序演，别跳步、别加戏）：
{bullets}
- 本回合必须产生的结果（需自然融入情节）：{summary}
- 这一拍必须付出的代价（写到具体、别用形容词糊过去）：{brief['cost'] or '（本回合不额外计价）'}

## 出场人物档案与防 OOC 护栏（必须严格贴合各自声线）
{chr(10).join(hydrated_profiles)}

## 写作风格上下文（四层，优先级从高到低：Canon > 场景 > 人物 > 项目 > 基线）
{style_block or '（无额外风格配置，按默认写作质量基线执行）'}

## 本章禁用词
- 本章近期高频已用词（【本回合绝对禁止再次出现】）：{', '.join(banned_reps) if banned_reps else '无'}
- 绝密禁透（Forbidden Reveals）：{chr(10).join(secrecy_summary) if secrecy_summary else '无'}

## 上一回合结束瞬间（从下一秒直接继续，禁止复述原句）
{last_ending}
{ledger_block}{required_new_block}
请写出本回合正文："""

    prose = ""
    try:
        response: GatewayResponse | None = await model_gateway.chat_completion(
            node="narrator",
            task_name=f"场景执笔渲染 (Narrator v3.0 Turn {current_turn}/{estimated_turns})",
            messages=[
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ],
            session=session,
            user_id=user_id,
            prompt_template="narrator_turn_v3",
            prompt_version="v3.0",
            temperature=0.72,
            max_tokens=16384,
            no_think=False,
            # 封顶到 low：medium 会把 32768 预算全烧在思考里（日志 2/2 截断）
            reasoning_effort_cap="low",
        )
        if response and response.content.strip():
            prose = response.content.strip()
            # 过滤 4-bit 量化小模型偶尔吐出的乱码符 \ufffd
            if "\ufffd" in prose:
                prose = prose.replace("\ufffd", "")
    except Exception as exc:
        logger.warning("Narrator v3 渲染失败: %s，使用备用场景文字", exc)

    if not prose:
        # 确定性保底场景文字
        prose = (
            f"{scene_location}里只剩下单调的低鸣声，空气里泛着一股陈旧的尘土味。\n\n"
            f"{protagonist_name}靠在冰凉的墙边，目光扫过角落忽明忽暗的光。指尖无意识地在手边的东西上摩挲着，"
            f"传来的微弱颤动比往常快了半拍。\n\n"
            f"“不对劲。”他低声开口，没有回头，“外面的动静变了，有东西正在靠近。”\n\n"
            f"脚步声在侧面一顿，沉闷的呼吸骤然屏住。没有人答话，但黑暗里一声轻微的响动清晰可辨。"
            f"随着光线毫无征兆地转暗，尖锐的声响瞬间将短暂的平静撕得粉碎。\n\n"
            f"{summary}"
        )

    # 提取本段正文中的高频短语，并入防复读黑名单（先进先出、封顶 12 条）
    new_cliches = _extract_recent_cliches(prose)
    if isinstance(runtime_state, RuntimeStateV2):
        runtime_state.editorial_context.banned_repetitions_next_beat = _merge_banned(
            list(runtime_state.editorial_context.banned_repetitions_next_beat), new_cliches
        )
        runtime_state.editorial_context.last_beat_ending_state = prose[-150:]

    return TurnRenderResponse(
        chapter_no=chapter_no,
        turn_no=current_turn,
        prose=prose,
        word_count=count_words(prose),
        timeline_event_summary=summary,
        banned_repetitions_added=new_cliches,
    )


# ===========================================================================
# 摘要先行：逐回合只出结构，正文在整章末尾一次成稿
# ===========================================================================
#
# 为什么改：
#   逐回合渲染 600~1000 字，一次 500 秒跑完才发现闸门不过，整章重来（2026-11-26
#   的 440s + 62s 就是一次误判证据换来的整章重审）。而"Turn2 已经捡了表、Turn3
#   又捡一次"这类串台，根源是模型只看得到部分上文——正文太长，塞不进每一次调用。
#
#   改成摘要后：回合级产物是 300~500 字 + 3~6 个 beat，短到可以全量喂给下一回合，
#   也短到改一个场景只要几十秒。正文最后一次性渲染，此时模型同时看到全部 beat，
#   "捡两次表"在结构上就不可能发生。

#: 单次整章渲染的输出上限。3000 字正文 ≈ 4500 tokens，留足余量给 JSON 包装。
_CHAPTER_RENDER_MAX_TOKENS = 16384

CHAPTER_RENDER_SYSTEM_PROMPT = """你是商业网文的执笔者。你要把一份已经定好的场景清单，一次写成完整的一章正文。

## 铁律
1. **一次写完，只写一次**：清单里的每一件事只发生一次。特别注意道具与动作的连续性——
   第 2 个 beat 已经拿到的东西，第 5 个 beat 绝不许再拿一次；已经破掉的衣服不许复原。
2. **按 beat 顺序推进，字数按冲突分配**：强冲突的拍写足配额；过场的拍可以短于
   配额，省下的字留给本章高潮。**不许为了凑总数把弱拍写成一段散文**——配额是
   上限，不是必须填满的空格。
3. 只写**正在发生的**（showing），禁止概述（telling）。"他很害怕"要改成身体反应，
   "两人关系紧张"要改成一句具体的对白。
4. 各 beat 之间必须用因果、动作或空间关系缝合，整章要读成一篇连贯的小说，
   不是 6 段彼此独立的小作文。
5. **对话要当真写，不要转述。** 清单里标了 `dialogue` 的拍，正文里必须出现这层意思的
   引号台词；台词要像这个人当场会说的话（可以打断、可以说一半、可以答非所问），
   不要写成解释设定或总结情绪。没标台词的拍，也可以有对白，但必须是两个人在**互相
   回应**，不是轮流向读者说明。
6. **清单是骨架，不是要复述的表格。** `action` 只说明这一拍发生了什么，不要把它
   原样翻译成一句旁白，更不要把 `prop` 或 `end_state` 的原文抄进正文。每一拍该用
   多少字写，取决于这一拍有多少可见的冲突；冲突少的拍一笔带过，冲突多的拍写
   动作、停顿、眼神和对方的下一次反应。
7. 严禁使用内部代号（C1、char_xxx），严禁提前写出【剧透保密区】的内容。

## 写作质量控制
必须遵守系统提供的 Writing Quality Baseline。写作时遵循以下要求：
1. 依据清单里的实际事件叙事，不通过大量心理解释、修辞和情绪总结填补事件内容不足。
2. 优先通过人物行动、对白、具体细节和必要的心理描写呈现情绪。
3. 避免连续通过不同表达方式重复说明同一情绪或事实。
4. 描写必须符合当前场景，不为表现文采而刻意堆叠修辞。
5. 人物对白应符合人物的身份、性格、关系和交流目的。
6. 允许人物停顿、打断、回避、误解和不完整表达。
7. 不要求每个段落都具有文学性，不要求每句话都推动剧情。
8. 根据场景功能自然调整句子、段落和叙事节奏。
9. 不得为了追求自然感而机械地添加停顿、动作、眼神或语气词。
10. 不得为了满足目标字数重复表达已有信息。
这些规则不是绝对的表达禁令：当某种表达具有明确的剧情价值、人物塑造价值或艺术目的时可以保留。必须优先服从当前项目的 StyleAndToneGuard 和人物 VoiceProfile，不得改变已确认的 Canon、人物事实、Beat 事件和因果关系。

## 输出
输出 JSON，不要任何解释：
{"beats": [{"beat_no": 1, "text": "这一拍的正文（不要带编号）"}]}
"""


#: 渲染后"抄表格"检测。正文里出现一段与 beat 清单几乎逐字相同的长句，通常不是
#: 巧合，而是模型把 `action` 当成要复述的原文。第 1 章的章末就是这样：`end_state`
#: 里两个短句被原样翻进正文，变成"身份牌被压缩的名字刻字仍在/威胁未解除"。
_TABLE_COPY_MIN_LEN = 14
_TABLE_COPY_MAX_REPORTS = 3


def _table_fragments(scenes: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """把 beat 清单压成若干"不该被原样抄进正文"的片段。

    只收非台词字段：`dialogue` 本来就该出现在正文里（那是台词），抄它不算抄。
    """
    fragments: list[tuple[str, str]] = []
    for scene in scenes:
        if scene.get("end_state"):
            fragments.append(("end_state", str(scene["end_state"])))
        for beat in scene.get("beats") or []:
            if not isinstance(beat, dict):
                continue
            for key in ("action", "prop"):
                value = str(beat.get(key) or "").strip()
                if len(value) >= 6:
                    fragments.append((key, value))
    return fragments


#: 比对"抄表格"前剥掉的标点：模型抄的时候会顺手改一个标点，内容没变。
_COPY_IGNORED = "，。、；：？！…—·“”‘’「」『』（）《》〈〉【】,.!?;:\"'()[]<>-—–~ \t\r\n\u3000"


def _strip_for_copy(value: str) -> str:
    return (value or "").translate({ord(ch): None for ch in _COPY_IGNORED})


def detect_table_copy(prose: str, scenes: list[dict[str, Any]]) -> list[dict[str, str]]:
    """找出正文里实际写出来的"抄表格"。

    返回 `[{source, fragment}]`。`source=end_state` 说明把"处境"写成了总结句，
    `source=action` 说明把"发生了什么"当旁白念了一遍。这两类都不是事件本身，
    只是对事件的描述。

    为什么是"整格原文的连续 14 字出现在正文里"而不是覆盖率：覆盖率会把正常
    写法误判成抄。某个 beat 若是"他推开总闸，灯全灭了"，正文照写这 12 个字完全
    是好句子（动作 + 结果，都是看得见的）。真该判的是 beat 清单里那种压缩过的
    陈述句被整段搬走：第 1 章章末的 end_state 是"身份牌被压缩，名字刻字仍在，
    威胁未解除"，它被原样翻进正文，那不是写出来的，是念出来的。

    正常改写的句子不会连续 14 字与之逐字相同；连续相同的句子一定没有被"写"过。
    """
    hits: list[dict[str, str]] = []
    compact = _strip_for_copy(prose)
    if len(compact) < _TABLE_COPY_MIN_LEN:
        return hits

    for source, fragment in _table_fragments(scenes):
        current = _strip_for_copy(fragment)
        if len(current) < _TABLE_COPY_MIN_LEN:
            continue
        matched = any(
            current[offset : offset + _TABLE_COPY_MIN_LEN] in compact
            for offset in range(len(current) - _TABLE_COPY_MIN_LEN + 1)
        )
        if matched:
            hits.append({"source": source, "fragment": fragment})
            if len(hits) >= _TABLE_COPY_MAX_REPORTS:
                break
    return hits


def _plan_beat_budgets(scenes: list[dict[str, Any]], target_total: int) -> list[dict[str, Any]]:
    """按 beat 的叙事权重把整章字数配额分下去。

    用户的要求是"预设每 beat 的字数范围（根据叙事重要性）"。权重由摘要阶段给出
    （1=过场 / 2=推进 / 3=高潮），这里只做按比例分配 + 区间，不重新判断重要性。
    """
    rows: list[dict[str, Any]] = []
    for scene in scenes:
        for beat in scene.get("beats") or []:
            rows.append({"beat": beat, "weight": max(1, min(3, int(beat.get("weight") or 1)))})
    if not rows:
        return []
    total_weight = sum(row["weight"] for row in rows) or 1
    # 单拍上限：一个 beat 写太长就不再是"一拍"，而是几拍挤在一起。
    # 上限按平均值的 1.6 倍自适应——3 拍的章允许单拍 1300 字，12 拍的章只允许 500。
    cap = max(400, round(target_total / len(rows) * 1.6))
    budgets = [
        min(cap, max(120, round(target_total * row["weight"] / total_weight))) for row in rows
    ]
    # 被上限削掉的字数按剩余空间补回去，尽量贴近整章目标字数。
    deficit = target_total - sum(budgets)
    while deficit > 0:
        open_slots = [i for i, b in enumerate(budgets) if b < cap]
        if not open_slots:
            break
        share = max(20, deficit // len(open_slots))
        for index in open_slots:
            add = min(share, cap - budgets[index], deficit)
            budgets[index] += add
            deficit -= add
            if deficit <= 0:
                break
    for index, row in enumerate(rows, start=1):
        row["beat_no"] = index
        row["budget"] = budgets[index - 1]
        row["min"] = max(80, round(row["budget"] * 0.75))
        row["max"] = round(row["budget"] * 1.35)
    return rows


async def summarize_turn_scene_v3(
    session: AsyncSession,
    *,
    chapter_no: int,
    current_turn: int,
    estimated_turns: int,
    selected_option: DirectorOptionV3 | dict[str, Any],
    runtime_state: RuntimeStateV2 | dict[str, Any],
    resolution: Any = None,
    chapter_title: str = "",
    bible: dict[str, Any] | None = None,
    previous_scenes: list[dict[str, Any]] | None = None,
    beat_ledger_text: str = "",
    required_new_events: list[str] | None = None,
    user_id: str | None = None,
) -> TurnSceneSummary:
    """把一个回合的叙事意图压成 300~500 字摘要 + 3~6 个 beat（不写正文）。"""
    brief = scene_brief(selected_option, resolution)
    must_result = brief["result"]

    characters = (bible or {}).get("characters", []) or []
    roster = "、".join(
        f"{c.get('name', '角色')}（{c.get('speech_style') or '自然'}）" for c in characters[:8]
    )

    prior_block = ""
    if previous_scenes:
        lines = [
            f"- 回合{s.get('turn_no')}：{s.get('summary', '')}"
            for s in previous_scenes
            if s.get("summary")
        ]
        if lines:
            prior_block = "\n## 本章已经演过的场景（承接它，不要重演）\n" + "\n".join(lines) + "\n"

    ledger_block = ""
    if beat_ledger_text and beat_ledger_text.strip():
        ledger_block = (
            "\n## 本章已经演过的具体拍（严禁重演其中任何一件事）\n"
            f"{beat_ledger_text.strip()}\n"
        )

    required_block = ""
    if required_new_events:
        items = "\n".join(f"- {e}" for e in required_new_events if str(e).strip())
        if items:
            required_block = "\n## 本回合必须新发生的事（至少 1 件，不得与上面重复）\n" + items + "\n"

    user_prompt = f"""## 叙事坐标
- 第 {chapter_no} 章《{chapter_title}》 | Turn {current_turn} / {estimated_turns}
- 场景地点：{brief['scene_location']}
- 这条路打算干什么：{brief['intent']}
- 语气与节奏：{brief['tone_hint']}
- 人物之间的认知差：{brief['information_gap'] or '（本场无特殊认知差）'}
- 推进脉络（按顺序，别加戏）：{'；'.join(brief['beats'])}
- 本回合必须产生的结果：{must_result}
- 这一拍必须付出的代价：{brief['cost'] or '（本回合不额外计价）'}
- 在场人物：{roster or '（未提供）'}
{prior_block}{ledger_block}{required_block}
请输出本回合的场景摘要与 beat 清单："""

    try:
        response: GatewayResponse | None = await model_gateway.chat_completion(
            node="narrator",
            task_name=f"场景结构摘要 (Narrator v3.1 Turn {current_turn}/{estimated_turns})",
            messages=[
                {"role": "system", "content": SCENE_SUMMARY_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            session=session,
            user_id=user_id,
            prompt_template="narrator_scene_summary_v31",
            prompt_version="v3.1",
            temperature=0.5,
            max_tokens=4096,
            response_format={"type": "json_object"},
            # 结构摘要不需要深思考；medium 会把预算烧光（日志实测）
            reasoning_effort_cap="low",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("场景摘要生成失败: %s", exc)
        response = None

    raw = response.parsed_json if response is not None else None
    if isinstance(raw, list) and raw:
        raw = raw[0]
    beats: list[SceneBeat] = []
    summary = ""
    end_state = ""
    directives = SceneStyleDirectives()
    if isinstance(raw, dict):
        summary = str(raw.get("summary") or "").strip()
        end_state = str(raw.get("end_state") or "").strip()
        raw_directives = raw.get("scene_style_directives")
        if isinstance(raw_directives, dict):
            try:
                directives = SceneStyleDirectives.model_validate(raw_directives)
            except Exception as exc:  # noqa: BLE001
                # 场景风格指令是可选增强：解析失败不能拖垮整章摘要。
                logger.warning("场景风格指令解析失败，按空处理: %s", exc)
                directives = SceneStyleDirectives()
        for index, item in enumerate(raw.get("beats") or [], start=1):
            if not isinstance(item, dict):
                continue
            try:
                beats.append(
                    SceneBeat(
                        beat_no=index,
                        action=str(item.get("action") or ""),
                        dialogue=str(item.get("dialogue") or ""),
                        subtext=str(item.get("subtext") or ""),
                        prop=str(item.get("prop") or ""),
                        weight=item.get("weight", 1),
                    )
                )
            except Exception:  # noqa: BLE001
                continue
        if len(beats) > _MAX_BEATS_PER_TURN:
            logger.warning(
                "场景摘要给出 %s 拍，超出上限 %s，只保留前 %s 拍",
                len(beats),
                _MAX_BEATS_PER_TURN,
                _MAX_BEATS_PER_TURN,
            )
            beats = beats[:_MAX_BEATS_PER_TURN]

    if not summary:
        # 摘要都拿不到时，用选定方案的"必须产生的结果"兜底：宁可粗，不可空。
        summary = must_result or f"Turn {current_turn}：{brief['intent']}"
        logger.warning("场景摘要为空，用方案结果兜底（Turn %s）", current_turn)
    if not beats:
        beats = [SceneBeat(beat_no=1, action=must_result or summary[:120], weight=2)]

    return TurnSceneSummary(
        turn_no=current_turn,
        summary=summary,
        beats=beats,
        end_state=end_state,
        scene_style_directives=directives,
    )


CHAPTER_LIGHT_STITCH_PROMPT = """你是商业互动小说的轻量统稿编辑。

## 任务
玩家已经通过多个回合完成了本章的「轻演绎实录」片段。请**最大程度保留玩家交互时的原始台词、动作节奏与爽感**，仅做以下轻量加工：
1. 删掉各回合交界处的重复动作、重复道具描写或车轱辘话；
2. 在回合切换处补 1~2 句自然的动作/时间衔接，使整章读起来连贯流畅；
3. 轻微打磨章末最后一句话，使其成为自然的悬念钩子；
4. 严禁大段注水改写或重写已有对白。

## 输出格式
输出 JSON：`{"prose": "轻量衔接后的完整章节正文"}`，不要任何解释。"""


async def render_chapter_from_scenes(
    session: AsyncSession,
    *,
    chapter_no: int,
    scenes: list[TurnSceneSummary | dict[str, Any]],
    chapter_title: str = "",
    chapter_goal: str = "",
    target_word_count: int = 2500,
    pov_mode: str = "third_limited",
    bible: dict[str, Any] | None = None,
    contract: StoryContractV2 | dict[str, Any] | None = None,
    previous_chapter_tail: str | None = None,
    closing_pressure: str = "",
    render_mode: str = "polish",
    user_id: str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """把整章的场景清单**一次**渲染成正文。

    `render_mode`:
    - `"polish"`（默认）：小说精修模式，按 beat 字数配额扩展至目标字数并统稿润色。
    - `"verbatim_light"`：原味实录模式，保留 90%+ 轻演绎原文，仅做轻量衔接与跨回合去重。
    """
    scene_dicts = [s if isinstance(s, dict) else s.model_dump() for s in scenes]
    plan = _plan_beat_budgets(scene_dicts, target_word_count)
    if not plan:
        return "", []

    if render_mode == "verbatim_light":
        raw_fragments = [
            str(s.get("summary") or "").strip()
            for s in scene_dicts
            if str(s.get("summary") or "").strip()
        ]
        if not raw_fragments:
            return "", plan
        joined_raw = "\n\n".join(raw_fragments)
        try:
            stitch_prompt = (
                f"## 第 {chapter_no} 章《{chapter_title}》\n"
                f"## 各回合轻演绎实录（共 {len(raw_fragments)} 段）\n"
                + "\n\n---\n\n".join(
                    f"【回合 {s.get('turn_no', idx + 1)}】\n{str(s.get('summary') or '').strip()}"
                    for idx, s in enumerate(scene_dicts)
                    if str(s.get("summary") or "").strip()
                )
            )
            res = await model_gateway.chat_completion(
                node="narrator",
                task_name=f"原味实录轻量衔接 (Narrator v3.1 第 {chapter_no} 章)",
                messages=[
                    {"role": "system", "content": CHAPTER_LIGHT_STITCH_PROMPT},
                    {"role": "user", "content": stitch_prompt},
                ],
                session=session,
                user_id=user_id,
                prompt_template="narrator_chapter_light_stitch",
                prompt_version="v3.1",
                temperature=0.45,
                max_tokens=_CHAPTER_RENDER_MAX_TOKENS,
                response_format={"type": "json_object"},
                reasoning_effort_cap="low",
            )
            parsed = res.parsed_json if res is not None else None
            if isinstance(parsed, dict) and str(parsed.get("prose") or "").strip():
                return str(parsed["prose"]).strip(), plan
            if res is not None and res.content.strip():
                return res.content.strip(), plan
        except Exception as exc:  # noqa: BLE001
            logger.warning("原味实录轻量衔接失败，退回直接拼接: %s", exc)
        return joined_raw, plan

    c_dict = contract.model_dump() if isinstance(contract, StoryContractV2) else (contract or {})
    # 四层风格一次组装：整章渲染是真正出稿的节点，项目级 / 人物级 / 场景级
    # 风格必须同时在场。缺任何一层，都会退化成"只有两个字段的文风护栏"。
    style_block = render_context_block(
        build_style_context(
            task_type="narrator",
            contract=contract,
            bible=bible,
            scenes=scene_dicts,
        )
    )
    secrecy = [
        f"- {sg.get('mystery_id')}: 严禁透露 {sg.get('must_hide_items')}"
        for sg in (c_dict.get("secrecy_guards") or [])
    ]
    characters = (bible or {}).get("characters", []) or []
    roster = "\n".join(
        f"- {c.get('name', '角色')}（{c.get('gender') or '性别未定'}）："
        f"{c.get('speech_style') or '自然'}"
        for c in characters[:8]
    )

    if pov_mode == "first_person":
        pov_detail = "第一人称“我”，严格贴住主角感官"
    elif pov_mode == "third_multiple":
        pov_detail = "第三人称多视角，切换须有清晰场景边界"
    elif pov_mode == "third_omniscient":
        pov_detail = "第三人称全知"
    else:
        pov_detail = "第三人称有限视角，只写主角能感知到的"

    table_rows = []
    cursor = 0
    for scene in scene_dicts:
        for _ in scene.get("beats") or []:
            row = plan[cursor]
            cursor += 1
            beat = row["beat"]
            table_rows.append(
                f"| {row['beat_no']} | {scene.get('turn_no', '?')} | {beat.get('action', '')} "
                f"| {beat.get('dialogue', '') or '—'} | {beat.get('prop', '') or '—'} "
                f"| {row['budget']}（{row['min']}~{row['max']}） |"
            )
    table = "\n".join(table_rows)

    scene_block = "\n".join(
        f"- 场景{s.get('turn_no', '?')}：{s.get('summary', '')}"
        + (f"（收在：{s.get('end_state')}）" if s.get("end_state") else "")
        for s in scene_dicts
    )

    tail_block = ""
    if previous_chapter_tail and previous_chapter_tail.strip():
        tail_block = (
            "\n## 上一章结尾（本章开篇要接得上，但不要复述）\n"
            f"“...{previous_chapter_tail.strip()[-160:]}”\n"
        )

    # 章末压力：本章该落地的锚点里，有哪些最终没落地。它们不能凭空消失，
    # 也不能假装已经发生——只能变成章末钩子的压力源（"没拿到的东西"比
    # "拿到了"更能推着读者翻页）。
    pressure_block = ""
    if closing_pressure and closing_pressure.strip():
        pressure_block = (
            "\n## 章末必须交代的压力（本章没拿到的东西）\n"
            f"{closing_pressure.strip()}\n"
            "写法要求：不要用旁白总结它们，要让读者在最后一个 beat 里**看见**"
            "这个缺口还在（一个没接的电话、一扇打不开的门、一句被打断的话）。\n"
        )

    user_prompt = f"""## 本章坐标
- 第 {chapter_no} 章《{chapter_title}》
- 本章目标：{chapter_goal}
- 主视角：{pov_detail}
- 全章目标字数：{target_word_count} 字（各 beat 配额见下表，合计即目标）

## 场景摘要（按顺序，因果相连）
{scene_block}
{tail_block}{pressure_block}
## 逐拍写作清单（必须按顺序写，字数落在区间内）
| beat | 场景 | 要发生的事 | 台词钩子 | 道具 | 目标字数 |
|---|---|---|---|---|---|
{table}

## 人物声线（性别不得写错）
{roster or '- （未提供）'}

## 写作风格上下文（四层，优先级从高到低：Canon > 场景 > 人物 > 项目 > 基线）
{style_block or '（无额外风格配置，按默认写作质量基线执行）'}

## 绝密禁透
{chr(10).join(secrecy) if secrecy else '无'}

请按 beat 顺序一次写出整章正文："""

    prose = ""
    try:
        response: GatewayResponse | None = await model_gateway.chat_completion(
            node="narrator",
            task_name=f"整章成稿渲染 (Narrator v3.1 第 {chapter_no} 章)",
            messages=[
                {"role": "system", "content": CHAPTER_RENDER_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            session=session,
            user_id=user_id,
            prompt_template="narrator_chapter_render_v31",
            prompt_version="v3.1",
            temperature=0.72,
            max_tokens=_CHAPTER_RENDER_MAX_TOKENS,
            response_format={"type": "json_object"},
            # 整章成稿输出长，思考必须让位给正文
            reasoning_effort_cap="low",
        )
        raw = response.parsed_json if response is not None else None
        if isinstance(raw, list) and raw:
            raw = raw[0]
        texts: dict[int, str] = {}
        if isinstance(raw, dict) and isinstance(raw.get("beats"), list):
            for item in raw["beats"]:
                if not isinstance(item, dict):
                    continue
                try:
                    beat_no = int(item.get("beat_no") or 0)
                except (TypeError, ValueError):
                    continue
                text = str(item.get("text") or "").strip()
                if beat_no and text:
                    texts[beat_no] = text
        if texts:
            missing = [row["beat_no"] for row in plan if row["beat_no"] not in texts]
            if missing:
                logger.warning("整章渲染缺拍：%s（照常拼接已有部分）", missing)
            prose = "\n\n".join(texts[key] for key in sorted(texts))
            for row in plan:
                got = count_words(texts.get(row["beat_no"], ""))
                if got and not (row["min"] * 0.6 <= got <= row["max"] * 1.5):
                    logger.warning(
                        "beat %s 字数偏离配额：%s 字（目标 %s，区间 %s~%s）",
                        row["beat_no"], got, row["budget"], row["min"], row["max"],
                    )
        elif response is not None and response.content.strip():
            # 模型没按 JSON 输出：整段当正文用，总比丢稿好。
            logger.warning("整章渲染未返回 beats 结构，按纯正文接收")
            prose = response.content.strip()
    except Exception as exc:  # noqa: BLE001
        logger.warning("整章渲染失败: %s", exc)

    if prose and "\ufffd" in prose:
        prose = prose.replace("\ufffd", "")

    # 抄表格检测：只报告，不改稿。这一层的问题在 beat 契约与渲染提示词，
    # 自动删掉那句会把事件一起删掉（"威胁未解除"被删，读者就不知道威胁还在）。
    if prose and scene_dicts:
        for hit in detect_table_copy(prose, scene_dicts):
            logger.warning(
                "整章渲染把 %s 字段原样搬进了正文（%r），检查该 beat 的写法与提示词的“清单是骨架”一节",
                hit["source"],
                hit["fragment"][:40],
            )
    return prose, plan
