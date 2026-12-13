"""开章前的「演出卡」补全：把这一章真要上台的人、地点、道具写全，再写正文。

## 为什么补在局面卡之后

局面卡（ArcBlueprint）只决定"这一章有什么可以碰"，它**不负责**决定"秦九长什么样"。
写手拿到局面卡写正文时，外貌与口吻只能来自 Bible；Bible 空着，写手就现编：
第 1 章"瘦脏的无赖相"，第 5 章"斯文体面"——两处都"合理"，合在一起就是设定漂移，
而且已经发出去的章节改不回来。

原来的做法是**事后报告**：导演台上挂一条「演出卡还缺」，让作者自己去故事圣经补。
实测没人补——那是一条要去另一个页面的待办，而作者此刻想写正文。于是提示一直在，
正文一直在现编。

后来的做法是**排卡前先补**，但那时谁上场还不知道：`build_context()` 里没有章节信息，
只能按"核心档位全员 + 此刻在场 + 开局地点 + 背包道具"这个**超集**猜。实测一个三章
的书，排卡前补出来的人里有一半这一章根本没戏——白烧一次调用，还把 `module_status`
推成"已补"，让界面以为细节都齐了。

现在的做法是**排卡后按名单补**：蓝图点名（`involved_character_ids` /
`involved_location_ids` / `involved_item_ids`）之后，只补这份名单。名单为空的旧快照
退回到超集行为——旧章没有这份数据，不能因此一章都不补。

## 补什么、不补什么

补的是 `bible_dispatch.PERFORMANCE_CORE_FIELDS`——「这一场怎么演」那一层：

* 角色：外貌 / 口吻 / 口头禅 / 稳定特征
* 地点：感官细节 / 稳定特征 / 进入条件
* 道具：物理外观 / 异常细节

**不补**深层履历（童年、来历、内部派系）：那属于 `DEEP_LORE_FIELDS`，提前写死只会
限制后面的交互，等剧情触发到再补。

## 三条硬约束

1. **只填空**：`upsert_entities` 会跳过 `field_sources` 标了 `user_edited` / `user_input`
   / `confirmed` 的字段，作者写过的字不会被模型覆盖。
2. **只写已有实体**：`upsert_entities` 对骨架外的 id 直接忽略，不在这里凭空造人。
3. **失败不挡开写**：模型调用失败、输出解析失败、字段全是 id——一律返回 error 并
   保持 Bible 原样。演出卡是"这章更稳"的加成，不是"这章能不能写"的前提。
"""

from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.bible_v3 import MODULE_ID_FIELD
from app.schemas.roles import is_core_role
from app.services.bible_dispatch import is_active, performance_problems

logger = logging.getLogger("noveldirector.cast_prep")

__all__ = [
    "CAST_SYSTEM_PROMPT",
    "build_fill_prompt",
    "cast_for_chapter",
    "collect_gaps",
    "ensure_cast_ready",
    "only_ids_of",
]

#: 一次最多补几个实体。再多就该分章补——把全书 40 个角色塞进一次调用，
#: 输出会被截断，回来的是半截 JSON 和一堆 id。
MAX_ENTITIES = 8

#: 旧形状文档里数组键与模块名不一致的两处（`items` / `mysteries`）。
_ARRAY_KEY = {"items": "key_items", "mysteries": "mystery_registry"}

#: 每个字段的产出规格：`(类型, 长度上限[, 条数上限])`。
#: 上限不是审美，是**防截断**：不限长时模型会给一段 300 字的散文，
#: 六个人一起写就把输出窗口吃满。
_FIELD_SPEC: dict[str, dict[str, tuple[Any, ...]]] = {
    "characters": {
        "appearance": ("str", 160),
        "speech_style": ("str", 100),
        "catchphrase": ("str", 24),
        "stable_traits": ("list", 24, 5),
    },
    "locations": {
        "sensory_detail": ("str", 240),
        "stable_features": ("list", 30, 5),
        "access_conditions": ("list", 30, 4),
    },
    "items": {
        "physical_appearance": ("str", 160),
        "abnormal_detail": ("str", 160),
    },
}

