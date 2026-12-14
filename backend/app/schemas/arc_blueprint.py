"""Arc & Chapter Blueprint v3.0 数据模型定义。

每单元（Arc）为粒度规划，每章是一张**局面卡**（v5.0，五模块）：

* `chapter_goal` + `gravity_pull`：这一章要往哪推（引力方向）；
* `entry_premise`：从上一章**真实发生**之后接管的那种处境；
* `scene_affordances`：摆在桌面上的物理要素（出口 / 契机 / 压迫 / 筹码），**无先后顺序**；
  锚点池只从这里派生，导演台自己决定先碰哪一张；
* `commercial_guardrails`：字数窗、对白配比、章末钩子的**性质要求**（不写死情节）；
* `active_pressure`：在场对手的目的与有限认知、环境自然恶化、代价落到哪一类维度。

**没有 waypoints。** 旧版每章 2~4 条「必须发生」被写成具体台词与微剧本，
模型为了拿高分把它们逐字抄进导演台的选项——选项还没给作者点，这一章已经演完了。
「必须发生」的作用已由下面三样各承担一部分，且都不锁死解法：
引力方向（`gravity_pull`）、逼迫（`active_pressure`）、可撞上的岔口（`scene_affordances`）。
"""

from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field, model_validator

#: 局面要素的类别。刻意只说「它可以被怎么用」，不说「它在第几步出现」。
AffordanceKind = Literal["exit", "opportunity", "pressure", "leverage"]

HookType = Literal[
    "cliffhanger",
    "reversal_reveal",
    "mystery_question",
    "emotional_punch",
    "anticipation",
]
ForeshadowOpType = Literal["plant", "reinforce", "reveal", "close"]


class ForeshadowOp(BaseModel):
    foreshadow_id: str
    action: ForeshadowOpType = "plant"
    note: str = ""

    @model_validator(mode="before")
    @classmethod
    def _coerce_foreshadow_op(cls, v: Any) -> Any:
        if isinstance(v, str):
            v_clean = v.strip()
            return {"foreshadow_id": v_clean, "action": "plant", "note": v_clean}
        return v


#: 「本章必须做到什么」的四类桩位。2026-12-13 起它挂在 `commercial_guardrails.contract_slots` 上，
#: 不再挂在路标上——闸门只关心"覆盖了哪个槽位"，不关心它被写成第几步的一句话。
OpeningSlot = Literal["W1", "W2", "W3", "W4"]

#: 槽位的中文说法。模型经常不写 W1~W4 代号，而是把原则 9 里的描述抄进
#: contract_slots（实测："机制使用"、"代价兑现"、"再来一次的欲望"），Literal
#: 校验直接整份报废。这里按语义归一到代号——闸门本来也只关心"覆盖了哪个槽位"。
_SLOT_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("W2", ("机制", "金手指", "能力显形", "异象")),
    ("W3", ("代价", "选择", "付出", "失去")),
    ("W4", ("钩子", "倒计时", "悬念", "时间压力")),
    ("W1", ("威胁", "首屏", "坏结果", "危机")),
)


def _coerce_contract_slots(raw: Any) -> list[str]:
    """把模型给的槽位标注归一成 W1~W4；认不出的丢弃，而不是整份蓝图报废。"""
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        token = item.strip()
        if not token:
            continue
        code = next((c for c in ("W1", "W2", "W3", "W4") if token.upper().startswith(c)), None)
        if code is None:
            code = next((c for c, words in _SLOT_ALIASES if any(w in token for w in words)), None)
        if code and code not in out:
            out.append(code)
    return out


class SceneAffordance(BaseModel):
    """舞台上的一个物理要素。

    与路标的分工：路标说「这一章必须发生什么」，要素说「这一章**可以**碰什么」。
    要素没有顺序、没有编号含义——`affordance_id` 只是引用标识。作者在第 1 回合就用掉
    出口是合法的，在第 4 回合才碰契机也是合法的；这是导演台存在的理由。
    """

    affordance_id: str = ""
    kind: AffordanceKind = "opportunity"
    label: str = Field(default="", max_length=60, description="一句话：这是什么")
    #: 它**为什么诱人 / 为什么危险**，以及作者碰到它时被迫做的选择。禁止写「第 N 回合」。
    detail: str = Field(default="", max_length=260)
    #: 真正触发它的条件（例如「主角跌倒、贴地掩护或搜索杂物时才露出」）。
    #: 留空表示随时可碰。
    trigger: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def _coerce_affordance(cls, v: Any) -> Any:
        if isinstance(v, str):
            return {"label": v.strip(), "detail": v.strip()}
        if isinstance(v, dict):
            v = dict(v)
            v.setdefault("affordance_id", "")
            # 模型常把 kind 写成中文
            kind = str(v.get("kind") or "").strip().lower()
            mapping = {
                "出口": "exit",
                "契机": "opportunity",
                "机遇": "opportunity",
                "破局": "opportunity",
                "压迫": "pressure",
                "对手": "pressure",
                "筹码": "leverage",
                "底牌": "leverage",
            }
            if kind in mapping:
                v["kind"] = mapping[kind]
        return v


