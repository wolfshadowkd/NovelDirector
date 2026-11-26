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

__all__ = ["GateReport", "check_bible", "check_bible_report"]

# 只在"整字段就是占位符"时判缺陷。Bible 里 legitimate 的散文（如人物
# knowledge_boundary 里写"城市以北仍是未知区域"）不该被误杀，所以用 fullmatch，
# 并且只扫"必须写实"的键（见 _CONCRETE_KEYS）。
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
    "physical_appearance",
    "core_mechanic",
    "core_function",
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


def check_bible_report(bible: Any, kernel: Any = None) -> GateReport:
    """分档版的完整性闸门。"""
    b = _as_dict(bible)
    k = _as_dict(kernel)
    errs: list[str] = []
    warn: list[str] = []

    # 1) 核心机制必须有力量体系，且必须写清代价与边界
    # 注意：真实 schema（PowerSystem）里没有 costs/limitations 字段，等价物是
    # limitations_and_costs / hard_rules，且 normalize_nulls 会让两者互相镜像。
    # 方案原文按 costs/limitations 写，落地时对齐到真实字段名，否则永远判不过。
    if _needs_power_system(k):
        systems = b.get("power_systems") or []
        if not systems:
            errs.append("核心机制需要 power_systems，当前为空（回溯/循环类故事必须有规则与代价）")
        for system in systems:
            s = _as_dict(system)
            name = _text(s.get("name")) or "未命名体系"
            costs = [c for c in (s.get("limitations_and_costs") or []) if _text(c)]
            limits = [c for c in (s.get("hard_rules") or []) if _text(c)]
            if not costs:
                errs.append(f"力量体系「{name}」缺少 limitations_and_costs（代价），回溯将变成无成本的作弊")
            if not limits:
                errs.append(f"力量体系「{name}」缺少 hard_rules（边界），能力会无限膨胀")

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
                # 定稿期限不影响 Genesis 实例化，只影响排布；不拦，但要说。
                warn.append(
                    f"谜题「{mid}」为晚期揭示，可暂不写答案，"
                    f"但必须填 decision_deadline_chapter（建议 ≤ 全书 70% 处）"
                )
        elif len([p for p in (m.get("reveal_plan") or []) if _text(p)]) < 2:
            # 同上：reveal_plan 是"分几层揭开"的节奏表，Genesis 不读它。
            # 早先在这里 fail-closed，结果是作者的 Bible 明明写完了却被挡在第 6 步，
            # 提示词还写着"以下字段为空，正文只能现编"——那句话对它并不成立。
            warn.append(
                f"谜题「{mid}」已写 truth_summary，但 reveal_plan 少于 2 层（表象→机制→代价）"
            )
        if not (m.get("must_hide_until_reveal") or []):
            errs.append(f"谜题「{mid}」缺少 must_hide_until_reveal，Narrator 会直接写出来")

    # 3) 地点：开篇必须站得住
    locations = b.get("locations") or []
    if len(locations) < 3:
        errs.append(f"具名地点 {len(locations)} 个，少于 3 个（起点/威胁来源/目标）")
    for loc in locations:
        l = _as_dict(loc)
        if not _text(l.get("strategic_value")):
            errs.append(f"地点「{_text(l.get('name')) or l.get('location_id')}」缺少 strategic_value（为什么必须去）")

    # 4) 核心道具必须有外观，否则正文只能现编
    for item in b.get("key_items") or []:
        it = _as_dict(item)
        if not _text(it.get("physical_appearance")):
            errs.append(f"核心道具「{_text(it.get('name')) or it.get('item_id')}」缺少 physical_appearance")

    # 5) 开篇必须有对手所属势力，否则第 1 章没有"谁在拦"
    if not (b.get("factions") or []):
        errs.append("factions 为空：开篇至少需要 1 个具名对手所属势力")

    # 6) 主要人物必须有性别/年龄/外貌（跨 run 变性就是这么来的）
    for char in b.get("characters") or []:
        c = _as_dict(char)
        if c.get("role_tier") not in ("protagonist", "primary_support", "key_partner"):
            continue
        name = _text(c.get("name")) or c.get("character_id")
        for attr in ("gender", "age", "appearance"):
            if not _text(c.get(attr)):
                errs.append(f"人物「{name}」缺少 {attr}")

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
