"""Actor v2.0: 按需微试演服务。

特点：
1. 触发时机：按需可选（高冲突戏、角色首次立人设、或作者点击“试演一段看看味道”时触发；常规推进跳过）。
2. 参数配置：关闭 <think> 推理（no_think），耗时压缩到 2~3 秒。
3. Prompt 改造：传入水合后的角色真名、speech_style、interaction_chemistry、本回合 dramatic_intent，严禁传 UUID 和代号 c1/c2。
"""

from __future__ import annotations

import logging
import time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.execution_v3 import ActorPreviewResponse, DirectorOptionV3
from app.services.model_gateway import GatewayResponse, model_gateway

logger = logging.getLogger("noveldirector.actor_v2")

ACTOR_SYSTEM_PROMPT = """你是商业网文共创系统的角色试演节点（Actor）。

## 任务
根据作者选中的【本回合戏剧推进方案】，生成一段 80~150 字的高张力角色关键动作与机锋对话试演。

## 铁律
1. 真实人物与鲜明语言指纹：
   - 严禁出现任何内部代码、UUID 或 c1/c2 等占位符，必须使用角色的真实中文姓名。
   - 严格贴合角色的说话风格（speech_style）、性格特质与二人间的化学反应。
2. 戏剧冲突与潜台词：
   - 重点展现角色台词下的潜台词与情绪微动作，禁止平铺直叙的大纲解说。
3. 篇幅克制：
   - 纯动作与对白切片，控制在 80~150 字以内，不计入最终小说正文，仅供作者体验临场味道。
4. 只输出对话与动作正文，禁止包含任何外层包裹、标题或多余解释。"""


async def run_actor_preview_v2(
    session: AsyncSession,
    *,
    option: DirectorOptionV3 | dict[str, Any] | None = None,
    characters: list[dict[str, Any]] | None = None,
    selected_option: DirectorOptionV3 | dict[str, Any] | None = None,
    runtime_state: Any = None,
    user_id: str | None = None,
) -> ActorPreviewResponse:
    """执行 Actor v2.0 极速微试演"""
    start_time = time.monotonic()
    
    target_opt = option or selected_option
    if not target_opt:
        raise ValueError("option or selected_option must be provided to run_actor_preview_v2")

    opt_dict = target_opt if isinstance(target_opt, dict) else target_opt.model_dump()
    title = opt_dict.get("title", "")
    location = opt_dict.get("scene_location", "现场")
    # 选前选项只剩意图：微试演本来就只演"这个人会怎么动、怎么说"，
    # 不需要结算里的 beat（那还没发生）。旧形状的三个键留作兜底。
    notes = opt_dict.get("director_notes") or {}
    legacy_intent = opt_dict.get("dramatic_intent") or {}
    intent_line = str(
        opt_dict.get("action_intent")
        or (opt_dict.get("turn_beat_outline") or [""])[0]
        or ""
    )
    stakes = str(opt_dict.get("stakes_and_risk") or opt_dict.get("risk_or_cost") or "")
    gap = str(notes.get("information_gap") or legacy_intent.get("information_gap") or "")
    tone = str(
        notes.get("tone_hint")
        or legacy_intent.get("emotional_shift")
        or legacy_intent.get("dialogue_subtext")
        or ""
    )
    opt_id = opt_dict.get("option_id", "A")

    if characters is None:
        characters = []
        if runtime_state is not None:
            char_states = getattr(getattr(runtime_state, "world_snapshot", None), "character_states", {})
            if isinstance(char_states, dict):
                for cid, c in char_states.items():
                    characters.append({
                        "name": getattr(c, "name", cid),
                        "speech_style": getattr(c, "speech_style", "沉稳克制"),
                        "persona_tags": getattr(c, "personality_tags", []),
                    })

    char_profiles = []
    for c in characters:
        name = c.get("name", "主角")
        speech = c.get("speech_style", "干练沉稳")
        tags = c.get("persona_tags", [])
        char_profiles.append(f"- 【{name}】（风格: {speech}；特质: {', '.join(tags)}）")

    user_prompt = f"""## 场景情境
- 发生地点：{location}
- 方案标题：{title}
- 这条路打算干什么：{intent_line}
- 机会与风险：{stakes}
- 语气与潜台词方向：{tone}
- 人物之间的认知差：{gap}

## 出场人物档案
{chr(10).join(char_profiles)}

请试演本场戏中最具代表性的 80~150 字动作与机锋对白切片："""

    try:
        response: GatewayResponse | None = await model_gateway.chat_completion(
            node="actor",
            task_name=f"角色微试演 (Actor v2.0 - {title})",
            messages=[
                {"role": "system", "content": ACTOR_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            session=session,
            user_id=user_id,
            prompt_template="actor_preview_v2",
            prompt_version="v2.0",
            temperature=0.8,
            max_tokens=16384,
            no_think=True,  # 关闭深度思考，保障 2~3 秒极速响应
        )
        if response and response.content.strip():
            cost = time.monotonic() - start_time
            return ActorPreviewResponse(
                option_id=opt_id,
                preview_dialogue_and_action=response.content.strip(),
                cost_seconds=round(cost, 2),
            )
    except Exception as exc:
        logger.warning("Actor v2 试演失败: %s，使用保底片段", exc)

    # 兜底片段
    c1_name = characters[0].get("name", "主角") if characters else "主角"
    c2_name = characters[1].get("name", "盟友") if len(characters) > 1 else "盟友"
    fallback_text = (
        f"{c1_name}停住脚步，指尖在手边的东西上不轻不重地敲了三下：“你刚才看它的眼神不对。”\n"
        f"{c2_name}身形微僵，随即若无其事地扯了扯嘴角：“哪不对？难道它还会自己动？”\n"
        f"空气安静得落针可闻，{c1_name}没笑，只是把掌心里的东西缓缓收拢。"
    )
    cost = time.monotonic() - start_time
    return ActorPreviewResponse(
        option_id=opt_id,
        preview_dialogue_and_action=fallback_text,
        cost_seconds=round(cost, 2),
    )