class WordWindow(BaseModel):
    """单章字数验收窗口（平台口径，含标点）。

    `min` 之前不切章：700 字达成局面直接收尾，发出去是一章 700 字的残章。
    `max` 之后必须收章：否则一章被水成两章的长度。
    """

    min: int = Field(default=1800, ge=800, le=6000)
    max: int = Field(default=3200, ge=1200, le=8000)
    #: 目标值；未给时取 min/max 中点。
    target: Optional[int] = None

    @model_validator(mode="after")
    def _check_window(self) -> "WordWindow":
        if self.max < self.min:
            raise ValueError(f"一字窗口 max({self.max}) 不能小于 min({self.min})")
        return self

    @property
    def effective_target(self) -> int:
        return int(self.target or round((self.min + self.max) / 2))


class GravityPull(BaseModel):
    """引力方向：这一章要往哪推。只给方向，不给步骤与结局。

    旧版这里是「目标 + 人物弧光阶段」，配合 waypoints 一起把章节锁成剧本。
    现在只回答"读者应该感觉到故事在往哪个方向动"，具体怎么动由导演台决定。
    """

    advance_thread_ids: list[str] = Field(
        default_factory=list,
        description="本章应当有实质推进的叙事线 id（取自 Architecture 的叙事线账本）",
    )
    foreshadow_opportunities: list[str] = Field(
        default_factory=list,
        description="自然撞上时可顺带点出的伏笔 id：机会，不是任务，没触发不强求",
    )
    tone_anchor: str = Field(
        default="",
        description="本章的基调锚点：视角、语感、幽默/冷峻的配比方向",
    )

    @model_validator(mode="before")
    @classmethod
    def _coerce_gravity(cls, data: Any) -> Any:
        if isinstance(data, dict):
            data = dict(data)
            # 旧数据把基调写在别处；`target_character_arc_stage_id` 已不再有下游读者，
            # 留着只为让老快照仍能解析。
            if not data.get("tone_anchor") and data.get("tone"):
                data["tone_anchor"] = data.get("tone")
        return data


class CommercialGuardrails(BaseModel):
    """商业护栏：决定「写到什么时候算一章」，不决定「这一章写什么」。

    `hook_requirement` 是**性质标准**，不是剧情。旧版的 `exit_hook.hook_target`
    直接写好了一句章末画面，等于在 Turn 1 之前就把整章的走向定死：作者若选择
    不走那条路，到章末只能穿帮或强行扭回去。
    """

    word_window: WordWindow = Field(
        default_factory=WordWindow,
        description="本章验收窗口（平台口径含标点）：min 之前不许收章，max 之后必须收章",
    )
    dialogue_ratio: str = Field(
        default="",
        description="对白与叙述的配比方向，例如「对白占三到五成」；动作章可以更低",
    )
    onboarding_rules: str = Field(
        default="",
        description="仅第 1~3 章挂载的开篇要求：前 500 字进入冲突、核心机制或世界规则显形一次",
    )
    hook_requirement: str = Field(
        default="",
        description=(
            "章末必须落在一个因本章实际行动产生的新绝境、不可逆隐患或强烈悬念上；"
            "只写性质，严禁写死具体情节"
        ),
    )
    contract_slots: list[OpeningSlot] = Field(
        default_factory=list,
        description="开篇三章契约槽位：W1 首屏威胁 / W2 机制显形 / W3 有代价的选择 / W4 带时限的钩子",
    )

    @model_validator(mode="before")
    @classmethod
    def _coerce_guardrails(cls, data: Any) -> Any:
        if isinstance(data, dict):
            data = dict(data)
            if "contract_slots" in data:
                data["contract_slots"] = _coerce_contract_slots(data["contract_slots"])
        return data


