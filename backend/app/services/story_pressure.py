"""三层压力体系（v4.0，P0-2）：L0 生成 + 三层校验 + 记账/升级。

L0 `PressureCanon` 是本文件的主体：它是"这个世界的压力法则"，**不是情节**。
情节在 L1（每章压力包）与 L2（每回合由 Director 从矩阵里选组合）。

为什么 L0 必须是法则而不是情节：一次产出的"冲突素材"会在第 2 章就枯竭——
1 个对手 + 1 个倒计时 + 3 条代价，一个 3 回合的章就用完。第 2 章 Director 只能
重播第 1 章的素材，这就是"空罐演两次"在压力层的翻版。分层 + 记账才能让它
螺旋上升，而不是原地循环。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.pressure import (
    Antagonist,
    ChapterPressure,
    ClockState,
    CostEntry,
    EscalationStep,
    KillRule,
    PressureCanon,
    PressureExhausted,
)
from app.core.errors import HardValidationFailed
from app.services.model_gateway import GatewayResponse, model_gateway

logger = logging.getLogger("noveldirector.story_pressure")

__all__ = [
    "PRESSURE_CANON_SYSTEM_PROMPT",
    "activate_aftermath",
    "advance_clock",
    "build_l1_instruction",
    "build_l2_block",
    "chapter_context_text",
    "defeat_event",
    "generate_pressure_canon",
    "load_or_create_canon",
    "next_available",
    "parse_chapter_pressure",
    "record",
    "regenerate_chapter_pressure",
    "relevant_kill_rules",
    "resolve_antagonist",
    "validate_canon",
    "validate_chapter_pressure",
]


PRESSURE_CANON_SYSTEM_PROMPT = """你是类型小说的「压力法则设计师」。你写的不是情节，是这个世界杀人的方式。

## 铁律
1. 具体到可以拍出来。禁止「神秘势力」「未知危险」「某种力量」。
   每个威胁必须写清：怎么杀人、怎么活下来、提前多久能看出来。
2. 对手必须具名、有欲望、有手段池、有弱点。它和主角抢同一个东西。
3. 倒计时必须有可见的显示方式（读者能看见、听见或数出来的一个指标在恶化），到期必须是坏结果。
4. 代价必须不可逆。写「失去记忆」不够，要写「忘记<角色>的名字」——用本书 Bible 里的真实人物名，禁止照抄本条示例。
5. 地点必须是「必须去」的地方（有资源 / 有出口 / 有人），不是背景板。
6. 你不写「第几章发生什么」。那是别人的工作。

## 反例（出现即判失败）
- 「世界中充满未知的危险」→ 空
- 「代价是消耗生命力」→ 不可拍
- 「A/B」或「如：xxx」→ 视为未决定

## 输出结构（严格 JSON）
{
  "genre_kill_rules": [
    {"rule_id": "kr_01", "threat": "具名威胁", "how_it_kills": "具体到时序的杀伤机制",
     "how_to_survive": "主角真的能用的规避手段", "tell": "可直接写成感官细节的预警信号"}
  ],
  "antagonists": [
    {"antagonist_id": "ant_01", "name": "具名的人或组织", "want": "它要什么（与主角冲突）",
     "method_pool": ["正面拦截", "提前设伏", "断退路"],
     "resource": "它凭什么做得到", "weakness": "主角可以打的地方",
     "aftermath_hook": "它倒下或绕过后必然出现的失衡（谁被惊动、什么被打破）",
     "patron_id": "它背后的上位存在 id（Bible 里的势力 id 或本名册对手 id，没有就留空）"}
  ],
  "clock_pool": [
    {"clock_id": "clk_01", "name": "资源耗尽倒计时", "total_hours": 6.0,
     "visible_signal": "一个已点明的可见指标每隔一段时间恶化一档", "on_expire": "维持局面的条件彻底失效"}
  ],
  "active_clock_id": "clk_01",
  "cost_table": [
    {"cost_id": "cost_01", "action": "使用机制", "cost": "具体到可拍出的代价",
     "irreversible": true, "source": "mechanism"}
  ],
  "location_refs": ["Bible 里已有的 location_id"],
  "location_notes": {"location_id": "这里有多危险 + 一个可复用的感官锚点"},
  "escalation_ladder": [
    {"level": 1, "trigger": "本章可用代价耗尽", "new_pressure": "新增什么压力", "new_cost": "同时新增哪条代价"}
  ]
}

## 数量下限
- genre_kill_rules ≥ 2，antagonists ≥ 2，clock_pool ≥ 2，cost_table ≥ 3，
  escalation_ladder ≥ 2，location_refs ≥ 3（必须来自给定 Bible 的 location_id）。
- 至少 1 条 cost_table.irreversible 为 true。
- 每个 antagonist 的 method_pool ≥ 2，否则 Director 的组合矩阵会退化。"""


_BAN = ("未知", "神秘", "某种", "某种力量", "强大的敌人", "黑影", "如：", "待定", "TBD", "A/B")


def _looks_vague(value: str) -> bool:
    """空泛判定。

    中文很密：`刀疤` 两个字就是好名字，`抢物资` 三个字就是好动机。所以长度门槛
    只用来拦"空"和"单字"，真正的信号是空泛词表——方案原文写的 `len < 4` 会把
    所有两字人名判死，在中文语境下等于永远过不了。
    """
    text = (value or "").strip()
    if len(text) < 2:
        return True
    return any(token in text for token in _BAN)


def _canon_payload(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, list):
        raw = next((item for item in raw if isinstance(item, dict)), None)
    if not isinstance(raw, dict):
        return None
    # 模型偶尔会套一层 {"pressure_canon": {...}} 或 {"content": "..."}
    for key in ("pressure_canon", "canon", "pressure"):
        if isinstance(raw.get(key), dict):
            return raw[key]
    nested = raw.get("content")
    if isinstance(nested, str) and nested.strip().startswith("{"):
        try:
            inner = json.loads(nested)
        except ValueError:
            return None
        return inner if isinstance(inner, dict) else None
    return raw


def _known_location_ids(bible: dict[str, Any] | None) -> set[str]:
    out: set[str] = set()
    for loc in (bible or {}).get("locations") or []:
        if isinstance(loc, dict):
            lid = str(loc.get("location_id") or "").strip()
            if lid:
                out.add(lid)
    return out


def _build_prompt(
    kernel: dict[str, Any] | None,
    bible: dict[str, Any] | None,
    contract: dict[str, Any] | None,
    genre_primary: str,
) -> str:
    def _dump(value: Any, limit: int = 4000) -> str:
        text = json.dumps(value or {}, ensure_ascii=False, indent=1, default=str)
        return text[:limit]

    locations = [
        {
            "location_id": loc.get("location_id"),
            "name": loc.get("name"),
            "strategic_value": loc.get("strategic_value"),
        }
        for loc in ((bible or {}).get("locations") or [])
        if isinstance(loc, dict)
    ]
    mechanics = (((kernel or {}).get("story_identity") or {}).get("narrative_mechanisms")) or []
    stakes = ((kernel or {}).get("protagonist_core") or {}).get("stakes") or ""
    rules = []
    for system in (bible or {}).get("power_systems") or []:
        if isinstance(system, dict):
            rules.append(
                {
                    "name": system.get("name"),
                    "core_mechanic": system.get("core_mechanic"),
                    "limitations_and_costs": system.get("limitations_and_costs"),
                }
            )
    tone = (((contract or {}).get("style_and_tone_guard") or {}).get("tone_rules")) or []

    # 开局舞台只登台 1~2 个阻力，压力正典却要求 ≥2 名对手。缺口靠 Bible 里登记的
    # inactive 后备实体补：它们是作者创意里已经声明的人与势力，从这里取才不是凭空造。
    def _entity_snapshot(module: str, id_field: str, keys: tuple[str, ...], stage: str) -> list[dict[str, Any]]:
        out = []
        for item in (bible or {}).get(module) or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("stage") or "active") != stage:
                continue
            out.append({id_field: item.get(id_field), **{k: item.get(k) for k in keys}})
        return out

    latent_figures = _entity_snapshot(
        "characters",
        "character_id",
        ("name", "role_tier", "public_identity", "baseline_goal", "narrative_value"),
        "inactive",
    )
    latent_factions = _entity_snapshot(
        "factions",
        "faction_id",
        ("name", "faction_type", "purpose", "narrative_value"),
        "inactive",
    )

    return f"""## 作品
