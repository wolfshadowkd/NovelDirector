"""Hook（章末钩子）与 payoff（爽点）的品类字典。

`goals.hook_type` 原来是自由文本，onboarding 还给每一章硬编码 `'mystery'`：
一整本书每一章都用同一种收尾方式，读者第三章就摸清套路。商业网文的章末
钩子是**轮换**的——断章悬念、反转、新威胁、信息揭露要交替使用，同一个钩子
连着用会迅速失效。

这里只定义事实：代码、中文标签、写法指引、强度与"不要连着用"的约束。
校审与导演上下文都从这里取词，避免三处各写一套字符串。
"""

from __future__ import annotations

from typing import Any

#: 章末钩子。`cooldown` = 同一个钩子至少间隔多少章才能再用。
HOOK_TYPES: dict[str, dict[str, Any]] = {
    "cliffhanger": {
        "label": "断章悬念",
        "guidance": "把镜头切在最危险或最关键的动作中途：门被推开一半、刀锋将落未落。不给答案，只给动作。",
        "strength": "strong",
        "cooldown": 2,
    },
    "reversal": {
        "label": "反转",
        "guidance": "用一个新信息把读者刚建立的判断推翻：盟友是内鬼、救人者才是凶手。反转必须在章内埋过线索。",
        "strength": "strong",
        "cooldown": 3,
    },
    "new_threat": {
        "label": "新威胁登场",
        "guidance": "让一个更强或更近的威胁在本章末尾露面，抬高下一章的风险水位。",
        "strength": "strong",
        "cooldown": 3,
    },
    "reveal": {
        "label": "信息揭露",
        "guidance": "揭示一条读者和主角都在等的情报，但立刻让它指向更麻烦的问题。",
        "strength": "medium",
        "cooldown": 2,
    },
    "payoff": {
        "label": "爽点兑现",
        "guidance": "让本章的压迫得到一次明确的回报：打脸、翻盘、身份压场。兑现要具体到动作与台词。",
        "strength": "medium",
        "cooldown": 2,
    },
    "emotional_shift": {
        "label": "情绪爆点",
        "guidance": "把情绪推到本章最高点：诀别、认亲、承诺破裂。用对话和身体反应落地，不用旁白总结。",
        "strength": "medium",
        "cooldown": 3,
    },
    "mystery": {
        "label": "未解之谜",
        "guidance": "抛出一个具体、可验证但暂不解答的问题（多了几道划痕、少了半页纸）。",
        "strength": "soft",
        "cooldown": 2,
    },
    "daily_hook": {
        "label": "日常钩子",
        "guidance": "用生活化的悬念收尾：一封没署名的信、一个提前回家的家人。适合高压章节之后的一章喘息。",
        "strength": "soft",
        "cooldown": 2,
    },
}

#: 爽点类型。用于标注 `goals.promised_payoff` 的兑现方式与密度统计。
PAYOFF_TYPES: dict[str, dict[str, Any]] = {
    "face_slap": {
        "label": "打脸",
        "guidance": "被轻视者用事实反杀质疑者，重点在旁观者的反应。",
    },
    "power_up": {
        "label": "升级",
        "guidance": "主角获得可量化的能力/资源提升，并立刻用一次验证它。",
    },
    "acquisition": {
        "label": "收获",
        "guidance": "得到关键物品、线索或盟友，且它有明确的下一次用途。",
    },
    "identity_reveal": {
        "label": "身份揭示",
        "guidance": "主角或对手的真实身份被揭开，重新定义所有既有关系。",
    },
    "revenge": {
        "label": "复仇",
        "guidance": "对既定的伤害者完成一次有针对性的回击，尺度与代价必须匹配。",
    },
    "romance_beat": {
        "label": "情感升温",
        "guidance": "关系向前推进一格，用具体的让步或共同经历证明，而不是告白台词。",
    },
    "rescue": {
        "label": "救援",
        "guidance": "把重要的人从明确的危险中救出，付出可感知的代价。",
    },
    "recognition": {
        "label": "认可",
        "guidance": "长期被低估的能力或身份获得公开承认，兑现前要先积累委屈。",
    },
}

#: 拍子类型。`beats.beat_type` 是 VARCHAR，但取值必须收敛，否则渲染端的
#: 镜头语言、钩子统计与校审的 `hook` 分都会失效。
BEAT_TYPES: dict[str, dict[str, str]] = {
    "hook": {"label": "开场钩子", "guidance": "开章 300 字内给一个让人继续读下去的理由。"},
    "action": {"label": "行动", "guidance": "角色做出可观察的动作，推动事件。"},
    "revelation": {"label": "信息揭露", "guidance": "揭示一条新信息，并改变角色的判断。"},
    "conflict": {"label": "冲突", "guidance": "双方的诉求正面相撞，必须有人让步或升级。"},
    "transition": {"label": "过场", "guidance": "场景/时间切换，只承载位置与状态变化。"},
    "cliffhanger": {"label": "章末断点", "guidance": "章末收在未完成的动作或新威胁上。"},
}