#: 模型把 id 当描述返回的样子：`char_qinjiu`、`loc_duanqiang`。
#: 中文描述不会命中（没有下划线分词），所以这条判据不会误杀正常文本。
_ID_LIKE = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)+$")

#: 空话清单。模型在信息不足时会写这些，写进 Bible 等于没写。
_EMPTY_WORDS = frozenset(
    {"待定", "未知", "暂无", "不详", "无", "略", "待补", "未知待定", "n/a", "none", "tbd"}
)


def _array(document: dict[str, Any], module: str) -> list[dict[str, Any]]:
    """取某个模块的实体数组（旧形状里 items / mysteries 的键名不同）。"""
    items = document.get(_ARRAY_KEY.get(module, module))
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


#: 蓝图里"这一章会碰到谁/什么"的四个字段。顺序即补全优先级：人物先说长相，
#: 再说他站在哪、手里拿着什么。
INVOLVED_FIELDS: tuple[str, ...] = (
    "involved_character_ids",
    "involved_location_ids",
    "involved_item_ids",
    "involved_faction_ids",
)

#: 有演出卡规格的三个模块（`_FIELD_SPEC` 的键）。势力没有"长什么样"这一层，
#: 蓝图点名了也不进补全清单。
_CAST_MODULES: tuple[str, ...] = ("characters", "locations", "items")


def only_ids_of(blueprint: Any) -> list[str]:
    """蓝图点名的实体 id（人物 / 地点 / 道具 / 势力四路合并，去重保序）。

    势力 id 会被原样带出来：`collect_gaps` 按 `_FIELD_SPEC` 过滤，没有规格的模块
    自动跳过，所以这里不必先剔一遍。旧快照没有这几个字段，`getattr` 拿不到就是空
    列表——空列表等于"没点名"，调用方据此退回超集行为。
    """
    out: list[str] = []
    for field in INVOLVED_FIELDS:
        for raw in getattr(blueprint, field, None) or []:
            entity_id = str(raw or "").strip()
            if entity_id and entity_id not in out:
                out.append(entity_id)
    return out