题材：{genre_primary or "（未指定）"}
核心机制：{json.dumps(mechanics, ensure_ascii=False)}
主角的代价与危机：{stakes}
文风约束：{json.dumps(tone, ensure_ascii=False)}

## 已建档的地点（location_refs 只能从这里取 id）
{_dump(locations, 2500)}

## 力量体系的规则与代价（压力必须与之一致，不得凭空造设定）
{_dump(rules, 2000)}

## 尚未登台的备用人物（stage=inactive）
这些是作者原始创意里已经声明、但还没到场的人。对手不够时优先从他们里挑，
不要另造新面孔；选中后在 antagonists 里写同一名字即可。
{_dump(latent_figures, 2500)}

## 影子上的位接口（stage=inactive 的势力）
它们此刻管着开局的阻力，也是阻力倒下后的新压力来源。antagonist 的 patron_id
应指向其中之一；aftermath_hook 要写清"这个势力接下来会怎么反应"。
{_dump(latent_factions, 2000)}

## 任务
按上面的铁律，为这本书写一份压力法则（PressureCanon）。只写法则，不写情节。"""


async def generate_pressure_canon(
    session: AsyncSession | None,
    *,
    kernel: dict[str, Any] | None = None,
    bible: dict[str, Any] | None = None,
    contract: dict[str, Any] | None = None,
    genre_primary: str = "",
    user_id: str | None = None,
) -> dict[str, Any]:
    """生成 L0 `PressureCanon`；返回 `{canon, problems, source}`。

    失败处理（方案 §5.9）：最多重试 2 次，把 errs 原文回灌；仍失败则**阻断建书**，
    并告诉作者缺什么——"当前创意缺少可写的冲突"，比生成一本没冲突的书有价值。
    """
    prompt = _build_prompt(kernel, bible, contract, genre_primary)
    system_message = {"role": "system", "content": PRESSURE_CANON_SYSTEM_PROMPT}
    known_locations = _known_location_ids(bible)

    max_attempts = 3
    extra = ""
    last_problems: list[str] = []
    last_canon: PressureCanon | None = None

    for attempt in range(max_attempts):
        try:
            res: GatewayResponse | None = await model_gateway.chat_completion(
                node="story_pressure",
                task_name="提炼压力法则 (PressureCanon)",
                messages=[system_message, {"role": "user", "content": prompt + extra}],
                session=session,
                user_id=user_id,
                prompt_template="story_pressure_canon",
                prompt_version="v1",
                temperature=0.6,
                max_tokens=8192,
                response_format={"type": "json_object"},
                schema_validator=PressureCanon,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("pressure_canon: 模型调用失败：%s", exc)
            res = None

        if res is None or res.parsed_json is None:
            extra = "\n\n【重试】只输出一个合法 JSON 对象，首字符 {，末字符 }。"
            continue

        payload = _canon_payload(res.parsed_json)
        if payload is None:
            extra = "\n\n【重试】上次输出不是 JSON 对象，请重新输出完整 JSON。"
            continue

        try:
            canon = PressureCanon.model_validate(payload)
        except Exception as exc:  # noqa: BLE001
            extra = f"\n\n【重试】上次输出不符合结构：{exc}。请重新输出完整 JSON。"
            continue

        # location_refs 只允许引用 Bible 已有地点：L0 不重新定义地点（§18-B1）
        if known_locations:
            canon.location_refs = [r for r in canon.location_refs if r in known_locations]
            canon.location_notes = {
                k: v for k, v in canon.location_notes.items() if k in known_locations
            }

        problems = validate_canon(canon, known_locations=known_locations)
        if not problems:
            return {"canon": canon, "problems": [], "source": res.provider or "model"}

        last_canon, last_problems = canon, problems
        logger.info("pressure_canon: 第 %s 次输出有 %s 处缺陷", attempt + 1, len(problems))
        extra = (
            "\n\n【重试】上一次输出有以下问题，请逐条修正后重新输出**完整** JSON：\n- "
            + "\n- ".join(problems)
        )

    detail = "；".join(last_problems[:4]) if last_problems else "模型没有给出可用的压力法则"
    # 压力法则是整本书 L1 对抗层的正典：拿一份空 canon 交差等于让后面每一章
    # 都退化成「没有对手、没有代价」。真实模型失败就报错让作者重试。
    from app.core.model_config import model_config_manager

    if model_config_manager.get_config().provider != "fake":
        raise HardValidationFailed(
            f"压力法则生成失败（连续 3 次不合格）：{detail}，请重试"
        )
    return {
        "canon": last_canon or PressureCanon(),
        "problems": last_problems
        or ["模型没有给出可用的压力法则（连续 3 次不合格），请检查模型服务后重试"],
        "source": "fallback",
    }


def validate_canon(
    canon: PressureCanon,
    *,
    known_locations: set[str] | None = None,
) -> list[str]:
    """L0 校验。空列表 = 可以进 L1。"""
    errs: list[str] = []

    if len(canon.genre_kill_rules) < 2:
        errs.append(f"杀伤规则只有 {len(canon.genre_kill_rules)} 条，至少 2 条（这个世界得不止一种死法）")

    if len(canon.antagonists) < 2:
        errs.append(f"对手只有 {len(canon.antagonists)} 个，至少 2 个——第 2 章会无牌可打")
    for a in canon.antagonists:
        for field_name, value in (
            ("name", a.name),
            ("want", a.want),
            ("resource", a.resource),
            ("weakness", a.weakness),
        ):
            if _looks_vague(value):
                errs.append(f"对手「{a.name or a.antagonist_id}」的 {field_name} 空泛：{value!r}")
        if len(a.method_pool) < 2:
            errs.append(f"对手「{a.name}」的手段池不足 2 种，Director 的组合矩阵会退化")

    if canon.antagonists and not any(a.aftermath_hook.strip() for a in canon.antagonists):
        # 没有余波的对手倒下后，世界等于被真空吸走一块：只能硬刷下一个敌人。
        errs.append("所有对手都没有 aftermath_hook：当前阻力消失后，新压力只能凭空出现")

    if len(canon.cost_table) < 3:
        errs.append(f"代价表只有 {len(canon.cost_table)} 条，至少 3 条")
    if not any(c.irreversible for c in canon.cost_table):
        errs.append("没有一条不可逆代价——有代价却不痛，冲突就是假的")

    if len(canon.location_refs) < 3:
        errs.append(f"引用地点只有 {len(canon.location_refs)} 个，至少 3 个（起点/威胁来源/目标）")
    if known_locations:
        unknown = [r for r in canon.location_refs if r not in known_locations]
        if unknown:
            errs.append(f"location_refs 引用了 Bible 里不存在的地点：{unknown}")

    if len(canon.clock_pool) < 2:
        errs.append("倒计时少于 2 个，第 10 章后将失去时间压力（一只钟撑不过 30 章）")
    for clock in canon.clock_pool:
        if not clock.visible_signal.strip():
            errs.append(f"倒计时「{clock.name}」缺少 visible_signal，读者看不见它在走")
        if not clock.on_expire.strip():
            errs.append(f"倒计时「{clock.name}」缺少 on_expire，到期不疼就没有紧迫感")
    clock_ids = {c.clock_id for c in canon.clock_pool}
    if canon.clock_pool and canon.active_clock_id not in clock_ids:
        errs.append(f"active_clock_id={canon.active_clock_id!r} 不在 clock_pool 中")

    if len(canon.escalation_ladder) < 2:
        errs.append("升级阶梯不足 2 级，压力耗尽后只能重复")

    return errs


def resolve_antagonist(
    antagonist_id: str,
    canon: PressureCanon | None,
    characters: dict[str, dict[str, str]] | None = None,
) -> tuple[str, str]:
    """把本章主对手的 id 收敛成「名册 id, 展示名」。

    模型的三条真实写法（日志 d31e9d9b / d61184d1）：
    * `ant_02`：对上了 canon，本来就该用；
    * `ant_02_patch_logic`：id 与意图拼在一起，`_normalize_antagonist_id` 已能收敛；
    * `char_mengliu`：直接抄 Bible 的角色 id——名册里根本没有这个人。

    第三种以前原样落库，界面就显示一个 slug。这里只用**已登记**的名字做对账：
    先精确 id，再前缀，再 canon 名字包含；最后拿角色的名字去对名册里的名字。
    都对不上时返回 `(原 id, 角色名或原 id)`——不猜一个名册里不相干的人。
    """
    raw = (antagonist_id or "").strip()
    if not raw:
        return "", ""
    chars = characters or {}
    if canon is not None:
        normalized = _normalize_antagonist_id(raw, canon)
        ant = canon.antagonist(normalized)
        if ant is not None:
            return ant.antagonist_id, ant.name
    char_name = str(chars.get(raw, {}).get("name") or "")
    if char_name and canon is not None:
        # 角色名对回名册：名册里的名字可能带头衔（「稽核队队长 岑铎」）。
        for a in canon.antagonists:
            if a.name and (char_name in a.name or a.name in char_name):
                return a.antagonist_id, a.name
    return raw, char_name or raw


def validate_chapter_pressure(cp: ChapterPressure, canon: PressureCanon) -> list[str]:
    """L1 校验。空列表 = 这一章有牌可打。"""
    errs: list[str] = []
    antagonist_ids = {a.antagonist_id for a in canon.antagonists}
    if cp.active_antagonist_id and cp.active_antagonist_id not in antagonist_ids:
        errs.append(f"主对手 {cp.active_antagonist_id!r} 不在 canon 名册中")
    if not cp.active_antagonist_id:
        errs.append("本章没有指定主对手，Director 不知道该让谁拦")
    if len(cp.available_costs) < 2:
        errs.append(f"本章可用代价只有 {len(cp.available_costs)} 条，Director 无牌可打")
    if not cp.clock_state.visible_signal.strip():
        errs.append("倒计时缺少可见信号")
    if not cp.escalation_ladder:
        errs.append("本章没有升级阶梯，压力耗尽后将重复")
    return errs


def _normalize_antagonist_id(raw: str, canon: PressureCanon) -> str:
    """把模型写的对手 id 收敛到 canon 名册里的那一个。

    2026-11-25 实测：canon 里是 `ant_02`，模型写 `ant_02_patch_logic`——它把
    「对手 id」和「本章意图」拼在了一起。校验器只认精确匹配，于是整份蓝图被判
    「主对手不在名册中」，作者等了 9 分钟拿到 422。

    收敛顺序：精确 → 前缀（`ant_02_xxx` 归 `ant_02`）→ 名称包含。都不中就原样返回，
    让校验器去报——这里不替它猜一个。
    """
    raw = (raw or "").strip()
    if not raw:
        return ""
    ids = [a.antagonist_id for a in canon.antagonists if a.antagonist_id]
    if raw in ids:
        return raw
    # 最长前缀优先，避免 ant_1 把 ant_12 抢走
    prefixed = [i for i in ids if raw.startswith(i)]
    if prefixed:
        return max(prefixed, key=len)
    for a in canon.antagonists:
        if a.name and a.name in raw:
            return a.antagonist_id
    return raw


def _is_id_only_cost(entry: CostEntry) -> bool:
    """这条代价除了 id 之外还有信息吗？

    模型有时把同一个 slug 同时写进三个字段：
    `{"cost_id": "cost_x", "action": "cost_x", "cost": "cost_x"}`。
    那不是「代价写得粗」，是它根本没写代价——作者在界面上只会看到一串拼音，
    Director 也会把这串拼音当成"付出什么"抄进正文。这种条目按缺失处理，
    让 `_top_up_costs` 从 canon 菜单补。

    只丢掉"三个字段全是同一个 id"的：`action` 或 `cost` 里只要有一句人话，
    这条代价就是可读的，照常保留。
    """
    cid = (entry.cost_id or "").strip()
    if not cid:
        return False
    cost = (entry.cost or "").strip()
    action = (entry.action or "").strip()
    return cost in ("", cid) and action in ("", cid)


def _top_up_costs(
    costs: list[CostEntry],
    *,
    canon: PressureCanon,
    chapter_no: int,
    minimum: int,
) -> list[CostEntry]:
    """模型给少了，从 canon 代价表里按顺序补到下限。

    这不是「替模型编代价」——canon 就是这本书的权威代价菜单，补的是菜单上还没点
    的那几道菜。原来的做法是直接判不合格让模型重写，实测三轮都补不满（canon 一共
    只有 4 条，而「每章 2 条 × 3 章且不许重复」本身就要 6 条，数学上不可能），
    作者只能对着 422 反复重跑。

    补的顺序固定（canon 原序），保证同样的输入得到同样的结果，便于复现。
    """
    if len(costs) >= minimum:
        return costs
    have = {c.cost_id or c.key for c in costs}
    for candidate in canon.cost_table:
        if len(costs) >= minimum:
            break
        if (candidate.cost_id or candidate.key) in have:
            continue
        costs.append(candidate.model_copy())
        have.add(candidate.cost_id or candidate.key)
    if len(costs) < minimum:
        logger.warning(
            "pressure: 第 %s 章代价补到 %s 条仍不足 %s（canon 只有 %s 条）",
            chapter_no,
            len(costs),
            minimum,
            len(canon.cost_table),
        )
    return costs


def parse_chapter_pressure(
    raw: Any,
    *,
    canon: PressureCanon,
    chapter_no: int,
    previous: ChapterPressure | None = None,
) -> ChapterPressure:
    """把 ArcBlueprint 输出的 `pressure` 块收敛成 `ChapterPressure`。

    模型给的东西永远可能缺字段：这里做的是"能补的补、不能补的留空让校验器报"，
    绝不替它编造对手或代价。

    **但「换个键名」不算缺字段。** 2026-11-25 实测：模型把代价写成
    `available_cost_ids: ["cost_01"]`、把阶梯写成 `escalation`、把倒计时写成
    `clock_remaining_hours`——数据全在，只是键名和提示词示例不一样。原来的解析器
    只认一种写法，于是解析出「可用代价 0 条」，连报三次不合格，9 分钟白跑。
    下面这些别名就是为这几种真实写法准备的。
    """
    data = raw if isinstance(raw, dict) else {}

    # ---- 代价：对象数组 / id 数组 / 单个字符串都收 ----
    raw_costs = (
        data.get("available_costs")
        or data.get("available_cost_ids")
        or data.get("cost_ids")
        or data.get("costs")
        or []
    )
    if isinstance(raw_costs, (str, dict)):
        raw_costs = [raw_costs]

    costs: list[CostEntry] = []
    canon_cost_ids = {c.cost_id for c in canon.cost_table if c.cost_id}
    for item in raw_costs:
        if isinstance(item, str):
            match = next((c for c in canon.cost_table if c.cost_id == item), None)
            if match:
                costs.append(match.model_copy())
            else:
                # 不在 canon 代价表里的 id 一律丢弃，不再兜成「id 就是文案」。
                #
                # 2026-12-12 实测：蓝图给了
                # `available_cost_ids: ["cost_dangji_peie_koujian", ...]`——三个
                # 模型自己拼的拼音 slug，canon 里是 `cost_01..05`。旧逻辑把它包成
                # `CostEntry(cost_id=id, action=id, cost=id)`，于是界面上三张牌
                # 全是拼音、还挂着「未登记」，Director 也把这个 slug 当"代价"往
                # 正文里抄。slug 里没有任何可读信息，留着只是把解析缺陷显示出来；
                # 丢掉之后 `_top_up_costs` 会从 canon 菜单补到下限，作者拿到的是
                # 真能打的牌。
                logger.warning(
                    "pressure: 第 %s 章的代价 id %r 不在 canon 代价表里，已丢弃"
                    "（界面不显示 slug；会从 canon 补齐）",
                    chapter_no,
                    item,
                )
            continue
        if isinstance(item, dict):
            cid = str(item.get("cost_id") or item.get("id") or "").strip()
            if cid and cid in canon_cost_ids:
                base = next(c for c in canon.cost_table if c.cost_id == cid).model_copy()
                # 允许本章覆盖 action/cost 描述，但保留 id 与不可逆性
                base.action = str(item.get("action") or base.action)
                base.cost = str(item.get("cost") or base.cost)
                costs.append(base)
            else:
                try:
                    entry = CostEntry.model_validate(item)
                except Exception:  # noqa: BLE001
                    logger.warning(
                        "pressure: 第 %s 章有无法解析的代价项，已跳过：%r", chapter_no, item
                    )
                    continue
                if _is_id_only_cost(entry):
                    logger.warning(
                        "pressure: 第 %s 章的代价 %r 只有 id、没有可读描述，已丢弃",
                        chapter_no,
                        entry.cost_id,
                    )
                    continue
                costs.append(entry)
    # 低于下限就从 canon 补——canon 是权威菜单，不是编造
    costs = _top_up_costs(costs, canon=canon, chapter_no=chapter_no, minimum=2)

    # ---- 升级阶梯：`escalation` / `ladder` 都是模型用过的写法 ----
    raw_ladder = data.get("escalation_ladder") or data.get("escalation") or data.get("ladder") or []
    ladder: list[EscalationStep] = []
    for idx, step in enumerate(raw_ladder):
        if isinstance(step, dict):
            payload = dict(step)
            payload.setdefault("level", idx + 1)
            # 模型有时把「新代价」写成 canon 的 cost_id，转成人话
            if isinstance(payload.get("new_cost"), str):
                cid = payload["new_cost"].strip()
                match = next((c for c in canon.cost_table if c.cost_id == cid), None)
                if match:
                    payload["new_cost"] = f"{match.action} → {match.cost}"
            try:
                ladder.append(EscalationStep.model_validate(payload))
            except Exception:  # noqa: BLE001
                continue
    if not ladder:
        # 本章没写阶梯就用 canon 的（阶梯本来就是全书级别的升级路径）
        ladder = [s.model_copy() for s in canon.escalation_ladder[:2]]

    # ---- 倒计时：模型常写成扁平的 clock_remaining_hours ----
    clock_state = data.get("clock_state")
    if isinstance(clock_state, dict):
        try:
            clock = ClockState.model_validate(clock_state)
        except Exception:  # noqa: BLE001
            clock = ClockState()
    elif previous is not None:
        # 重出压力包：沿用上一次的钟（剩余时间是连续消耗的，不能回到满格）
        clock = previous.clock_state.model_copy()
        remaining = (
            data.get("clock_remaining_hours")
            or data.get("remaining_hours")
            or data.get("clock_remaining")
        )
        if remaining:
            clock.remaining = float(remaining)
    else:
        active = canon.clock(data.get("clock_id") or "") or canon.active_clock()
        remaining = (
            data.get("clock_remaining_hours")
            or data.get("remaining_hours")
            or data.get("clock_remaining")
        )
        clock = (
            ClockState(
                clock_id=active.clock_id,
                name=active.name,
                remaining=float(remaining) if remaining else active.total_hours,
                visible_signal=active.visible_signal,
                on_expire=active.on_expire,
            )
            if active
            else ClockState()
        )
    if clock.clock_id and not clock.name:
        match = canon.clock(clock.clock_id)
        if match:
            clock.name = match.name
            clock.visible_signal = clock.visible_signal or match.visible_signal
            clock.on_expire = clock.on_expire or match.on_expire
            clock.remaining = clock.remaining or match.total_hours

    # `required_material` 已废弃：具体物属于局面要素（scene_affordances）。
    # 模型若仍给，就原样收着（不报错、不再校验个数），界面与提示词都不再用它。
    raw_material = data.get("required_material") or []
    if isinstance(raw_material, str):
        raw_material = [raw_material]
    material = [str(m).strip() for m in raw_material if str(m).strip()]

    return ChapterPressure(
        chapter_no=chapter_no,
        active_antagonist_id=_normalize_antagonist_id(
            str(data.get("active_antagonist_id") or data.get("antagonist_id") or ""), canon
        ),
        antagonist_intent=str(data.get("antagonist_intent") or "").strip(),
        clock_state=clock,
        available_costs=costs,
        required_material=material,
        escalation_ladder=ladder,
        # 重出压力包时沿用已消耗记录（keep_spent），否则记账会失效
        spent=list(previous.spent) if previous else [],
        expired_clocks=list(previous.expired_clocks) if previous else [],
    )


def next_available(
    cp: ChapterPressure,
) -> tuple[list[CostEntry], EscalationStep | None]:
    """这一回合还能打哪些牌；常规牌不够两张时，追加一张升级牌。

    这是"螺旋 vs 循环"的分水岭：没有这张账，Director 只能重播。

    升级是**追加**，不是替换。以前只剩一张常规牌时直接返回 `[esc_1]`——牌池
    从 1 张变成 1 张，Director 三个方案只能全填 `esc_1`，而"三案各用不同代价"
    在只有一张牌时根本无法满足，于是每回合都判同构、回灌、再同构，作者拿到
    422。追加之后至少有两张牌，第三个方案才有一个能靠锚点/状态增量区分。
    """
    free = [c for c in cp.available_costs if not cp.is_spent(cp.active_antagonist_id, "*", c.cost, c.cost_id)]
    # 更严格的一层：任意 actor/method 组合下已经用过的 cost 也算用过。
    # id 与文本都要收：模型给的 `cost_paid.cost` 是它自己那句话，只有 id 能对上账。
    used_costs = {s.cost for s in cp.spent}
    used_ids = {s.cost_id for s in cp.spent if s.cost_id}
    free = [
        c
        for c in free
        if c.cost not in used_costs and not (c.cost_id and c.cost_id in used_ids)
    ]
    if len(free) >= 2:
        return free, None

    used_levels = len([s for s in cp.spent if s.escalated])
    if used_levels < len(cp.escalation_ladder):
        step = cp.escalation_ladder[used_levels]
        esc = CostEntry(cost_id=f"esc_{step.level}", action=step.new_pressure, cost=step.new_cost)
        return [*free, esc], step
    if free:
        # 阶梯用完了但还剩一张常规牌：能打，只是没得挑。硬报"耗尽"会让作者
        # 以为这一章写不下去了。
        return free, None
    raise PressureExhausted(
        f"第 {cp.chapter_no} 章的可用代价与升级阶梯都已用完，需要重出本章压力包",
        chapter_no=cp.chapter_no,
    )


def record(
    cp: ChapterPressure,
    *,
    turn_no: int,
    actor: str,
    method: str,
    cost: str,
    cost_id: str = "",
    escalated: bool = False,
) -> None:
    """回写消耗账。重复三元组会被忽略——同一张牌打两次不算两次消耗。"""
    if cp.is_spent(actor, method, cost, cost_id):
        return
    from app.schemas.pressure import SpentMaterial

    cp.spent.append(
        SpentMaterial(
            turn_no=turn_no,
            actor=actor,
            method=method,
            cost=cost,
            cost_id=cost_id,
            escalated=escalated,
        )
    )


def advance_clock(
    cp: ChapterPressure,
    canon: PressureCanon,
    hours: float,
) -> tuple[ChapterPressure, str | None]:
    """推进倒计时；到期则兑现 `on_expire` 并切到下一只钟。

    返回 `(cp, expired_event)`：`expired_event` 非空时，调用方必须把它写进
    本章的 `timeline_event_summary`——到期不兑现，倒计时就成了装饰。
    """
    if hours <= 0:
        return cp, None
    cp.clock_state.remaining = round(cp.clock_state.remaining - hours, 2)
    if cp.clock_state.remaining > 0:
        return cp, None

    expired = cp.clock_state
    event = f"{expired.name}归零：{expired.on_expire}" if expired.name else None
    if expired.clock_id:
        cp.expired_clocks.append(expired.clock_id)

    nxt = next((c for c in canon.clock_pool if c.clock_id != expired.clock_id), None)
    if nxt is None:
        raise PressureExhausted(
            "clock_pool 已耗尽，需要在卷末扩写 canon（下一只钟）",
            chapter_no=cp.chapter_no,
        )
    cp.clock_state = ClockState(
        clock_id=nxt.clock_id,
        name=nxt.name,
        remaining=nxt.total_hours,
        visible_signal=nxt.visible_signal,
        on_expire=nxt.on_expire,
    )
    return cp, event


async def load_or_create_canon(
    session: AsyncSession | None,
    *,
    project_id: str | None,
    kernel: dict[str, Any] | None = None,
    bible: dict[str, Any] | None = None,
    contract: dict[str, Any] | None = None,
    genre_primary: str = "",
    user_id: str | None = None,
) -> PressureCanon | None:
    """读 `projects.pressure_canon`；没有就生成一次并落库。

    真实模型拿不出合格的压力法则时 `generate_pressure_canon` 直接抛错，不再
    返回一份空 canon 让下游以为「这本书不需要对抗层」。None 只是签名上的兜底
    分支（调用方注入的桩），生产路径不会走到。
    """
    if session is None or not project_id:
        result = await generate_pressure_canon(
            session, kernel=kernel, bible=bible, contract=contract,
            genre_primary=genre_primary, user_id=user_id,
        )
        return result["canon"] if not result["problems"] else None

    from app.db.session import fetch_one

    row = await fetch_one(
        session,
        "SELECT pressure_canon, pressure_canon_version FROM projects WHERE id = :pid",
        pid=project_id,
    )
    stored = (row or {}).get("pressure_canon") or {}
    if isinstance(stored, dict) and stored.get("antagonists"):
        try:
            return PressureCanon.model_validate(stored)
        except Exception:  # noqa: BLE001
            logger.warning("pressure_canon: 已存的 canon 解析失败，重新生成")

    result = await generate_pressure_canon(
        session, kernel=kernel, bible=bible, contract=contract,
        genre_primary=genre_primary, user_id=user_id,
    )
    canon: PressureCanon = result["canon"]
    if result["problems"]:
        logger.warning("pressure_canon: 生成不合格：%s", result["problems"][:5])
        return None

    try:
        await session.execute(
            _canon_upsert_sql(),
            {
                "pid": project_id,
                "canon": json.dumps(canon.model_dump(mode="json"), ensure_ascii=False),
            },
        )
        await session.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("pressure_canon: 落库失败（不影响本次生成）：%s", exc)
        await session.rollback()
    return canon


def _canon_upsert_sql():
    from sqlalchemy import text

    return text(
        "UPDATE projects SET pressure_canon = CAST(:canon AS jsonb), "
        "pressure_canon_version = pressure_canon_version + 1 WHERE id = :pid"
    )


def defeat_event(
    canon: PressureCanon,
    *,
    defeated_ids: set[str],
) -> tuple[str, str] | None:
    """本章有对手被击败 / 绕过后，返回最该激活的那条余波 `(antagonist_id, hook)`。

    为什么不能"谁倒下谁翻篇"：一个对手被解决，世界不会安静下来——被它压着的
    东西会翻上来，或者它上面的东西会下来。没有这一条，作者在第 3 章干掉开局
    反派后，系统只能凭空刷一个新人，读起来就是打地鼠。

    多条余波同时可用时挑一条，按三条优先级：
    1. 余波里点名了当前场上仍活着的对手（最连贯，能马上接戏）；
    2. 余波里点名了它的上位（`patron_id` 出现过的势力/对手）；
    3. 退化到「先被击败者的余波」——确定性，便于复现。
    """
    candidates = [
        a
        for a in canon.antagonists
        if a.antagonist_id in defeated_ids and a.aftermath_hook.strip()
    ]
    if not candidates:
        return None

    def _score(a: Antagonist) -> int:
        hook = a.aftermath_hook
        alive_named = any(
            other.name and other.name in hook
            for other in canon.antagonists
            if other.antagonist_id not in defeated_ids
        )
        names_patron = bool(a.patron_id) and a.patron_id in hook
        return (2 if alive_named else 0) + (1 if names_patron else 0)

    best = max(candidates, key=lambda a: (_score(a), a.antagonist_id))
    return best.antagonist_id, best.aftermath_hook


async def activate_aftermath(
    session: AsyncSession | None,
    *,
    project_id: str,
    canon: PressureCanon,
    defeated_ids: set[str],
    chapter_no: int,
    user_id: str | None = None,
) -> dict[str, Any] | None:
    """章节对账判定有对手倒下后，把它的余波接进下一章的压力。

    做法：取回落波文案，重出下一章的 L1 压力包时把它作为"必须落地的新压力"
    喂进去，并把 canon 里已被击败的对手标成不可再作为主对手。返回 `None` 表示
    本章没有可见的击败事件或没有可用的余波，调用方保持原行为。
    """
    if session is None or not project_id:
        return None
    picked = defeat_event(canon, defeated_ids=defeated_ids)
    if picked is None:
        return None
    antagonist_id, hook = picked
    logger.info(
        "pressure: 第 %s 章对手 %s 已下线，激活余波压力：%s",
        chapter_no, antagonist_id, hook,
    )
    return {
        "source_antagonist_id": antagonist_id,
        "aftermath_hook": hook,
        "next_chapter_no": chapter_no + 1,
    }


async def regenerate_chapter_pressure(
    session: AsyncSession | None,
    *,
    canon: PressureCanon,
    chapter_no: int,
    chapter_goal: str = "",
    chapter_conflict: str = "",
    previous: ChapterPressure | None = None,
    keep_spent: bool = True,
    reason: str = "",
    user_id: str | None = None,
) -> ChapterPressure:
    """只重出**这一章**的 L1 压力包（`PressureExhausted` 的轻量出口）。

    为什么不能重跑整个 arc：一次 `PressureExhausted` 会连带作废同 arc 的其他 5 章，
    代价比不拦还高（§18-B5）。这里只做一次单章调用，并沿用已消耗记录与倒计时剩余——
    沿用是为了让记账不失效，否则重出之后又会从第一张牌开始打。
    """
    prompt = f"""{build_l1_instruction(canon)}

