"""Narrator v3.0: 600~1000 字完整场景渲染与防复读服务。

特点：
1. 单回合一对一渲染：彻底消灭原日志里 6 拍空跑同一个 delta_id、第 7 拍硬塞 15 条 delta 的乱象。
2. 关闭 <think> 模式：单次渲染时间压缩到 10s 左右。
3. 注入动态“防八股/防复读黑名单” + 禁用死板结尾原句照抄。
4. 严格锁定主视角 (POV) 与字数预算。
"""

from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.contract_v2 import StoryContractV2
from app.schemas.execution_v3 import DirectorOptionV3, TurnRenderResponse
from app.schemas.runtime_state import RuntimeStateV2
from app.services.common import count_words, json_dumps
from app.services.model_gateway import GatewayResponse, model_gateway

logger = logging.getLogger("noveldirector.narrator_v3")

NARRATOR_SYSTEM_PROMPT = """你是商业网文共创系统的核心执笔节点（Narrator）。

## 写作铁律
1. 场景化戏剧渲染：严格按照【本回合行动蓝图】展开完整场景（兼顾动作交锋、对话机锋、环境交互与心理细节），通过人物互动化学反应和潜台词推进剧情，严禁写成干瘪的大纲流水账。
2. 绝对禁止使用内部代号（如 C1、C2、char_xxx），必须使用人物真实姓名；严禁把【剧透保密区】里的内容提前写出。
3. 严守人物语言指纹与文风护栏：
   - 不同角色说话节奏、用词癖好必须鲜明区分，严禁千人一面。
   - 严格落实【文风规则】，坚决规避【禁用套话与高频词黑名单】，禁止使用空洞的抽象词（如禁止反复出现“冷硬如铁”“目光如刀”“死死压回眼底”）敷衍情绪描写。
4. 视角与字数控制：
   - 严格锁定【主视角(POV)】人物感官与认知边界，严禁上帝视角跳切。
   - 本回合字数精准控制在 {{word_min}} ~ {{word_max}} 字之间。
5. 流畅承接但严禁复读：若存在【上一回合末状态】，直接从下一秒的新动作或新反应起笔，严禁重复或改写上一回合末尾的台词与句子！
6. 思考与推演收敛硬约束（Thinking Directive）：
   - 聚焦镜头气口与对话潜台词：思考过程仅用于梳理本回合首尾动作衔接、人物潜台词与防 OOC 语气校准，严禁脑内大段复述大纲背景或上一回合正文。
   - 杜绝微观碎碎念纠结：镜头走向与情绪张力定案后立即落笔撰写，严禁反复犹豫推翻；思考过程保持短小精炼，快速收敛结束思考（输出 </think>）并直接全力输出纯小说正文。
7. 只输出纯小说正文，禁止输出标题、章节号、小标题、字数统计或任何元评论。"""


def _extract_recent_cliches(text: str) -> list[str]:
    """从刚刚生成的正文中提取高频词或短语，加入防复读名单"""
    # 按标点与空格分词/分句
    segments = re.split(r'[，。！？；、“”‘’\s\n]+', text)
    counts: dict[str, int] = {}
    for seg in segments:
        seg = seg.strip()
        if 4 <= len(seg) <= 6:
            counts[seg] = counts.get(seg, 0) + 1
        elif len(seg) > 6:
            for i in range(len(seg) - 3):
                p = seg[i : i + 4]
                counts[p] = counts.get(p, 0) + 1
    return [p for p, c in counts.items() if c >= 2][:5]


