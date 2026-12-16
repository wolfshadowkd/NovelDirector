"""Bible 完整性闸门（v4.0）。

日志证据：`power_systems=[]`、`locations=[]`、`factions=[]`、手表 `physical_appearance=null`、
三个核心谜题 `truth_summary` 全 null。于是正文只能现编"应急灯 + 屏幕频率"——
在末世里凭空出现科幻设备。

根因不是模型偷懒，是提示词明确要求"Kernel 未提及的地点保持 []"、"未确认谜底保持 null"。
Bible 是**作者的设定集**，不是角色的认知表；角色的无知由下游 secrecy_guards 保证。

这个闸门区分两件事：

    留白（legitimate）  晚期谜题暂不写答案，但必须登记"第几章前定稿"
    空白（defect）      该有的没有，下游只能现编

v4.0.1：闸门内部再分两档。原先把所有缺陷一视同仁地拦在 Genesis 前面，结果是
**用一条 Genesis 根本不消费的字段挡住了 Genesis**——`reveal_plan`（揭示节奏）
不参与初始状态实例化，Genesis 少了它照样能算；但 `locations` 少了它只能现编。
所以：

    blocking  缺了它，Genesis / Narrator 只能现编（地点、势力、道具外观、谜底…）
    advisory  缺了它，后面的排布会难看，但当前这步不受影响（揭示节奏、定稿期限）

只有 blocking 会 fail-closed。advisory 仍然原样上报，不许静默吞掉——
"不拦你"和"不告诉你"是两件事。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.schemas.roles import MINOR_ROLE_TIERS, is_core_role

__all__ = ["GateReport", "check_bible", "check_bible_blueprint_report", "check_bible_report"]

# 只在"整字段就是占位符"时判缺陷。Bible 里 legitimate 的散文（如人物
# knowledge_boundary 里写"城市以北仍是未知区域"）不该被误杀，所以用 fullmatch，
# 并且只扫"必须写实"的键（见 _CONCRETE_KEYS）。
# 注意 `不详` 不在名单里：角色本无年龄概念（怪物 / 机械 / 灵体 / 异界投影等）时，
# 核心档位 age 写「不详（原因）」是提示词要求的合法答案（见 `BLUEPRINT_SYSTEM`
# 第 2 条与 `_OPENING_PACK_RULES` 第 7 条），不是偷懒占位；提示词禁止的是拿它当
# 通用占位符（尤其其他字段）。要收紧得先能区分这两者。
_PLACEHOLDER_FULL = re.compile(
    r"^(待定|待补|待补充|待确认|未知|未定|暂无|无|空|TBD|TODO|N/?A|\.{3,}|…+|string|null|none|同上)$",
    re.IGNORECASE,
)
_PLACEHOLDER_LOOSE = re.compile(r"^(待|未|暂)[定补确写填].{0,6}$")
_CONCRETE_KEYS = {
    "name",
    "truth_summary",
    "reveal_plan",
    "strategic_value",
    "terrain_and_climate",
    "physical_appearance",
    "abnormal_detail",
    "core_mechanic",
    "appearance",
    "gender",
    "age",
    "public_identity",
}
_MECHANISM_HINTS = ("回溯", "循环", "系统", "重生", "异能", "金手指", "穿越", "读档")
_EARLY_STAGES = {"early", "mid"}


def _as_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return {}


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        # BibleField 形态 {value, status, source} 或纯值包装
        inner = value.get("value")
        return _text(inner) if inner is not None else ""
    return str(value).strip()


def _active_only(document: dict[str, Any]) -> dict[str, Any]:
    """只保留 `stage=active` 的实体。

    inactive 的后备设定（后期人物 / 备用反派）在骨架期只登记名字与作者声明的
    几项，不该被完整性闸门追着要档案。字段缺省按 active 处理——旧数据没写过
    这个键，它们本来就是已登台的正史。
    """
    out: dict[str, Any] = {}
    for key, value in document.items():
        if not isinstance(value, list):
            out[key] = value
            continue
        kept = [
            item
            for item in value
            if not (
                isinstance(item, dict)
                and str(item.get("stage") or "active").strip().lower() == "inactive"
            )
        ]
        out[key] = kept
    return out


def _needs_power_system(kernel: dict[str, Any]) -> bool:
    identity = _as_dict(kernel.get("story_identity"))
    mechanisms = identity.get("narrative_mechanisms") or []
    if isinstance(mechanisms, str):
        mechanisms = [mechanisms]
    blob = " ".join(str(m) for m in mechanisms)
    return any(h in blob for h in _MECHANISM_HINTS)


def check_bible(bible: Any, kernel: Any = None) -> list[str]:
    """返回全部缺陷（blocking + advisory）；空列表表示 Bible 已闭合。

    保留这个扁平签名是为了两处调用方：生成期的重试循环要把**所有**问题喂回
    模型让它改（那里没有"这步用不上"的说法），回归测试也按完整清单断言。
    需要区分"能不能放行"的地方请用 `check_bible_report`。
    """
    return check_bible_report(bible, kernel).all()


@dataclass(frozen=True)
class GateReport:
    """闸门结论：`blocking` 决定放不放行，`advisory` 只负责提醒。"""

    blocking: list[str] = field(default_factory=list)
    advisory: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.blocking

    def all(self) -> list[str]:
        return [*self.blocking, *self.advisory]


def check_bible_blueprint_report(bible: Any, kernel: Any = None) -> GateReport:
    """Phase 1 骨架级完整性闸门：用于进入初始状态（Genesis）前的校验。"""
    return _check_bible_core(bible, kernel, include_expansion=False)


def check_bible_report(bible: Any, kernel: Any = None) -> GateReport:
    """分档版的全量完整性闸门（含 Phase 2 扩写字段）。"""
    return _check_bible_core(bible, kernel, include_expansion=True)


def _check_bible_core(
    bible: Any, kernel: Any = None, *, include_expansion: bool = True
) -> GateReport:
    """Bible 完整性核心校验；include_expansion=False 时跳过仅在扩写阶段生成的字段。

    只审 `stage=active` 的实体：inactive 是骨架期从用户创意里登记的后备设定
    （后期人物 / 备用反派 / 远期势力），只写了作者声明的那几项，字段不全是
    正常状态。拿它们当 blocking 会让作者被迫给还没登场的角色补全档案。
    """
    b = _active_only(_as_dict(bible))
    k = _as_dict(kernel)
    errs: list[str] = []
    warn: list[str] = []

    # 1) 核心机制必须有力量体系，且必须写清代价与边界
    if _needs_power_system(k):
        systems = b.get("power_systems") or []
        if not systems:
            # 骨架阶段（开局包）刻意不写体系：它只截取 t=0 那一格，规则与体系
            # 由第 5 步扩写补（那里允许新增）。用这条拦第 4 步，作者会被自己
            # 刚生成的最小骨架卡死，而 Genesis 根本不消费 power_systems。
            msg = "核心机制需要 power_systems，当前为空（任何核心机制都要有规则与代价）"
            (errs if include_expansion else warn).append(msg)
        for system in systems:
            s = _as_dict(system)
            name = _text(s.get("name")) or "未命名体系"
            costs = [c for c in (s.get("limitations_and_costs") or []) if _text(c)]
            limits = [c for c in (s.get("hard_rules") or []) if _text(c)]
            benefits = [c for c in (s.get("benefits_or_uses") or []) if _text(c)]
            if not costs:
                errs.append(f"力量体系「{name}」缺少 limitations_and_costs（代价），能力会变成无成本的作弊")
            if include_expansion and not limits:
                errs.append(f"力量体系「{name}」缺少 hard_rules（边界），能力会无限膨胀")
            if not benefits:
                warn.append(
                    f"力量体系「{name}」缺少 benefits_or_uses（收益/爽点）："
                    "只有惩罚没有收益，主角没有主动使用它的理由"
                )

    # 2) 谜题：前中期必须有答案；晚期可以留白，但要定死期限
    for mystery in b.get("mystery_registry") or []:
        m = _as_dict(mystery)
        mid = _text(m.get("mystery_id")) or "未命名谜题"
        stage = (_text(m.get("reveal_stage")) or "late").lower()
        truth = _text(m.get("truth_summary"))
        deadline = m.get("decision_deadline_chapter")
        if not truth:
            if stage in _EARLY_STAGES:
                errs.append(
                    f"谜题「{mid}」（reveal_stage={stage}）必须给出 truth_summary，"
                    f"否则伏笔无法回收"
                )
            elif not isinstance(deadline, int) or deadline <= 0:
                warn.append(
                    f"谜题「{mid}」为晚期揭示，可暂不写答案，"
                    f"但必须填 decision_deadline_chapter（建议 ≤ 全书 70% 处）"
                )
        elif include_expansion and len([p for p in (m.get("reveal_plan") or []) if _text(p)]) < 2:
            warn.append(
                f"谜题「{mid}」已写 truth_summary，但 reveal_plan 少于 2 层（表象→机制→代价）"
            )
        if include_expansion and not (m.get("must_hide_until_reveal") or []):
            errs.append(f"谜题「{mid}」缺少 must_hide_until_reveal，Narrator 会直接写出来")

    # 3) 地点：开篇必须站得住
    #
    # 开局包只写「t=0 那一格」需要的地点，完整开篇场景（起点/威胁来源/目标）
    # 在第 5 步扩写时才补齐。所以「至少 3 个」属于扩写闸门；骨架闸门只要求
    # 已有地点信息完整，否则作者在第 4 步点「重新生成初始状态」会被自己刚
    # 生成的最小骨架卡死。
    locations = b.get("locations") or []
    if include_expansion and len(locations) < 3:
        errs.append(f"具名地点 {len(locations)} 个，少于 3 个（起点/威胁来源/目标）")
    for loc in locations:
        l = _as_dict(loc)
        if not _text(l.get("strategic_value")):
            errs.append(f"地点「{_text(l.get('name')) or l.get('location_id')}」缺少 strategic_value（为什么必须去）")

    # 4) 核心道具必须有外观（仅扩写完成后校验）
    if include_expansion:
        for item in b.get("key_items") or []:
            it = _as_dict(item)
            if not _text(it.get("physical_appearance")):
                errs.append(f"核心道具「{_text(it.get('name')) or it.get('item_id')}」缺少 physical_appearance")
            elif not _text(it.get("abnormal_detail")):
                warn.append(
                    f"核心道具「{_text(it.get('name')) or it.get('item_id')}」缺少 abnormal_detail"
                    "（一个独特的异常细节，正文里可用来一眼认出它）"
                )

    # 5) 开篇必须有对手所属势力，否则第 1 章没有"谁在拦"
    #
    # 这条同样属于**扩写闸门**：最小骨架只写 t=0 在场的人，势力在第 5 步
    # 的 wave2b 才补。骨架阶段改成提醒，否则第 4 步「重新生成初始状态」会
    # 被一条 Genesis 用不上的要求拦死。
    if not (b.get("factions") or []):
        msg = "factions 为空：开篇至少需要 1 个具名对手所属势力"
        (errs if include_expansion else warn).append(msg)

    # 6) 档案完整度按档位分层（与 roles.py 同一口径）：
    #    - 所有已登台角色（含次要档位）：性别 + 叙事功能（narrative_value）必填。
    #      性别缺了正文只能猜代词、跨章容易变性；叙事功能缺了这个人就没有存在
    #      理由——开篇在场的具名人物总得承担点什么。
    #    - 核心档位另需年龄（骨架阶段）与外貌（扩写后）。
    #    次要档位的年龄 / 外貌 / 性格 / 诉求仍可留空，不在此拦；一句话身份由 6c
    #    提醒。inactive 后备实体已被 `_active_only` 滤掉，不查。
    for char in b.get("characters") or []:
        c = _as_dict(char)
        name = _text(c.get("name")) or c.get("character_id")
        attrs = ["gender", "narrative_value"]
        if is_core_role(c.get("role_tier")):
            attrs.append("age")
            if include_expansion:
                attrs.append("appearance")
        for attr in attrs:
            if not _text(c.get(attr)):
                hint = "（核心档位必填；无年龄概念请写「不详（原因）」，不要留空）" if attr == "age" else ""
                errs.append(f"人物「{name}」缺少 {attr}{hint}")

    # 6c) 所有人物都要求一句话身份，别让它们在正文里变成「凭空冒出的路人」。
    #     只提醒、不拦：缺了 identity 仍然可以成书，只是作者得在正文里现编。
    for char in b.get("characters") or []:
        c = _as_dict(char)
        if not _text(c.get("public_identity")):
            name = _text(c.get("name")) or c.get("character_id")
            warn.append(f"人物「{name}」没有 public_identity（一句话身份），正文里可能需要现编")

    # 6b) 开篇可演性：没有对手就没有冲突，没有普通人就没有世界。
    # 这里只提醒、不 fail-closed：role_tier 是作者可以改的标注，用它硬拦会把
    # 一份已经写好的 Bible 挡在第 6 步。生成期的定向重试会把它当作待修项。
    chars = [_as_dict(c) for c in (b.get("characters") or [])]
    if chars:
        if not any(c.get("role_tier") == "antagonist" for c in chars):
            warn.append(
                "没有 role_tier='antagonist' 的具名对手：开篇卷至少需要 1 名"
                "与主角利益直接冲突、可立即出场的角色"
            )
        if not any(
            c.get("role_tier") in (MINOR_ROLE_TIERS - {"other"}) for c in chars
        ):
            warn.append(
                "没有 role_tier='supporting'/'recurring_guest'/'minor' 的普通关联人物："
                "开篇世界会缺少可互动的生活质感"
            )

    # 7) 占位符兜底：必须写实的字段整格写着"待定/未知"就视为没写
    for path, value in _walk(b):
        if not isinstance(value, str):
            continue
        key = path.rsplit(".", 1)[-1].split("[")[0]
        if key not in _CONCRETE_KEYS:
            continue
        token = value.strip()
        if _PLACEHOLDER_FULL.match(token) or _PLACEHOLDER_LOOSE.match(token):
            errs.append(f"字段 {path} 是占位符：{token[:20]!r}")

    return GateReport(blocking=errs, advisory=warn)


def _walk(node: Any, prefix: str = ""):
    if isinstance(node, dict):
        for key, value in node.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            yield from _walk(value, path)
    elif isinstance(node, list):
        for idx, value in enumerate(node):
            yield from _walk(value, f"{prefix}[{idx}]")
    else:
        yield prefix, node