class ActivePressure(BaseModel):
    """在场压力：不推它，对手与环境也会按自己的逻辑逼过来。

    三项都只写**方向与边界**，不写字面文案：
    代价若写死成"边缘三天发红发痒"，写手会把同一句复制进每一拍。
    """

    antagonist_agenda_and_limits: str = Field(
        default="",
        description=(
            "在场对手当前的真实目的、有限认知（不知道什么）、可用手段。"
            "对手必须是 Bible / 压力法则里已登记的人或势力，禁止凭空刷人"
        ),
    )
    environmental_escalation: str = Field(
        default="",
        description="如果拖延或不动，环境与规则会如何自然恶化。只写体感先兆，不写精确小时/秒数",
    )
    cost_principles: str = Field(
        default="",
        description="强行破局或触碰禁区时，代价落在哪一类维度（可逆与否交给结算时判定）",
    )


class ExitHookSpec(BaseModel):
    """章末落脚点的**性质**。`hook_target` 只为兼容旧快照保留，不再进提示词。"""

    hook_type: HookType = "cliffhanger"
    #: 已废弃：旧蓝图在这里写死了一句章末画面。新蓝图用
    #: `commercial_guardrails.hook_requirement`；这里留着只为让旧快照能解析。
    hook_target: str = Field(default="", exclude=True)

    @property
    def requirement(self) -> str:
        return self.hook_target


