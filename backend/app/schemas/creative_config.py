"""立项级创作配置 (ProjectCreativeConfig) 与视角模型 (PovConfig)"""

from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field

PovPerson = Literal["first_person", "second_person", "third_person"]
PovFocalization = Literal["limited", "omniscient", "objective"]
PovPerspectiveMode = Literal["single", "multiple"]

# 连续无断层体量区间（单位明确为：中文正文字符数）
StoryScale = Literal[
    "short_1_5w",       # 短篇：1万 ~ 5万中文字符
    "novella_5_15w",    # 中短篇：5万 ~ 15万中文字符
    "medium_15_50w",    # 中长篇：15万 ~ 50万中文字符
    "long_50w_plus",    # 长篇连载：50万中文字符以上
    # 兼容历史别名
    "short",
    "medium",
    "long",
]

# 开局切入风格
OpeningStyle = Literal[
    "auto",
    "chronological_from_zero",
    "crisis_in_medias_res",
    "flashback_suspense",
    # 兼容历史别名
    "chronological",
    "in_medias_res",
    "flashback",
]

# 扁平 POV 模式定义（与三维模型互转）
POVMode = Literal["third_limited", "first_person", "third_multiple", "third_omniscient"]


class PovConfig(BaseModel):
    """后端三维正交模型：人称、聚焦度、视角数量"""
    person: PovPerson = "third_person"
    focalization: PovFocalization = "limited"
    perspective_mode: PovPerspectiveMode = "single"

    @classmethod
    def from_legacy_mode(cls, mode: str | None) -> "PovConfig":
        if mode == "first_person":
            return cls(person="first_person", focalization="limited", perspective_mode="single")
        elif mode == "third_multiple":
            return cls(person="third_person", focalization="limited", perspective_mode="multiple")
        elif mode == "third_omniscient":
            return cls(person="third_person", focalization="omniscient", perspective_mode="multiple")
        return cls(person="third_person", focalization="limited", perspective_mode="single")

    def to_legacy_mode(self) -> POVMode:
        if self.person == "first_person":
            return "first_person"
        if self.focalization == "omniscient":
            return "third_omniscient"
        if self.perspective_mode == "multiple":
            return "third_multiple"
        return "third_limited"


#: 体量档位 → 给模型看的自然语言。提示词里只写 `long_50w_plus` 等于没写：
#: 模型看不出这是「50 万字长篇」还是「3 万字短篇」，也就分不出该设计长线引擎
#: 还是一次性点子。
STORY_SCALE_LABEL: dict[str, str] = {
    "short_1_5w": "短篇（1万~5万字，一次性完整故事，不宜留长线钩子）",
    "short": "短篇（1万~5万字，一次性完整故事，不宜留长线钩子）",
    "novella_5_15w": "中短篇（5万~15万字，单卷式推进，可留少量续篇空间）",
    "medium_15_50w": "中长篇（15万~50万字，需要 2~3 个阶段性大目标支撑）",
    "long_50w_plus": "长篇连载（50万字以上，必须能持续衍生新事件、新地图、新阶层冲突）",
    "medium": "中长篇（15万~50万字，需要 2~3 个阶段性大目标支撑）",
    "long": "长篇连载（50万字以上，必须能持续衍生新事件、新地图、新阶层冲突）",
}

#: 视角模式 → 给模型看的自然语言。
POV_MODE_LABEL: dict[str, str] = {
    "first_person": "第一人称（“我”），强代入、内心独白为主",
    "third_limited": "第三人称有限视角，跟紧主角感官，不写他人内心",
    "third_multiple": "第三人称多视角，按场景切换视角归属",
    "third_omniscient": "第三人称全知视角，可写各方状态与宏观局势",
}

#: 开局切入偏好 → 给模型看的自然语言。
OPENING_STYLE_LABEL: dict[str, str] = {
    "auto": "由模型按商业网文黄金三章节奏自行选择最佳切入点",
    "chronological_from_zero": "顺叙·从零展开，从日常/前置状态稳步进入",
    "chronological": "顺叙·从零展开，从日常/前置状态稳步进入",
    "crisis_in_medias_res": "突发危机·半路杀入，开局即直面高压冲突",
    "in_medias_res": "突发危机·半路杀入，开局即直面高压冲突",
    "flashback_suspense": "倒叙悬念·预告逆转，结果先行，高悬念钩子",
    "flashback": "倒叙悬念·预告逆转，结果先行，高悬念钩子",
}

#: 题材代码 → 中文标签。第一屏存的是 `apocalypse` 这类代码，提示词里要给模型
#: 看得懂的词；模型再用它写 `primary_genre`，两处术语才不会各说各话。
GENRE_LABEL: dict[str, str] = {
    "scifi": "科幻 / 赛博朋克",
    "apocalypse": "末世危机 / 安全屋囤货",
    "xianxia": "传统仙侠 / 凡人流",
    "xuanhuan": "东方玄幻 / 升级逆袭",
    "modern_city": "都市异能 / 神豪职场",
    "suspense": "悬疑克苏鲁 / 调查员",
    "time_loop": "时间循环 / 智斗生死游戏",
    "infinite_flow": "无限流 / 规则副本",
    "light_comedy": "轻喜剧 / 反套路爽文",
    "romance": "言情甜宠 / 情感拉扯",
    "revenge": "复仇爽文 / 强强打脸",
    "history": "历史架空 / 权谋争霸",
    "game": "游戏竞技 / 全息网游",
    "hot_blooded": "热血冒险 / 群像升级",
    "slice_of_life": "日常种田 / 温馨经营",
}


def genre_label(genre: str | None) -> str:
    """题材代码 → 中文；已是中文或未知代码时原样返回。"""
    text = str(genre or "").strip()
    return GENRE_LABEL.get(text, text)


def normalize_story_scale(scale: str | None) -> str:
    if not scale:
        return "long_50w_plus"
    mapping = {
        "short": "short_1_5w",
        "medium": "medium_15_50w",
        "long": "long_50w_plus",
    }
    return mapping.get(scale, scale)


def normalize_opening_style(style: str | None) -> str:
    if not style:
        return "auto"
    mapping = {
        "chronological": "chronological_from_zero",
        "in_medias_res": "crisis_in_medias_res",
        "flashback": "flashback_suspense",
    }
    return mapping.get(style, style)


class ProjectCreativeConfig(BaseModel):
    """立项级创作配置（独立于 Kernel 存储，按需路由给下游节点）"""
    original_idea: str
    user_constraints: list[str] = Field(default_factory=list)
    platform_id: str = "qidian"
    genre_primary: Optional[str] = None
    pov: PovConfig = Field(default_factory=PovConfig)
    story_scale: StoryScale = "long_50w_plus"
    target_total_chars: Optional[int] = Field(default=None, ge=5000)
    chapter_word_target_chars: int = Field(default=2500, ge=1000, le=8000)
    opening_style: OpeningStyle = "auto"
