"""风格上下文组装器（Style Context Builder）。

四层风格各有归属，但运行时只在这里拼一次：

    系统级  Writing Quality Baseline        app/services/quality/baseline.py
    项目级  Contract.StyleAndToneGuard      app/schemas/contract_v2.py
    人物级  Bible.Character.voice_profile   app/schemas/contracts.py
    场景级  Director.SceneStyleDirectives   app/schemas/execution_v3.py

为什么必须集中：过去项目里有七处各自硬编码风格（Narrator 的两个 prompt、
Reviewer 的"拒绝 AI 腔"、metrics 的阈值、contract 的两个字段、Bible 的
speech_style）。每加一条规则就要改七个地方，且必然漂移。

为什么不同任务拿不同投影：把四层全塞给 Final Reviewer，等于让它重读一遍
场景指令和全部人物声线，token 翻倍而判断不变。
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from app.schemas.contract_v2 import StoryContractV2, StyleAndToneGuard
from app.schemas.contracts import VoiceProfile
from app.services.quality.baseline import BASELINE_VERSION, WRITING_QUALITY_BASELINE

logger = logging.getLogger("noveldirector.style_context")

#: 各提示词版本。写进每次正文生成的 `writing_context_version`，用来还原
#: "这一章是按哪版规则写的"。改提示词必须同步改这里。
NARRATOR_PROMPT_VERSION = "2.0"
STYLE_AUDITOR_PROMPT_VERSION = "1.0"
STYLE_EDITOR_PROMPT_VERSION = "1.0"
FINAL_REVIEWER_PROMPT_VERSION = "2.0"

#: 每个任务需要注入哪几层。True = 注入，False = 不注入。
#: Audit Report 由调用方单独传，不在这里。
_TASK_LAYERS: dict[str, dict[str, bool]] = {
    "narrator": {"baseline": True, "contract": True, "voice": True, "scene": True},
    "style_auditor": {"baseline": True, "contract": True, "voice": True, "scene": False},
    "style_editor": {"baseline": True, "contract": True, "voice": True, "scene": False},
    "final_reviewer": {"baseline": True, "contract": True, "voice": True, "scene": False},
}

#: role_tier 优先级：主角 > 关键配角 > 对手 > 其他。
_TIER_RANK = {"protagonist": 0, "key_partner": 1, "antagonist": 2, "primary_support": 1}
_TIER_FALLBACK = 3


def _as_dict(obj: Any) -> dict[str, Any]:
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    return {}


def _iter_scene_dicts(scenes: Any) -> list[dict[str, Any]]:
    if not scenes:
        return []
    if isinstance(scenes, dict):
        scenes = [scenes]
    return [_as_dict(scene) for scene in scenes]


def _pick_scenes(scenes: list[dict[str, Any]], scene_id: str | None) -> list[dict[str, Any]]:
    """按 scene_id 选场景，匹配不上就退回全部。

    scene_id 可能是 turn_no（"1"），也可能是 scene_001 这种外部 id。匹配不上时
    退化成"全部场景"：把多个场景的局部侧重合在一起仍然只是侧重，不会改变事件；
    而漏掉指令会让 Director 白算一次。
    """
    if not scenes or not scene_id:
        return scenes
    key = str(scene_id).strip()
    if not key:
        return scenes
    matched = [
        scene
        for scene in scenes
        if str(scene.get("turn_no", "")).strip() == key
        or str(scene.get("scene_id", "")).strip() == key
        or f"scene_{str(scene.get('turn_no', '')).zfill(3)}" == key
    ]
    return matched or scenes


def _guard_from_kernel(kernel: Any, raw_guard: dict[str, Any]) -> StyleAndToneGuard | None:
    """护栏解析失败时的兜底：从已确认内核重派一份最小护栏。

    以前这里 `return None`：日志里一条 WARNING 之后整本书就没有文风约束了
    （2026-12-15 14:25:55，`input_value={}`，契约里根本没有 style_and_tone_guard）。
    内核里至少有 `story_identity.narrative_tone`（已确认的基调），拿它补出
    `tone_rules` 比裸奔诚实：作者确认过的是「这本书的基调」，不是「没有基调」。
    连内核基调都没有时返回 None（交给下层 baseline 兜）。
    """
    kernel_dict = _as_dict(kernel)
    identity = kernel_dict.get("story_identity") if isinstance(kernel_dict, dict) else None
    identity = identity if isinstance(identity, dict) else {}
    tones = identity.get("narrative_tone")
    tone_list = (
        [str(t).strip() for t in tones if str(t).strip()]
        if isinstance(tones, list)
        else [str(tones).strip()] if str(tones or "").strip() else []
    )
    if not tone_list:
        # 原始护栏里哪怕只有 tone_rules 也要用上
        tone_list = [
            str(x).strip() for x in (raw_guard.get("tone_rules") or []) if str(x).strip()
        ]
    if not tone_list:
        return None
    return StyleAndToneGuard(
        tone_rules=tone_list[:4],
        banned_jargon_or_cliches=[
            str(x).strip()
            for x in (raw_guard.get("banned_jargon_or_cliches") or [])
            if str(x).strip()
        ],
        provenance={"source": "kernel.story_identity.narrative_tone", "status": "fallback"},
    )


def _guard_of(
    contract: Any, kernel: Any = None
) -> tuple[StyleAndToneGuard | None, dict[str, Any]]:
    """取出并解析契约里的项目级风格护栏。

    解析失败（存量契约缺 tone_rules / 整块缺失）时**不再裸奔**：
    先尝试用已确认内核的 `narrative_tone` 派一份最小护栏，内核也没有才退回原始字段。
    """
    raw = _as_dict(contract).get("style_and_tone_guard") or {}
    if isinstance(raw, StyleAndToneGuard):
        return raw, raw.model_dump(mode="json")
    raw_dict = _as_dict(raw)
    try:
        return StyleAndToneGuard.model_validate(raw_dict), raw_dict
    except Exception as exc:  # noqa: BLE001
        fallback = _guard_from_kernel(kernel, raw_dict)
        if fallback is not None:
            logger.warning(
                "StyleAndToneGuard 解析失败（%s），回退到已确认内核的基调护栏：%s",
                exc,
                fallback.tone_rules,
            )
            return fallback, fallback.model_dump(mode="json")
        # 内核也没有基调：退回原始字段（至少不静默丢掉已有的写法要求）。
        logger.warning("StyleAndToneGuard 解析失败，且内核无可派基调，按原始字段使用: %s", exc)
        return None, raw_dict


def _render_guard(guard: StyleAndToneGuard | None, raw: dict[str, Any]) -> str:
    if guard is not None:
        return guard.render_flat()

    lines: list[str] = []
    tone_rules = [str(x).strip() for x in (raw.get("tone_rules") or []) if str(x).strip()]
    if tone_rules:
        lines.append("写法要求：" + "；".join(tone_rules))
    banned = [
        str(x).strip() for x in (raw.get("banned_jargon_or_cliches") or []) if str(x).strip()
    ]
    if banned:
        lines.append("禁用套话：" + "、".join(banned))
    return "\n".join(lines)


def _voice_profile_of(character: dict[str, Any]) -> VoiceProfile | None:
    raw = character.get("voice_profile")
    if isinstance(raw, VoiceProfile):
        return raw
    if isinstance(raw, dict) and raw:
        try:
            return VoiceProfile.model_validate(raw)
        except Exception as exc:  # noqa: BLE001
            logger.warning("voice_profile 解析失败，已跳过: %s", exc)
            return None
    return None


def _scene_text(scenes: list[dict[str, Any]]) -> str:
    """把场景里会提到人名的地方拼起来，用于挑选要注入的声线。"""
    chunks: list[str] = []
    for scene in scenes:
        for key in ("summary", "end_state"):
            if scene.get(key):
                chunks.append(str(scene[key]))
        for beat in scene.get("beats") or []:
            if isinstance(beat, dict):
                chunks.append(str(beat.get("action") or ""))
                chunks.append(str(beat.get("dialogue") or ""))
    return "\n".join(chunks)


def _select_voice_profiles(
    bible: dict[str, Any], scenes: list[dict[str, Any]], limit: int = 6
) -> list[tuple[str, VoiceProfile]]:
    """挑出本次要注入的人物声线。

    优先"在本场文本里出现过的人"，其次按 role_tier。只收有 voice_profile 的人：
    给每个路人甲注入一段声线，模型反而记不住主角。
    """
    characters = bible.get("characters") or []
    if not isinstance(characters, list):
        return []
    scene_text = _scene_text(scenes)

    picked: list[tuple[int, int, str, VoiceProfile]] = []
    for character in characters:
        if not isinstance(character, dict):
            continue
        profile = _voice_profile_of(character)
        if profile is None:
            continue
        name = str(character.get("name") or "").strip()
        mentioned = 0 if name and name in scene_text else 1
        tier = _TIER_RANK.get(str(character.get("role_tier") or ""), _TIER_FALLBACK)
        label = name or str(character.get("character_id") or "")
        if label:
            picked.append((mentioned, tier, label, profile))

    picked.sort(key=lambda item: (item[0], item[1]))
    return [(label, profile) for _, _, label, profile in picked[:limit]]


def _render_voice_profiles(profiles: Iterable[tuple[str, VoiceProfile]]) -> str:
    lines: list[str] = []
    for name, profile in profiles:
        rendered = profile.render()
        if rendered:
            lines.append(f"- {name}：{rendered}")
    return "\n".join(lines)


def _render_scene_directives(scenes: list[dict[str, Any]]) -> str:
    focus: list[str] = []
    dialogue: list[str] = []
    description: list[str] = []
    intensity: list[str] = []
    humor: list[str] = []
    for scene in scenes:
        directives = scene.get("scene_style_directives") or {}
        if not isinstance(directives, dict):
            continue
        focus.extend(
            str(item) for item in (directives.get("narrative_focus") or []) if str(item).strip()
        )
        for key, bucket in (
            ("dialogue_emphasis", dialogue),
            ("description_emphasis", description),
            ("emotional_intensity", intensity),
            ("humor_level", humor),
        ):
            value = str(directives.get(key) or "").strip()
            if value:
                bucket.append(value)

    lines: list[str] = []
    if focus:
        lines.append("本场侧重：" + "；".join(focus))
    if dialogue:
        lines.append("对白要求：" + "；".join(dialogue))
    if description:
        lines.append("描写要求：" + "；".join(description))
    if intensity:
        lines.append("情绪强度：" + "、".join(dict.fromkeys(intensity)))
    if humor:
        lines.append("幽默程度：" + "、".join(dict.fromkeys(humor)))
    return "\n".join(lines)


def build_style_context(
    *,
    task_type: str,
    contract: StoryContractV2 | dict[str, Any] | None = None,
    bible: dict[str, Any] | None = None,
    scenes: list[Any] | None = None,
    scene_id: str | None = None,
    kernel: dict[str, Any] | None = None,
) -> dict[str, str]:
    """按任务投影组装四层风格上下文。

    返回的每个值都是可直接插进提示词的文本（空字符串表示该层不适用或没有内容）。
    调用方不需要知道四层怎么来的，只负责插值。

    `kernel` 只用于护栏缺失时的兜底（已确认的 `narrative_tone`），不改变正常路径。
    """
    task = (task_type or "").strip() or "narrator"
    layers = _TASK_LAYERS.get(task)
    if layers is None:
        logger.warning("未知的 style task_type=%s，按 narrator 全量投影", task)
        layers = _TASK_LAYERS["narrator"]

    scene_dicts = _iter_scene_dicts(scenes)
    picked_scenes = _pick_scenes(scene_dicts, scene_id) if layers["scene"] else []
    bible_dict = _as_dict(bible)

    guard, guard_raw = _guard_of(contract, kernel)
    voice_profiles = (
        _select_voice_profiles(bible_dict, picked_scenes) if layers["voice"] else []
    )

    return {
        "task_type": task,
        "baseline_version": BASELINE_VERSION if layers["baseline"] else "",
        "writing_quality_baseline": WRITING_QUALITY_BASELINE if layers["baseline"] else "",
        "style_and_tone_guard": _render_guard(guard, guard_raw) if layers["contract"] else "",
        "character_voice_profiles": (
            _render_voice_profiles(voice_profiles) if layers["voice"] else ""
        ),
        "scene_style_directives": (
            _render_scene_directives(picked_scenes) if layers["scene"] else ""
        ),
    }


def render_context_block(ctx: dict[str, str]) -> str:
    """把 `build_style_context` 的结果拼成提示词里的固定段落。

    空层直接跳过：给模型看"### Scene Style Directives（空）"只会白花 token，
    还会让它以为漏了什么必须补。
    """
    sections = (
        ("writing_quality_baseline", "### Writing Quality Baseline"),
        ("style_and_tone_guard", "### Project StyleAndToneGuard"),
        ("character_voice_profiles", "### Character Voice Profiles"),
        ("scene_style_directives", "### Scene Style Directives"),
    )
    parts: list[str] = []
    for key, title in sections:
        value = (ctx.get(key) or "").strip()
        if value:
            parts.append(title + "\n" + value)
    return "\n\n".join(parts)


def writing_context_version(
    *,
    contract_version: int | str = "",
    bible_version: int | str = "",
    director_version: int | str = "",
) -> dict[str, Any]:
    """生成记录里要落库的上下文版本快照（方案 §十二）。"""
    return {
        "writing_quality_baseline": BASELINE_VERSION,
        "contract_version": contract_version,
        "bible_version": bible_version,
        "director_version": director_version,
        "narrator_prompt": NARRATOR_PROMPT_VERSION,
        "style_auditor_prompt": STYLE_AUDITOR_PROMPT_VERSION,
        "style_editor_prompt": STYLE_EDITOR_PROMPT_VERSION,
        "final_reviewer_prompt": FINAL_REVIEWER_PROMPT_VERSION,
    }


__all__ = [
    "FINAL_REVIEWER_PROMPT_VERSION",
    "NARRATOR_PROMPT_VERSION",
    "STYLE_AUDITOR_PROMPT_VERSION",
    "STYLE_EDITOR_PROMPT_VERSION",
    "build_style_context",
    "render_context_block",
    "writing_context_version",
]