DEFAULT_BEAT_TYPE = "action"


def normalize_beat_type(value: str | None) -> str:
    """把模型给的拍子类型收敛到已知集合；未知值降级为 `action`。"""
    if not value:
        return DEFAULT_BEAT_TYPE
    raw = str(value).strip()
    if raw in BEAT_TYPES:
        return raw
    lowered = raw.lower()
    if lowered in BEAT_TYPES:
        return lowered
    aliases = {
        "twist": "revelation",
        "reversal": "revelation",
        "climax": "conflict",
        "scene": "transition",
        "beat": DEFAULT_BEAT_TYPE,
    }
    return aliases.get(lowered, DEFAULT_BEAT_TYPE)


#: 轮换顺序：软硬交替，避免连续三章同一强度。
HOOK_ROTATION: tuple[str, ...] = (
    "cliffhanger",
    "reveal",
    "payoff",
    "new_threat",
    "emotional_shift",
    "mystery",
    "reversal",
    "daily_hook",
)

_LABEL_TO_CODE = {row["label"]: code for code, row in HOOK_TYPES.items()}
_CASE_INSENSITIVE = {code.lower(): code for code in HOOK_TYPES}


def normalize_hook_type(value: str | None) -> str | None:
    """把作者/模型给的钩子名收敛成代码；未知值返回 None。

    接受代码（`cliffhanger` / `Cliffhanger`）与中文标签（`断章悬念`）。
    """
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    if raw in HOOK_TYPES:
        return raw
    if raw in _LABEL_TO_CODE:
        return _LABEL_TO_CODE[raw]
    return _CASE_INSENSITIVE.get(raw.lower())


def infer_hook_type(chapter: dict[str, Any]) -> str:
    """为一个还没有钩子的章节选一个钩子类型。

    优先用章节自己写明的类型；其次看拍子；再次看钩子文案里的关键词；都没有
    就按章号轮换——**不要**像旧实现那样全书 'mystery'。
    """
    explicit = normalize_hook_type(chapter.get("hook_type"))
    if explicit:
        return explicit

    beat_types = {
        str(beat.get("beat_type") or "")
        for scene in chapter.get("scenes") or []
        for beat in scene.get("beats") or []
    }
    if "cliffhanger" in beat_types:
        return "cliffhanger"
    if "twist" in beat_types or "reversal" in beat_types:
        return "reversal"
    if any(
        str((scene or {}).get("outcome") or "") == "revelation"
        for scene in chapter.get("scenes") or []
    ):
        return "reveal"

    hook_text = " ".join(
        str(chapter.get(key) or "") for key in ("hook_text", "goal_text", "conflict")
    )
    if any(word in hook_text for word in ("死", "追杀", "围杀", "毒", "爆炸", "崩塌")):
        return "new_threat"
    if any(word in hook_text for word in ("认亲", "诀别", "哭", "承诺", "背叛")):
        return "emotional_shift"
    if any(word in hook_text for word in ("打脸", "翻盘", "碾压", "扬名")):
        return "payoff"
    if any(word in hook_text for word in ("划痕", "为什么", "是谁", "线索", "半页")):
        return "mystery"

    chapter_no = int(chapter.get("chapter_no") or 1)
    return HOOK_ROTATION[(chapter_no - 1) % len(HOOK_ROTATION)]


def hook_catalog() -> list[dict[str, Any]]:
    return [
        {
            "code": code,
            "label": row["label"],
            "guidance": row["guidance"],
            "strength": row["strength"],
            "cooldown": row["cooldown"],
        }
        for code, row in HOOK_TYPES.items()
    ]


def payoff_catalog() -> list[dict[str, Any]]:
    return [
        {"code": code, "label": row["label"], "guidance": row["guidance"]}
        for code, row in PAYOFF_TYPES.items()
    ]


def describe_hook(code: str | None) -> dict[str, Any] | None:
    normalized = normalize_hook_type(code)
    if not normalized:
        return None
    row = HOOK_TYPES[normalized]
    return {"code": normalized, **row}


def repeated_hook_warning(
    previous: list[str | None], hook_type: str | None
) -> str | None:
    """最近几章的钩子是否让这一个失效（`cooldown` 内重复）。"""
    normalized = normalize_hook_type(hook_type)
    if not normalized:
        return None
    cooldown = int(HOOK_TYPES[normalized]["cooldown"])
    recent = [normalize_hook_type(row) for row in previous[-cooldown:]]
    if normalized in recent:
        return (
            f"最近 {cooldown} 章已经用过「{HOOK_TYPES[normalized]['label']}」，"
            "本章建议换一种收尾方式。"
        )
    return None


def hook_prompt_block() -> str:
    """给导演/规划模型的一段约束，避免它每次都给同一个钩子。"""
    lines = ["章末钩子可选类型（必须选一个，并按指引写具体）："]
    for code, row in HOOK_TYPES.items():
        lines.append(f"- {code}（{row['label']}）：{row['guidance']}")
    return "\n".join(lines)