def cast_for_chapter(
    document: Any,
    starting_state: Any,
    *,
    only_ids: Any = None,
    limit: int = 0,
) -> list[dict[str, str]]:
    """这一章**要上台**的实体清单。两种模式，按 `only_ids` 是否为空分：

    **点名模式**（`only_ids` 非空）——排卡之后用。蓝图已经给出这一章真正会碰到
    的人物 / 地点 / 道具，这里只认这份名单，顺序也照蓝图给的顺序。不看 `role_tier`、
    不看在场状态：蓝图点名了就是点名了（闪回里的死人、只在台词里被提到的场景，
    都有可能是"这一章要演的东西"）。旧快照没有 `involved_*_ids`，传进来的是空表，
    自然落到下面的超集模式——那是**降级**，不是默认。

    **超集模式**（`only_ids` 为空）——排卡之前只能这么猜。取三条来源：

    1. 核心档位的活跃角色（主角 / 主要配角 / 关键搭档 / 对手），以及此刻就
       站在本章开局地点的角色；
    2. 本章开局地点本身，加与它相连的地点；
    3. 背包里能对上 Bible 的道具。

    为什么"核心档位"要全收：这几个人贯穿全书，他们的外貌与口吻一旦漂移就是
    全书级问题，和"这一章有没有他们的戏"无关。次要档位（`minor` / `other`）
    只在本章真在场时才补——龙套写死一套口吻是浪费。

    `limit=0`（默认）不截断：截断放在 `ensure_cast_ready` 里做，因为那里才知道
    "哪几个被推后了"，可以显式报给作者。在这里静默截断等于悄悄漏补。
    """
    if not isinstance(document, dict):
        return []

    picked: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def push(module: str, entity_id: str, name: str) -> None:
        key = (module, entity_id)
        if not entity_id or key in seen or (limit and len(picked) >= limit):
            return
        seen.add(key)
        picked.append({"module": module, "entity_id": entity_id, "name": name})

    # 0) 点名模式：只补蓝图点过的，顺序照蓝图
    wanted = [str(i).strip() for i in (only_ids or []) if str(i or "").strip()]
    if wanted:
        index: dict[str, tuple[str, dict[str, Any]]] = {}
        for module in _CAST_MODULES:
            for item in _array(document, module):
                eid = str(item.get(MODULE_ID_FIELD[module]) or "")
                if eid:
                    index.setdefault(eid, (module, item))
        for eid in wanted:
            found = index.get(eid)
            if found is not None:
                push(found[0], eid, str(found[1].get("name") or ""))
        return picked

    world = (starting_state or {}).get("world_snapshot") or {}
    if not isinstance(world, dict):
        world = {}
    active_location = str(world.get("active_location_id") or "")
    states = world.get("character_states") or {}
    if not isinstance(states, dict):
        states = {}

    # 1) 核心档位 + 此刻在场的人
    for item in _array(document, "characters"):
        if not is_active(item):
            continue
        cid = str(item.get("character_id") or "")
        if not cid or (("characters", cid) in seen):
            continue
        state = states.get(cid) or {}
        existence = str(state.get("existence") or "alive").strip().lower()
        if existence in ("dead", "destroyed"):
            # 死人不补外貌：他这一章不会出场，补了只会让下一章的"尸体描写"串味。
            continue
        here = str(state.get("current_location_id") or "") == active_location
        if is_core_role(item.get("role_tier")) or here:
            push("characters", cid, str(item.get("name") or ""))

    # 2) 开局地点 + 相连地点（最多 4 个：一章很少换超过两处场地）
    locations = {str(loc.get("location_id") or ""): loc for loc in _array(document, "locations")}
    order: list[str] = []
    if active_location and active_location in locations:
        order.append(active_location)
        for linked in locations[active_location].get("connected_location_ids") or []:
            lid = str(linked or "")
            if lid and lid in locations and lid not in order:
                order.append(lid)
    for lid in order[:4]:
        loc = locations[lid]
        if is_active(loc):
            push("locations", lid, str(loc.get("name") or ""))

    # 3) 背包里能对上 Bible 的道具
    items = {str(it.get("item_id") or ""): it for it in _array(document, "items")}
    for inv in world.get("inventory_states") or []:
        if not isinstance(inv, dict):
            continue
        iid = str(inv.get("item_id") or "")
        if iid and iid in items and is_active(items[iid]):
            push("items", iid, str(items[iid].get("name") or ""))

    return picked


def collect_gaps(document: Any, cast: list[dict[str, str]]) -> list[dict[str, Any]]:
    """把「要补哪些实体、各缺什么」算出来。

    `missing` 用的是 `PERFORMANCE_CORE_FIELDS` 的路径写法（`voice_profile.speech_style`），
    提示词里要换成人话字段名，所以这里同时给出 `ask`（模型要填的键）。
    """
    if not isinstance(document, dict):
        return []
    by_module: dict[str, dict[str, dict[str, Any]]] = {}
    for item in cast:
        module = item["module"]
        if module not in _FIELD_SPEC:
            continue
        by_module.setdefault(module, {})[
            str(item.get("entity_id") or "")
        ] = item

    gaps: list[dict[str, Any]] = []
    for module, wanted in by_module.items():
        for entity in _array(document, module):
            eid = str(entity.get(MODULE_ID_FIELD[module]) or "")
            if eid not in wanted:
                continue
            missing = performance_problems(entity, module)
            if not missing:
                continue
            ask = [_ask_key(path) for path in missing]
            ask = [key for key in ask if key in _FIELD_SPEC[module]]
            if not ask:
                continue
            gaps.append(
                {
                    "module": module,
                    "entity_id": eid,
                    "name": str(entity.get("name") or wanted[eid].get("name") or ""),
                    "missing": missing,
                    "ask": ask,
                }
            )
    return gaps


def _ask_key(path: str) -> str:
    """`voice_profile.speech_style` → `speech_style`（模型按扁平键输出，好读也好校验）。"""
    return path.rsplit(".", 1)[-1]