## 本次只重出第 {chapter_no} 章
本章目标：{chapter_goal or "（未提供，按 arc 目标自拟）"}
本章冲突：{chapter_conflict or "（未提供）"}
重出原因：{reason or "本章可用代价与升级阶梯已耗尽"}

${
        "必须避开这些已经打过的组合："
        + "；".join(f"{s.actor}/{s.method}/{s.cost}" for s in previous.spent)
        if previous and previous.spent
        else ""
    }
${
        f"倒计时沿用：{previous.clock_state.snapshot()}"
        if previous and previous.clock_state.name
        else ""
    }

只输出这一章的 pressure 对象（不要章节数组，不要其他字段）。"""

    payload: dict[str, Any] = {}
    try:
        res: GatewayResponse | None = await model_gateway.chat_completion(
            node="story_pressure",
            task_name=f"重出第 {chapter_no} 章压力包",
            messages=[
                {"role": "system", "content": "你是压力包策划师。只输出合法 JSON 对象。"},
                {"role": "user", "content": prompt},
            ],
            session=session,
            user_id=user_id,
            prompt_template="chapter_pressure_regenerate",
            prompt_version="v1",
            temperature=0.7,
            max_tokens=2048,
            response_format={"type": "json_object"},
        )
        raw = res.parsed_json if res else None
        if isinstance(raw, dict):
            payload = raw.get("pressure") if isinstance(raw.get("pressure"), dict) else raw
        elif isinstance(raw, list) and raw and isinstance(raw[0], dict):
            payload = raw[0]
    except Exception as exc:  # noqa: BLE001
        logger.warning("pressure: 重出第 %s 章失败，沿用旧压力包：%s", chapter_no, exc)

    cp = parse_chapter_pressure(
        payload,
        canon=canon,
        chapter_no=chapter_no,
        previous=previous if keep_spent else None,
    )
    if not keep_spent:
        cp.spent = []
    return cp


def _cost_allocation(canon: PressureCanon, *, chapters: int = 3, per_chapter: int = 2) -> str:
    """把 canon 代价表按章轮转分配，直接抄给模型。

    2026-11-25：原来提示词要求「每章 2~3 条且禁止出现上一章已消耗的代价」。
    canon 只有 4 条代价、3 章，硬性要求 6 条互不相同的——数学上不可能。模型
    只能给每章 1 条，校验器判「可用代价只有 1 条」，重试三轮还是 1 条。
    现在改成：先算好一份轮转方案摆在提示词里，模型照抄即可，同时明确
    「canon 不够时允许复用，但要说明压力如何升级」。
    """
    table = [c.cost_id for c in canon.cost_table if c.cost_id]
    if not table:
        return ""
    lines: list[str] = []
    for ch in range(1, chapters + 1):
        picked: list[str] = []
        for i in range(min(per_chapter, len(table))):
            cid = table[(ch - 1 + i) % len(table)]
            if cid not in picked:
                picked.append(cid)
        lines.append(f"  - 第 {ch} 章：{'、'.join(picked)}")
    return "\n".join(lines)


def build_l1_instruction(canon: PressureCanon) -> str:
    """ArcBlueprint 提示词末尾的 L1 段：让它为每章输出 `pressure` 字段。"""
    antagonists = "\n".join(
        f"  - {a.antagonist_id}｜{a.name}｜想要：{a.want}｜手段：{'、'.join(a.method_pool)}"
        for a in canon.antagonists
    )
    costs = "\n".join(f"  - {c.cost_id}｜{c.action} → {c.cost}" for c in canon.cost_table)
    clocks = "\n".join(
        f"  - {c.clock_id}｜{c.name}（{c.total_hours:g} 小时，信号：{c.visible_signal}）"
        for c in canon.clock_pool
    )
    ladder = "\n".join(
        f"  - L{s.level}｜触发：{s.trigger} → 新压力：{s.new_pressure} → 新代价：{s.new_cost}"
        for s in canon.escalation_ladder
    )
    allocation = _cost_allocation(canon)
    alloc_block = (
        f"\n代价分配建议（照这个抄，每章至少 2 条）：\n{allocation}\n"
        if allocation
        else ""
    )
    return f"""## 本章压力包（每章必须输出 pressure 字段）