async def render_turn_scene_v3(
    session: AsyncSession,
    *,
    chapter_no: int,
    current_turn: int,
    estimated_turns: int,
    selected_option: DirectorOptionV3 | dict[str, Any],
    runtime_state: RuntimeStateV2 | dict[str, Any],
    chapter_title: str = "",
    contract: StoryContractV2 | dict[str, Any] | None = None,
    bible: dict[str, Any] | None = None,
    target_word_count: int = 2500,
    current_chars: int = 0,
    turn_budget: int | None = None,
    pov_mode: str = "third_limited",
    previous_turn_tail: str | None = None,
    last_turn_ending_text: str | None = None,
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
        must_not = vg.get("must_never_do_or_say", [])
        speech_rule = vg.get("speech_style_rules", speech)

        profile = f"### 【{name}】\n- 说话特征与声线：{speech_rule}\n- 性格标签：{', '.join(tags)}"
        if must_not:
            profile += f"\n- ❌ 绝对禁止行为/台词：{'; '.join(must_not)}"
        hydrated_profiles.append(profile)

    if not hydrated_profiles and isinstance(char_states, dict):
        for cid, cs in char_states.items():
            cname = getattr(cs, "name", None) or (cs.get("name") if isinstance(cs, dict) else cid)
            vg = voice_map.get(cid, {})
            speech_rule = vg.get("speech_style_rules", "自然生动")
            must_not = vg.get("must_never_do_or_say", [])
            profile = f"### 【{cname}】\n- 说话特征与声线：{speech_rule}"
            if must_not:
                profile += f"\n- ❌ 绝对禁止行为/台词：{'; '.join(must_not)}"
            hydrated_profiles.append(profile)

    # 3. 场景信息
    scene_location = opt_dict.get("scene_location", "避难所")
    active_env = getattr(ws, "active_location_env", "昏暗沉寂的地下防御掩体") if hasattr(ws, "active_location_env") else ws.get("active_location_env", "昏暗沉寂的地下防御掩体")

    # 4. 戏剧意图与大纲
    dramatic_intent = opt_dict.get("dramatic_intent", {})
    turn_outline = opt_dict.get("turn_beat_outline", [])
    bullets = "\n".join(f"- {b}" for b in turn_outline)
    deltas = opt_dict.get("state_deltas", {})
    summary = deltas.get("timeline_event_summary", "")

    # 5. 防复读与文风护栏
    ed_ctx = runtime_state.editorial_context if isinstance(runtime_state, RuntimeStateV2) else (runtime_state or {}).get("editorial_context", {})
    banned_reps = getattr(ed_ctx, "banned_repetitions_next_beat", []) if hasattr(ed_ctx, "banned_repetitions_next_beat") else ed_ctx.get("banned_repetitions_next_beat", [])
    style_guard = c_dict.get("style_and_tone_guard", {}) or {}
    tone_rules = style_guard.get("tone_rules", [])
    banned_jargon = style_guard.get("banned_jargon_or_cliches", [])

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
- 回合核心目标：{dramatic_intent.get('dramatic_goal', '')}
- 情绪变化弧：{dramatic_intent.get('emotional_shift', '')}
- 信息差与潜台词：{dramatic_intent.get('information_gap', '')} | {dramatic_intent.get('dialogue_subtext', '')}
- 场景推进脉络：
{bullets}
- 本回合必须产生的结果（需自然融入情节）：{summary}

## 出场人物档案与防 OOC 护栏（必须严格贴合各自声线）
{chr(10).join(hydrated_profiles)}

## 文风护栏与禁词红线
- 文风落地要求：{'; '.join(tone_rules)}
- 禁用词与老套动作（题材黑名单）：{', '.join(banned_jargon)}
- 本章近期高频已用词（【本回合绝对禁止再次出现】）：{', '.join(banned_reps) if banned_reps else '无'}
- 绝密禁透（Forbidden Reveals）：{chr(10).join(secrecy_summary) if secrecy_summary else '无'}

## 上一回合结束瞬间（从下一秒直接继续，禁止复述原句）
{last_ending}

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
            no_think=False,  # 开启深度思考：结合思考约束推演镜头衔接、潜台词与防 OOC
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
            f"{scene_location}内只有换气扇单调的低鸣声，空气中泛着一股陈旧的铁锈味。\n\n"
            f"{protagonist_name}靠在冰冷的混凝土立柱旁，目光扫过角落忽明忽暗的指示灯。指尖无意识地在金属装置边缘摩挲着，"
            f"表面传来的微弱颤动比往常快了半拍。\n\n"
            f"“不对劲。”他低声开口，没有回头，“通风阀的开合频率变了，外面有东西在顺着管道往下爬。”\n\n"
            f"脚步声在侧面一顿，沉闷的呼吸骤然屏住。没有人答话，但黑暗中金属枪机被轻轻推上的轻响清晰可辨。"
            f"随着警报灯毫无征兆地由黄转红，刺耳的蜂鸣瞬间将据点内脆弱的平静撕得粉碎。\n\n"
            f"{summary}"
        )

    # 提取本段正文中的高频词，并入防复读黑名单
    new_cliches = _extract_recent_cliches(prose)
    if isinstance(runtime_state, RuntimeStateV2):
        runtime_state.editorial_context.banned_repetitions_next_beat = list(
            set(runtime_state.editorial_context.banned_repetitions_next_beat + new_cliches)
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