CAST_SYSTEM_PROMPT = """你是长篇小说的人物与场景档案补全员。
你的唯一任务：把「这一场怎么演」需要的**可感官细节**补齐，让同一个人在第 1 章和第 9 章\
长得一样、说话一样、站的地方闻起来一样。

只写这几类东西：
- appearance（外貌）：读者能一眼认出的具体特征——体型、衣着磨损、身上的旧伤或旧物
- speech_style（口吻）：句子长短、用词层次、情绪外露程度
- catchphrase（口头禅）：一句能反复出现、带身份印记的话
- stable_traits（稳定特征）：3~5 条反复出现的行为或生理标记
- sensory_detail（地点感官细节）：这一处闻起来、听起来、脚底下是什么感觉
- stable_features（地点稳定特征）：3~5 条不会随剧情变的地貌或陈设
- access_conditions（进入条件）：1~3 条，谁进得去、什么时候进不去
- physical_appearance / abnormal_detail（道具）：它看起来是什么、哪里不对劲

硬性禁止：
1. 不写剧情、不写秘密、不写"后来会怎样"——你补的是档案，不是大纲；
2. 不写人物弧光与心理独白；
3. 不与已有档案矛盾：给你的 public_identity / core_contrast / baseline_goal / 地点战略价值是硬约束；
4. 不许把 id 当描述（`char_qinjiu` 不是外貌）；
5. 不许写"待定""未知""暂无"这类空话；信息不足时就从已有档案推一个**具体**的。

只输出 JSON，不要解释，不要代码块围栏。"""


def build_fill_prompt(document: dict[str, Any], gaps: list[dict[str, Any]]) -> str:
    """把缺口清单写成提示词。

    只把**相关字段**给模型看：给它整份 Bible 既超长又会诱导它改写别的字段。
    """
    lines: list[str] = ["## 待补档案"]
    for gap in gaps:
        module, eid = gap["module"], gap["entity_id"]
        entity = next(
            (e for e in _array(document, module) if str(e.get(MODULE_ID_FIELD[module])) == eid),
            {},
        )
        lines.append(f"\n### {module} / {eid}（{gap['name']}）")
        for key in _context_keys(module):
            value = _dig(entity, key)
            if value:
                lines.append(f"- {key}：{value}")
        lines.append(f"- 需要补：{'、'.join(gap['ask'])}")
    lines.append(
        "\n## 输出格式\n"
        '{"characters": {"<character_id>": {"appearance": "...", "speech_style": "...", '
        '"catchphrase": "...", "stable_traits": ["...", "..."]}}, '
        '"locations": {"<location_id>": {"sensory_detail": "...", "stable_features": ["..."], '
        '"access_conditions": ["..."]}}, '
        '"items": {"<item_id>": {"physical_appearance": "...", "abnormal_detail": "..."}}}\n'
        "只填上面要求补的键，没要求的一个都不要写。键名必须是给定的 id，不要改写。"
    )
    # 数量约束要显式写出来。
    #
    # 2026-12-12 实测：清单里 2 个地点 + 3 件道具，模型只回了地点，道具整段没有。
    # 它不会"报错"，只会安静地少写一半——而少写的部分下次开章又要重问一遍，
    # 等于每次开章都白烧一次调用。把"几个实体、哪些 id"摆在最后，模型才当硬指标。
    expected = [f"{gap['module']}/{gap['entity_id']}" for gap in gaps]
    lines.append(
        f"\n## 数量（硬要求）\n清单共 {len(expected)} 个实体，输出必须覆盖这 {len(expected)} 个 id，"
        "一个都不能少：\n" + "、".join(expected)
    )
    return "\n".join(lines)


def _context_keys(module: str) -> tuple[str, ...]:
    """给模型当约束的已有档案字段（不是要它填的）。"""
    return {
        "characters": ("name", "role_tier", "gender", "age", "public_identity", "core_contrast",
                       "baseline_goal", "narrative_value"),
        "locations": ("name", "location_type", "strategic_value", "terrain_and_climate"),
        "items": ("name", "item_type", "inherent_properties", "narrative_value"),
    }.get(module, ("name",))