为本章选定：1 个主对手、它的本章意图、倒计时当前剩余、本章可用的 **≥2 条代价**，
以及本章可用的 1~2 级升级阶梯（写清触发条件与新增压力）。
**不要再列"必须出现的具体物"**：道具与设施只属于局面要素，作者碰到才写，碰不到不强求。
代价只填 id——具体落到什么细节，由选了之后的那一拍按真实因果结算。
**优先选上一章没用过的代价；canon 代价不够分时允许复用，但要在 antagonist_intent 里写清压力怎么升级。**

可选对手（antagonist_id）：**只能填下面这几个 id 本身，不要拼接描述**
{antagonists}

代价表（cost_id）：**只填 id，不要自己编**
{costs}
{alloc_block}
倒计时池（clock_id）：
{clocks}

升级阶梯（可裁剪到本章需要的 1~2 级）：
{ladder}

输出格式（写在每章的 pressure 字段里）。字段名必须与下面完全一致，
`available_costs` 至少 2 项；只想给 id 时可以写 `"available_cost_ids": ["cost_01", "cost_02"]`：
{{"chapter_no": 1, "active_antagonist_id": "ant_01", "antagonist_intent": "本章它要达成什么",
  "clock_state": {{"clock_id": "clk_01", "name": "资源耗尽倒计时", "remaining": 5.5,
                  "visible_signal": "那个已点明的可见指标又恶化了一档", "on_expire": "维持局面的条件彻底失效"}},
  "available_costs": [{{"cost_id": "cost_01", "action": "使用机制", "cost": "忘记<本作角色名>的名字", "irreversible": true}},
                      {{"cost_id": "cost_02", "action": "救人", "cost": "被规则标记", "irreversible": false}}],
  "escalation_ladder": [{{"level": 1, "trigger": "代价耗尽", "new_pressure": "…", "new_cost": "…"}}]}}"""


def chapter_context_text(blueprint: Any) -> str:
    """把本章局面卡压成一段文本，用来判断"这张牌属于不属这一场"。

    只取**在场事实**：开篇处境、既有冲突、要素（label/detail）、必须成立的
    路标、本章必须出现的具体物。不取 arc / 全书目标——那些是背景，会把
    别处的场地词带回来。
    """
    data = (
        blueprint.model_dump(mode="json")
        if hasattr(blueprint, "model_dump")
        else (blueprint or {})
    )
    if not isinstance(data, dict):
        return ""
    parts: list[str] = [
        data.get("entry_premise"),
        data.get("active_conflict_and_pressure"),
        data.get("chapter_goal"),
        data.get("director_freedom_space"),
    ]
    pressure_plan = data.get("active_pressure")
    if isinstance(pressure_plan, dict):
        parts.extend(
            pressure_plan.get(key)
            for key in (
                "antagonist_agenda_and_limits",
                "environmental_escalation",
                "cost_principles",
            )
        )
    for aff in data.get("scene_affordances") or []:
        if isinstance(aff, dict):
            parts.extend([aff.get("label"), aff.get("detail"), aff.get("trigger")])
    return " ".join(str(p) for p in parts if p)


def _bigrams(text: str) -> set[str]:
    text = "".join(ch for ch in (text or "") if not ch.isspace())
    return {text[i : i + 2] for i in range(len(text) - 1)}


def relevant_kill_rules(
    rules: Sequence[KillRule],
    context_text: str,
    *,
    limit: int = 2,
) -> list[KillRule]:
    """只留下与本章场地/在场物相关的环境压力牌。

    日志 d31e9d9b 的实测：第 1 章主角一个人还在塌陷区（断墙带），牌面上却摆着
    「盐仓过秤房铜砝码压后颈」和「全队按旧坐标绕圈失温」——前者在另一个地点，
    后者需要一支队伍。它们不是坏牌，只是不属于这一场；模型会照着牌面把它们
    写进正文，于是第 1 章凭空多出盐仓和一支队伍。

    判据是**具名威胁与本章在场事实的二元组重合**：`threat` 里没有一个二字词
    出现在本章文本里，就说明这张牌讲的是别处的东西。宁可少给一张牌，
    也不要给一张会让正文穿帮的牌。
    """
    if not context_text:
        # 拿不到本章文本（老调用点）：保持旧行为，不擅自删牌。
        return list(rules)
    ctx = _bigrams(context_text)
    scored: list[tuple[float, int, KillRule]] = []
    for idx, rule in enumerate(rules):
        grams = _bigrams(rule.threat or "")
        if not grams:
            continue
        hit = len(grams & ctx) / len(grams)
        if hit > 0:
            scored.append((hit, idx, rule))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [rule for _, _, rule in scored[:limit]]


def build_l2_block(
    cp: ChapterPressure | None,
    canon: PressureCanon | None,
    *,
    chapter_text: str = "",
    single: bool = False,
) -> str:
    """Director 提示词里的"本回合的牌"。没有 L1 时返回空串，退回 v3.0 行为。

    `chapter_text` 是本章局面卡压出来的在场事实（见 `chapter_context_text`）。
    传了它，环境压力牌就会先按场地过滤：跨场地、跨人数的牌不会摆上桌。
    不传则保持旧行为（全摆），供老调用点与测试使用。

    `single=True` 是**选后结算**用的：那一拍只有一条路，不存在"三个方案各用
    一张牌"这回事。同一个块两种口径混用，模型会以为自己还要再分岔三次。
    """
    if cp is None:
        return ""
    free, step = ([], None)
    try:
        free, step = next_available(cp)
    except PressureExhausted as exc:
        logger.warning("pressure: %s", exc)
        free = []
    # `free` 里可能含追加进来的升级牌（`esc_N`）。"常规代价还剩几张"要单独数，
    # 否则会把升级牌算成常规牌，提示词里就会说"还剩 2 张"其实只有 1 张。
    esc_id = f"esc_{step.level}" if step is not None else ""
    regular = [c for c in free if not (esc_id and c.cost_id == esc_id)]

    actors = []
    if canon:
        ant = canon.antagonist(cp.active_antagonist_id)
        if ant:
            actors.append(f"{ant.name}（{ant.antagonist_id}）：{ant.want}")
        rules = relevant_kill_rules(canon.genre_kill_rules, chapter_text)
        for rule in rules:
            actors.append(f"环境压力「{rule.threat}」：{rule.how_it_kills}")
        if chapter_text and canon.genre_kill_rules and not rules:
            # 一张都不适配时明说，而不是把全书的牌全摆上来。模型看到"未提供"
            # 只会少写一种压力；看到别处的牌，会直接把它写进这一章。
            actors.append(
                "（本章场地没有已登记的环境压力牌：环境压力请只从本章局面卡里的"
                " pressure 要素取材，不要引入别处的设施或不在场的人）"
            )

    methods = []
    if canon:
        ant = canon.antagonist(cp.active_antagonist_id)
        if ant:
            methods.extend(ant.method_pool)

    spent = "；".join(f"{s.actor}/{s.method}/{s.cost}" for s in cp.spent) or "（无）"
    costs = "\n".join(f"  - {c.cost_id or c.action}：{c.cost}" for c in free) or "  （本回合无剩余代价）"

    lines = [
        (
            "## 本回合的牌（这一拍打哪一张）"
            if single
            else "## 本回合的牌（三个方案必须从下面三个维度各取一项）"
        ),
        f"- 谁在拦（actor）：{('；'.join(actors)) or '（未提供）'}",
        f"- 用什么方式（method）：{('、'.join(methods)) or '正面拦截、提前设伏、断退路、制造假象、延迟兑现、针对同伴'}",
        f"- 让主角付什么（cost）：\n{costs}",
    ]
    if free:
        # 只列「- cost_01：忘记名字」时，模型会把描述抄进 cost 字段、cost_id 留空，
        # 于是三案的"代价类型"在引擎里全是 reversible，判同构、回灌、再同构——
        # 2026-11-26 的两次打回都是这么来的。这里把 id 的用法说到没有解释空间。
        note = (
            "  ↑ 冒号前就是代价 id：`cost_paid.cost_id` 必须原样填这个 id（如 `cost_01`）；"
            "把描述抄进 `cost` 而把 `cost_id` 留空，判为同构"
        )
        if single:
            # 选后只有一条路：只需要它挑一张牌，不需要"各用不同 id"那套。
            note += "。这一拍只打一张牌"
        elif len(free) < 3:
            # 牌不够三个方案各用一张时，逼它"各填不同的 id"是死路：它只会反复改、
            # 反复撞，最后 422。这里直接告诉它剩下的路怎么走。
            note += (
                f"。本回合只有 {len(free)} 张牌，**不要试图让三案各用一个不同的 id**；"
                "用同一张牌的两个方案，必须让「推进的锚点」或「状态增量」不同"
            )
        else:
            note += "。三个方案各填一个不同的 id"
        lines.append(note)
    lines.extend([
        f"- 已打过的牌（严禁重复）：{spent}",
    ])
    if cp.clock_state.name:
        lines.append(
            f"- 倒计时：{cp.clock_state.snapshot()}，本回合必须推进并写出可见信号"
        )
    if cp.antagonist_intent:
        lines.append(f"- 本章对手意图：{cp.antagonist_intent}")
    if step is not None:
        if regular:
            lines.append(
                f"- ⚠ 常规代价只剩 {len(regular)} 张，本回合起**追加**升级牌：{step.new_pressure}"
                f"（新增代价：{step.new_cost}）。"
                + (
                    ""
                    if single
                    else "牌数不够三个方案各用一张，用同一张牌的两个方案必须在锚点或状态增量上不同"
                )
            )
        else:
            lines.append(
                f"- ⚠ 本章常规代价已用完，本回合必须升级：{step.new_pressure}（同时新增代价：{step.new_cost}）"
            )
    lines.append(
        "这一拍必须真的打出一张牌，并在 `cost_paid` 里写清代价；actor / method 由结算层按本章对手补齐。"
        if single
        else "三条路必须在 actor / method / cost 上至少两项不同；"
        "选定之后再由结算层写出这一拍真实留下的代价。"
    )
    return "\n".join(lines)
