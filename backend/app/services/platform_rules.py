"""平台写作倾向映射。

平台不只是「目标字数区间」和「审稿分数」，它还决定了**怎么写**：
番茄要前三章显形金手指、少慢热背景说教、多即时情绪反馈；起点要容忍设定铺陈、
文风密度更高。这个映射把平台的核心写作倾向写成一段可注入提示词的自然语言，
让 Kernel / Blueprint / Onboarding 的提示词都拿到同一份硬性偏好。

与 `platform_profiles.extra_rules` 的 `narrative_style` / `golden_three` 等字段
保持一致，但不逐条复制：这里只写「模型必须遵守的倾向」，不写字数区间（那是
字数模块的事）。
"""

from __future__ import annotations

#: 平台 ID → 核心写作倾向（注入提示词的硬性偏好）。
#: 与 `platform_profiles.extra_rules` 的 `narrative_style` / `golden_three` 保持一致。
PLATFORM_WRITING_PREFERENCES: dict[str, str] = {
    "fanqie": (
        "番茄小说：快节奏、黄金三章强钩子、脑洞/爽点直给、高情绪反馈。"
        "前三章必须显形核心金手指（第一冲突在前 500 字内），少慢热背景说教，"
        "多即时情绪反馈。短段落、强口语感、移动端易读，忌大段景物描写。"
        "每章至少一个爽点，对白占比 35%-55%。"
    ),
    "qidian": (
        "起点中文网：深设定、慢热铺陈、世界观沉浸感。"
        "容忍设定铺陈，文风密度要求更高。"
        "每两章至少一个爽点，对白占比 30%-50%。"
    ),
    "faloo": (
        "飞卢小说：极快节奏、开局爆点、高密度正反馈。"
        "开局即冲突，每章多个爽点。"
    ),
    "jjwxc": (
        "晋江文学城：重心理与细腻情感拉扯、氛围感强。"
        "段落可略长，容忍慢热铺陈。"
    ),
    "zhihu": (
        "知乎故事/盐选：第一人称真实感、高反转、短篇脑洞。"
        "第一人称视角，短篇脑洞，高反转。"
    ),
}


def platform_writing_preference(platform_id: str | None) -> str:
    """取平台的核心写作倾向；未知平台返回空串。"""
    if not platform_id:
        return ""
    return PLATFORM_WRITING_PREFERENCES.get(platform_id, "")


#: 平台 ID → 展示名。提示词里只给 `fanqie` 这种代号，模型得自己猜这是哪个平台；
#: 给出中文名之后，「番茄要短段落强钩子」这类先验才接得上。
PLATFORM_NAMES: dict[str, str] = {
    "fanqie": "番茄小说",
    "qidian": "起点中文网",
    "faloo": "飞卢小说",
    "jjwxc": "晋江文学城",
    "zhihu": "知乎故事 / 盐选",
}

#: 没有平台档案时的兜底节奏要求。空着不写等于把节奏交给模型自由发挥，
#: 而节奏恰恰是网文内核最不能自由发挥的部分。
DEFAULT_PACING_GUIDE = (
    "未指定具体平台：按商业网文通用节奏执行——前三章内必须完成核心机制显形与"
    "首次有效破局，避免大段背景说教，保持即时情绪反馈与短段落阅读体感。"
)


def platform_name(platform_id: str | None) -> str:
    """平台展示名；未知平台返回「未指定平台」。"""
    return PLATFORM_NAMES.get(str(platform_id or ""), "未指定平台")


def platform_pacing_guide(platform_id: str | None) -> str:
    """平台节奏与读者习惯要求（给模型看的自然语言）。

    与 `platform_writing_preference` 同源：这张表本来就是「怎么写」的约定，
    不再另起一份，免得两处描述同一个平台却各说各话。

    表里的每条都以「平台名：」开头（单独注入时读者才知道在说谁），但提示词
    通常是「首发平台：{name}（{guide}）」，再带一遍名字就成了
    「番茄小说（番茄小说：快节奏…）」。这里剥掉前缀，名字由调用方给。
    """
    guide = platform_writing_preference(platform_id)
    if not guide:
        return DEFAULT_PACING_GUIDE
    name = PLATFORM_NAMES.get(str(platform_id or ""), "")
    if name and guide.startswith(f"{name}："):
        return guide[len(name) + 1 :]
    return guide


__all__ = [
    "DEFAULT_PACING_GUIDE",
    "PLATFORM_NAMES",
    "PLATFORM_WRITING_PREFERENCES",
    "platform_name",
    "platform_pacing_guide",
    "platform_writing_preference",
]