class ChapterBlueprint(BaseModel):
    chapter_no: int = Field(ge=1)
    working_title: str
    #: 本章戏剧靶心：要逼主角面对什么局面。不写必须达成，不写台词与解法。
    chapter_goal: str
    #: 承接上一章真实发生后的物理与人物起点状态。
    entry_premise: str
    #: 本章驱动局势的主要对抗与外部压力（一句话，供提示词与界面展示）。
    active_conflict_and_pressure: str = ""
    target_word_count: int = Field(default=2500, ge=1500, le=5000)
    #: 本章回合**软预算**（v4.0）：它只决定"最多再排几场"，不再单独决定"本章结束"。
    #: 真正的收尾判据见 `chapter_strategy.evaluate_exit`（拍数够 + 钩子就绪）。
    #: 上限 4：一章 8~10 拍、每回合 2~3 拍，3~4 个回合正好。给到 6 会让一拍被摊薄
    #: 到 130 字，只能靠注水凑数。
    estimated_turns: int = Field(default=3, ge=2, le=4)
    #: 局面卡：摆在桌面上的物理要素，无先后顺序（v4.0）。锚点池只从这里派生。
    scene_affordances: list[SceneAffordance] = Field(default_factory=list)
    involved_character_ids: list[str] = Field(default_factory=list)
    #: 本章会碰到的场景 / 道具 / 势力，**只存 id**。
    #:
    #: 这三样加上人物，就是"这一章要补哪些 Bible 细节"的完整答案：排卡之后
    #: `cast_prep` 按这份名单补演出卡，不再按"核心档位全员"盲补。旧快照没有
    #: 这三个键，默认空列表——空表示"这一章没点名"，不是"要补全部"。
    involved_location_ids: list[str] = Field(default_factory=list)
    involved_item_ids: list[str] = Field(default_factory=list)
    involved_faction_ids: list[str] = Field(default_factory=list)
    gravity_pull: GravityPull = Field(default_factory=GravityPull)
    director_freedom_space: str = ""
    commercial_guardrails: CommercialGuardrails = Field(default_factory=CommercialGuardrails)
    active_pressure: ActivePressure = Field(default_factory=ActivePressure)
    #: 章末落脚点（性质）。`commercial_guardrails.hook_requirement` 是正文来源。
    exit_hook: ExitHookSpec = Field(default_factory=ExitHookSpec)
    #: 章型决定质量阈值：动作章不该被要求 35% 对白（v4.0）。
    chapter_type: Literal["action", "dialogue", "mixed"] = "mixed"
    #: L1 章级压力包（v4.0）。旧数据没有这个字段，允许为空。
    pressure: Optional[dict[str, Any]] = None

    @model_validator(mode="before")
    @classmethod
    def _coerce_chapter_blueprint(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        data = dict(data)

        # ---- 旧快照：waypoints / word_window / exit_hook.hook_target ----
        #
        # 旧快照里的 waypoints 虽已不再产生锚点，但它们常写着"这一章真正该发生
        # 的事"，直接丢掉会让老章节的靶心凭空变空。这里只把它**降级**成一句
        # 引力方向：拼进 chapter_goal 的补充，不再带序号、不再当路标。
        legacy_wps = data.pop("waypoints", None)
        if isinstance(legacy_wps, dict):
            legacy_wps = list(legacy_wps.values())
        legacy_objectives = [
            str(wp.get("objective") or "").strip()
            for wp in (legacy_wps or [])
            if isinstance(wp, dict) and str(wp.get("objective") or "").strip()
        ]
        if legacy_objectives and not str(data.get("chapter_goal") or "").strip():
            data["chapter_goal"] = "；".join(legacy_objectives)

        raw_guardrails = data.get("commercial_guardrails")
        # 调用方可能直接传模型对象（兜底蓝图、测试）。`dict()` 只认 Mapping，
        # 传进来的 pydantic 模型会被悄悄丢成 `{}`——护栏就这么消失了。
        if hasattr(raw_guardrails, "model_dump"):
            raw_guardrails = raw_guardrails.model_dump(mode="json")
        guardrails = dict(raw_guardrails) if isinstance(raw_guardrails, dict) else {}
        legacy_window = data.pop("word_window", None)
        if legacy_window is not None and "word_window" not in guardrails:
            guardrails["word_window"] = legacy_window
        if not guardrails.get("contract_slots") and legacy_wps:
            guardrails["contract_slots"] = [
                slot
                for wp in legacy_wps
                if isinstance(wp, dict)
                for slot in (wp.get("contract_slots") or [])
            ]
        data["commercial_guardrails"] = guardrails

        hook = data.get("exit_hook")
        if isinstance(hook, dict):
            hook = dict(hook)
            if hook.get("hook_target") and not guardrails.get("hook_requirement"):
                guardrails["hook_requirement"] = str(hook["hook_target"])
            # 回填后 `hook_target` 就没有读者了：`hook_requirement` 才是正文来源。
            hook.pop("hook_target", None)
            data["exit_hook"] = hook
        elif hook is None:
            data["exit_hook"] = {}
        data["commercial_guardrails"] = guardrails

        gravity = data.get("gravity_pull")
        data["gravity_pull"] = dict(gravity) if isinstance(gravity, dict) else {}
        return data

    @property
    def has_affordances(self) -> bool:
        return bool(self.scene_affordances)

    @property
    def word_window(self) -> WordWindow:
        """本章字数窗口（旧版是顶层字段，现在住在护栏里）。"""
        return self.commercial_guardrails.word_window

    @property
    def effective_word_window(self) -> WordWindow:
        """本章字数窗口。旧蓝图没有显式窗口时按目标字数推一个。"""
        window = self.commercial_guardrails.word_window
        if window is not None:
            return window
        target = int(self.target_word_count or 2500)
        low = int(round(target * 0.75))
        high = int(round(target * 1.2))
        return WordWindow(min=max(800, low), max=max(low + 200, high), target=target)

    @property
    def hook_requirement(self) -> str:
        """章末钩子的性质标准（旧快照回退到 `exit_hook.hook_target`）。"""
        return (
            self.commercial_guardrails.hook_requirement
            or self.exit_hook.hook_target
            or ""
        )


class ForeshadowWindowSpec(BaseModel):
    foreshadow_id: str
    description: str
    plant_by_chapter: int = Field(ge=1)
    no_reveal_before_chapter: Optional[int] = None
    close_by_chapter: Optional[int] = None

    @model_validator(mode="before")
    @classmethod
    def _coerce_foreshadow_id(cls, data: Any) -> Any:
        if isinstance(data, dict):
            data = dict(data)
            if "foreshadow_id" not in data and "id" in data:
                data["foreshadow_id"] = data["id"]
            if data.get("no_reveal_before_chapter") is None:
                plant = data.get("plant_by_chapter") or 1
                try:
                    data["no_reveal_before_chapter"] = int(plant) + 1
                except (ValueError, TypeError):
                    data["no_reveal_before_chapter"] = 2
        return data


class ArcBlueprintV3(BaseModel):
    blueprint_version: Literal["3.0"] = "3.0"
    lifecycle_status: Literal["draft", "confirmed"] = "draft"
    target_arc_id: str = "arc_01"
    volume_no: int = 1
    arc_summary: str
    foreshadow_windows: list[ForeshadowWindowSpec] = Field(default_factory=list)
    chapters: list[ChapterBlueprint] = Field(min_length=1)
    #: 降级交付说明。非空表示这份蓝图是「带着已知缺陷交出去的」——页面上必须显示。
    #: 2026-11-25：压力包闸门原来直接 422，作者等 9 分钟拿到一句「请点击重新生成」，
    #: 点一次错一次。改成降级交付后，这里就是那条必须让作者看见的话。
    warnings: list[str] = Field(default_factory=list)