def _dig(entity: dict[str, Any], key: str) -> str:
    value = entity.get(key)
    if isinstance(value, (list, tuple)):
        return "、".join(str(v) for v in value if str(v or "").strip())
    return str(value or "").strip()


def _clean_value(spec: tuple[Any, ...], raw: Any) -> Any:
    """按规格清洗一个字段。不合格返回 None（宁可留空，也不写垃圾进 Bible）。"""
    kind = spec[0]
    if kind == "str":
        text = str(raw or "").strip()
        if not text or text.lower() in _EMPTY_WORDS or _ID_LIKE.match(text):
            return None
        return text[: int(spec[1])]
    if kind == "list":
        limit, cap = int(spec[1]), int(spec[2])
        if isinstance(raw, str):
            raw = [part for part in re.split(r"[、,，;；\n]", raw)]
        if not isinstance(raw, (list, tuple)):
            return None
        out: list[str] = []
        for item in raw:
            text = str(item or "").strip()
            if not text or text.lower() in _EMPTY_WORDS or _ID_LIKE.match(text):
                continue
            out.append(text[:limit])
        return out[:cap] or None
    return None


def parse_fills(payload: Any, gaps: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """把模型输出收敛成「实体 id → 该写的字段」。

    三道过滤，缺一不可：

    1. **只认清单里点过的实体与字段**——模型很爱顺手把主角的性格也"优化"一遍；
    2. **只认空着的字段**——已有内容不覆盖（作者写过的更不许碰）；
    3. **值必须是人话**——id、空话、空列表一律丢掉。
    """
    if not isinstance(payload, dict):
        return {}
    wanted = {(g["module"], g["entity_id"]): set(g["ask"]) for g in gaps}
    out: dict[str, dict[str, Any]] = {}
    for module, entities in payload.items():
        spec = _FIELD_SPEC.get(module)
        if spec is None or not isinstance(entities, dict):
            continue
        for eid, values in entities.items():
            ask = wanted.get((module, str(eid)))
            if not ask or not isinstance(values, dict):
                continue
            clean: dict[str, Any] = {}
            for key in ask:
                value = _clean_value(spec[key], values.get(key))
                if value is not None:
                    clean[key] = value
            if clean:
                out[str(eid)] = {"module": module, **clean}
    return out


def _to_entity_patch(module: str, eid: str, name: str, fields: dict[str, Any]) -> dict[str, Any]:
    """清洗后的扁平字段 → 实体写入形状（口吻要包回 `voice_profile`）。"""
    patch: dict[str, Any] = {MODULE_ID_FIELD[module]: eid, "name": name}
    voice: dict[str, Any] = {}
    for key, value in fields.items():
        if key in ("speech_style", "catchphrase"):
            voice[key] = value
        else:
            patch[key] = value
    if voice:
        patch["voice_profile"] = voice
    return patch


async def ensure_cast_ready(
    session: AsyncSession,
    project_id: str,
    *,
    document: dict[str, Any],
    starting_state: Any = None,
    chapter_no: int = 0,
    user_id: str | None = None,
    only_ids: Any = None,
) -> dict[str, Any]:
    """按名单补一次演出卡。返回一份可展示的报告，失败时 `error` 非空且不写任何数据。

    `only_ids` 传蓝图点名的实体（见 `only_ids_of`）。传空表退回超集模式——旧快照
    与"还没排卡就想补"的场景走这条路，补的会比这一章真正需要的多。

    `written` 是真正落库的实体数；`filled` 是「谁补了哪几个字段」，导演台拿它
    告诉作者"这一章的口吻已经定下来了"，而不是让他去猜。
    """
    from app.services import bible_store
    from app.services.model_gateway import model_gateway

    report: dict[str, Any] = {
        "chapter_no": chapter_no,
        "cast": [],
        "filled": [],
        "deferred": [],
        "written": 0,
        "error": "",
    }
    if not isinstance(document, dict) or not document:
        report["error"] = "还没有故事圣经"
        return report

    cast = cast_for_chapter(document, starting_state, only_ids=only_ids)
    gaps = collect_gaps(document, cast)
    report["cast"] = [f"{g['module']}/{g['entity_id']}" for g in gaps]
    if not gaps:
        return report
    if len(gaps) > MAX_ENTITIES:
        report["deferred"] = [f"{g['module']}/{g['entity_id']}" for g in gaps[MAX_ENTITIES:]]
        gaps = gaps[:MAX_ENTITIES]

    try:
        response = await model_gateway.chat_completion(
            node="cast_prep",
            task_name=f"补全第 {chapter_no} 章上场实体的演出卡",
            messages=[
                {"role": "system", "content": CAST_SYSTEM_PROMPT},
                {"role": "user", "content": build_fill_prompt(document, gaps)},
            ],
            project_id=project_id,
            user_id=user_id,
            session=session,
            prompt_template="cast_prep",
            prompt_version="v1",
            temperature=0.6,
            max_tokens=2048,
            response_format={"type": "json_object"},
            json_repair=True,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("cast_prep: 第 %s 章补全调用失败：%s", chapter_no, exc)
        report["error"] = f"补全调用失败：{exc}"
        return report

    fills = parse_fills(_payload(response), gaps)
    if not fills:
        report["error"] = "模型没有给出可用的档案内容"
        return report

    bible = await bible_store.current_bible(session, project_id)
    if bible is None:
        report["error"] = "没有可写入的故事圣经"
        return report

    by_module: dict[str, list[dict[str, Any]]] = {}
    for eid, entry in fills.items():
        module = entry["module"]
        fields = {k: v for k, v in entry.items() if k != "module"}
        name = next((g["name"] for g in gaps if g["entity_id"] == eid), "")
        by_module.setdefault(module, []).append(_to_entity_patch(module, eid, name, fields))
        report["filled"].append(
            {
                "module": module,
                "entity_id": eid,
                "name": name,
                "fields": sorted(fields),
            }
        )

    for module, entities in by_module.items():
        try:
            written = await bible_store.upsert_entities(session, bible.id, module, entities)
        except Exception as exc:  # noqa: BLE001
            logger.warning("cast_prep: 第 %s 章 %s 写库失败：%s", chapter_no, module, exc)
            report["error"] = f"写库失败：{exc}"
            continue
        report["written"] += written

    logger.info(
        "cast_prep: 第 %s 章补全 %s 个实体（%s）",
        chapter_no,
        report["written"],
        "、".join(f"{f['entity_id']}({','.join(f['fields'])})" for f in report["filled"]),
    )
    return report


def _payload(response: Any) -> Any:
    """从网关响应里取 JSON。

    顺序不能反：`parsed_json` 优先。网关在"模型把 JSON 包在思考块里"或走过修补
    路径时，`content` 可能是空串而 `parsed_json` 才是可用的那一份——先读 `content`
    会把一次成功的补全判成"模型没给内容"（2026-12-12 实测踩过：模型输出 3095 字符
    的完整档案，接口却回"模型没有给出可用的档案内容"，一个字都没写进 Bible）。
    """
    import json

    parsed = getattr(response, "parsed_json", None)
    if parsed is None:
        parsed = getattr(response, "parsed", None)
    if parsed is not None:
        return _unwrap(parsed, json)

    content = getattr(response, "content", "") or ""
    if not content:
        return None
    try:
        return _unwrap(json.loads(content), json)
    except Exception:  # noqa: BLE001
        return None


def _unwrap(payload: Any, json_module: Any) -> Any:
    """`{"raw_content": "<一段 JSON 字符串>"}` 这种一层套一层的输出要拆开。

    模型偶尔把整份答案当成字符串塞进一个字段里（尤其是被要求"只输出 JSON"时）。
    不拆的话外层解析成功、内层没人管，结果同样是"没有可用内容"。
    """
    if not isinstance(payload, dict):
        return payload
    if set(payload) == {"raw_content"} and isinstance(payload["raw_content"], str):
        try:
            return json_module.loads(payload["raw_content"])
        except Exception:  # noqa: BLE001
            return payload
    return payload
