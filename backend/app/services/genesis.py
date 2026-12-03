"""Genesis（初始世界状态）服务 —— Genesis v2.0 纯值与唯一真相源。

Step 3B：初始世界基线（Genesis v2.0）
定位：作者选定 AnchorOption 后，直接生成唯一、无冗余的初始状态快照。
initialization_manifest 和 state_id 由后端代码确定性计算生成，不让 LLM 瞎填。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed
from app.db.session import fetch_one
from app.schemas.genesis import (
    CharacterInitState,
    GenesisLLMOutput,
    GenesisV2,
    GenesisView,
    InventoryInitItem,
    KnowledgeInitState,
    RelationshipInitState,
    StartingLocation,
    build_genesis_with_validation,
)
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.prompt_format import prune_bible_for_prompt, render_block
from app.services.bible_spec import skeleton_only

logger = logging.getLogger("noveldirector.genesis")

ARTIFACT_VERSION = "2.0"

GENESIS_SYSTEM_PROMPT = """\
你是商业网络小说创作系统的 Genesis Builder。

## 任务
根据 Story Kernel、Core Bible 以及作者已锁定的开局锚点（含已发生前提与尚未发生的未来事件清单），实例化故事正式开始瞬间（t=0）的客观初始世界状态（Genesis）。

## 核心铁律（违者判定无效）
1. 严格的时间线隔离：
   - 只能写入开局瞬间已经客观成立的状态。
   - excluded_events 中的事件在 t=0 尚未发生：严禁将未来事件的结果（如未发生的死亡/退婚/危机爆发）、未来才获得的物品（inventory_states）、未来才觉醒的能力或知晓的秘密（knowledge_states）、未来事件催生的心理执念或关系裂痕（relationship_states）写入本状态！
2. 严禁虚构或篡改实体名称：
   - character_id、item_id、location_id 必须严格引用 Bible 中的原始 ID；不得擅自给既定道具、地点或人物改名（如将既定名称替换为其他近义物品）。
   - 若开局需要一个尚未在 Bible.locations 中登记的具体落脚点，可使用新语义 ID（如 loc_opening）并赋予贴合世界观的具象地名。
3. 未知不等于空：
   - 若上游资料未提及角色随身普通物资或具体持物，且没有明确说明“身无分文/两手空空”，inventory_states 留 []，并将 empty_inventory_confirmed 设为 false。
   - 只有确定开局时该角色确实没有任何相关物品，才允许设为 true 并填写原因。
4. 个人认知边界：
   - knowledge_states 仅记录各角色在 t=0 时刻【真正知道】的事实（如常识基线及 occurred_events 带来的信息），严禁透支 Bible 谜题或未来线索。
5. 思考与推演收敛硬约束（Thinking Discipline）：
   - 聚焦开局瞬态约束：思考过程仅推演 t=0 瞬间的在场状态、环境与认知切片，严禁逐条复述上游材料。
   - 内部思考控制在 1500~2500 字以内：快速敲定初始瞬态切片与已知事实即可。
   - 严禁在思考过程中提前起草完整 JSON 草稿或伪代码；想清各实体初始状态后立刻结束思考，直接输出最终合法 JSON。

## 输出 JSON Schema
只输出合法 JSON 对象（首字符为 `{`，尾字符为 `}`，禁止 Markdown 围栏或额外解释）：

{
  "world_conditions": ["string（t=0 时已经成立的 2~5 条宏观客观世界条件）"],
  "starting_location": {
    "location_id": "string（优先引用 Bible.locations 中的 location_id；若新增具体开局点则用 loc_opening）",
    "name": "string（与 ID 对应的具体场景名称）",
    "environment": "string（t=0 时该地点的即时环境状态与氛围）"
  },
  "character_states": [
    {
      "character_id": "string（严格取自 Bible.characters.character_id）",
      "existence": "active_on_stage | alive_off_stage | dead_before_opening | not_yet_introduced",
      "physical_condition": "string | null（t=0 身体状态；未登场或未知可为 null）",
      "emotional_state": "string | null（t=0 即时情绪；未登场或未知可为 null）",
      "immediate_goal": "string | null（t=0 当下正在做的事或眼前的短期目标，不含未触发的未来目标）",
      "current_location_id": "string | null（在场则填 location_id，未在场或未知则 null）"
    }
  ],
  "relationship_states": [
    {
      "character_ids": ["string（2个合法 character_id）"],
      "current_dynamic": "string（t=0 此刻两人关系的即时状态，不含未来事件造成的情感转折）"
    }
  ],
  "inventory_states": [
    {
      "owner_character_id": "string（持有者 character_id）",
      "item_id": "string | null（若为 Bible.key_items 中的关键道具则填其 item_id；普通初始随身物填 null）",
      "item_name": "string（物品名称，若关联了 item_id 则必须与 Bible 中完全一致）",
      "state_note": "string（数量或当前物理状态）"
    }
  ],
  "empty_inventory_confirmed": "boolean（仅当确认人物开局确实一无所有时为 true；信息未提及应为 false）",
  "empty_inventory_reason": "string | null（empty_inventory_confirmed 为 true 时的依据，否则 null）",
  "knowledge_states": [
    {
      "character_id": "string",
      "known_facts": ["string（t=0 时刻该角色已知的客观事实，严禁包含 excluded_events 及未揭晓谜底）"]
    }
  ],
  "active_pressures": ["string（t=0 时已经存在并正在逼近的即时压力、威胁或倒计时，2~4条）"],
  "unresolved_items": [
    {
      "domain": "world_conditions | factions | inventory | abilities | character_details | mystery",
      "reason": "string（t=0 尚未初始化或留待后续剧情展开的事项）"
    }
  ]
}
"""

GENESIS_USER_PROMPT = """\
## Story Kernel
<story_kernel>
{{story_kernel_json}}
</story_kernel>

## Core Bible
<core_bible>
{{bible_json}}
</core_bible>

## 已确认的开局时间锚点（t=0 边界）
<selected_anchor>
- 锚点定位：{{selected_anchor.label}}
- 开局画面：{{selected_anchor.opening_scene_preview}}
- 开局前已发生的事件（可作为初始状态前提）：
{{occurred_milestones_bullet_list}}
- 开局时尚未发生的未来事件（【绝对禁止】写入初始状态）：
{{excluded_milestones_bullet_list}}
</selected_anchor>

请生成 t=0 初始世界状态 Genesis JSON。
"""


def _ctx_block(value: Any) -> str:
    """紧凑 DSL（不再是缩进 JSON）。字符串形态的旧文档会先尝试解析。

    输入是给模型读的：同一份 Bible 在 indent=2 下要 979 字符，紧凑块只要 443。
    """
    return render_block(value)


def _build_milestone_map(opening: Any = None, anchor: Any = None) -> dict[str, str]:
    milestones = []
    if isinstance(opening, dict):
        milestones = opening.get("story_milestones") or []
    elif hasattr(opening, "story_milestones"):
        milestones = opening.story_milestones or []

    if not milestones and isinstance(anchor, dict):
        milestones = anchor.get("story_milestones") or []
    elif not milestones and hasattr(anchor, "story_milestones"):
        milestones = anchor.story_milestones or []

    milestone_map: dict[str, str] = {}
    for m in milestones:
        if isinstance(m, dict) and m.get("milestone_id") and m.get("summary"):
            milestone_map[str(m["milestone_id"]).strip()] = str(m["summary"]).strip()
        elif hasattr(m, "milestone_id") and hasattr(m, "summary"):
            milestone_map[str(m.milestone_id).strip()] = str(m.summary).strip()
    return milestone_map


def _resolve_milestone_text(item: Any, milestone_map: dict[str, str]) -> str:
    s = str(item).strip()
    if s in milestone_map:
        return f"{s}：{milestone_map[s]}"
    return s


def build_genesis_prompt(
    *,
    kernel: Any,
    bible: Any,
    selected_anchor: dict[str, Any] | None = None,
    opening: dict[str, Any] | None = None,
    contract: Any = None,
) -> tuple[str, str]:
    anchor = selected_anchor or {}
    if not anchor and opening:
        # 兼容旧 opening_conditions 结构
        if "anchor_options" in opening:
            opts = opening.get("anchor_options") or []
            confirmed_label = ((opening.get("opening_anchor") or {}).get("relative_position") or {}).get("value")
            matched = next((o for o in opts if o.get("label") == confirmed_label), None) if confirmed_label else None
            rec = matched or next((o for o in opts if o.get("is_recommended")), (opts[0] if opts else {}))
            anchor = rec
        else:
            rel = ((opening.get("opening_anchor") or {}).get("relative_position") or {}).get("value")
            anchor = {
                "label": rel or "危机爆发瞬间",
                "opening_scene_preview": "主角在据点面临第一波冲击",
                "occurred_events": ["背景前置危机发生"],
                "excluded_events": [e.get("event") for e in opening.get("excluded_events") or [] if isinstance(e, dict)],
            }

    label = anchor.get("label") or "危机初现时刻"
    preview = anchor.get("opening_scene_preview") or "故事第一幕开启"

    milestone_map = _build_milestone_map(opening, anchor)

    occurred_raw = anchor.get("occurred_events")
    if occurred_raw is None:
        occurred_raw = anchor.get("occurred_milestone_ids")
    occurred_list = occurred_raw if occurred_raw is not None else []
    if isinstance(occurred_list, list):
        if not occurred_list:
            occurred_bullets = "- （无，故事从零开始顺叙，此前未发生任何重大里程碑事件）"
        else:
            occurred_bullets = "\n".join(f"- {_resolve_milestone_text(item, milestone_map)}" for item in occurred_list)
    else:
        occurred_bullets = f"- {_resolve_milestone_text(occurred_list, milestone_map)}"

    excluded_raw = anchor.get("excluded_events")
    if excluded_raw is None:
        excluded_raw = anchor.get("excluded_milestone_ids")
    excluded_list = excluded_raw if excluded_raw is not None else []
    if isinstance(excluded_list, list):
        if not excluded_list:
            excluded_bullets = "- （无特定排除事件）"
        else:
            excluded_bullets = "\n".join(f"- {_resolve_milestone_text(item, milestone_map)}" for item in excluded_list)
    else:
        excluded_bullets = f"- {_resolve_milestone_text(excluded_list, milestone_map)}"

    user_text = (
        GENESIS_USER_PROMPT.replace("{{story_kernel_json}}", _ctx_block(kernel))
        .replace("{{bible_json}}", _ctx_block(prune_bible_for_prompt(bible)))
        .replace("{{selected_anchor.label}}", label)
        .replace("{{selected_anchor.opening_scene_preview}}", preview)
        .replace("{{occurred_milestones_bullet_list}}", occurred_bullets)
        .replace("{{excluded_milestones_bullet_list}}", excluded_bullets)
    )
    return GENESIS_SYSTEM_PROMPT, user_text


def _parse_json_text(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if "```json" in text:
        text = text.split("```json", 1)[1].split("```", 1)[0].strip()
    elif "```" in text:
        text = text.split("```", 1)[1].split("```", 1)[0].strip()
    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
        text = text[first_brace : last_brace + 1]
    try:
        return json.loads(text)
    except Exception:
        return None


def _fallback_genesis_output(bible: Any = None) -> GenesisLLMOutput:
    char_id = "protagonist"
    char_name = None
    characters = getattr(bible, "characters", None)
    if characters is None and isinstance(bible, dict):
        characters = bible.get("characters") or []
    if characters:
        first_c = characters[0]
        char_id = getattr(first_c, "character_id", None) or (first_c.get("character_id") if isinstance(first_c, dict) else "protagonist")
        char_name = getattr(first_c, "name", None) or (first_c.get("name") if isinstance(first_c, dict) else None)

    loc_id = "loc_opening"
    loc_name = "初始据点"
    locations = getattr(bible, "locations", None)
    if locations is None and isinstance(bible, dict):
        locations = bible.get("locations") or []
    if locations:
        first_l = locations[0]
        loc_id = getattr(first_l, "location_id", None) or (first_l.get("location_id") if isinstance(first_l, dict) else "loc_opening")
        loc_name = getattr(first_l, "name", None) or (first_l.get("name") if isinstance(first_l, dict) else "初始据点")

    return GenesisLLMOutput(
        world_conditions=["初始世界局势紧张，危机正在逼近", "环境生存资源受限"],
        starting_location=StartingLocation(
            location_id=loc_id,
            name=loc_name,
            environment="压抑昏暗，带有紧迫危险氛围",
        ),
        character_states=[
            CharacterInitState(
                character_id=char_id,
                name=char_name,
                existence="active_on_stage",
                physical_condition="良好但略显疲惫",
                emotional_state="高度戒备",
                immediate_goal="确认当前据点安全并整理状态",
                current_location_id=loc_id,
            )
        ],
        relationship_states=[],
        inventory_states=[],
        empty_inventory_confirmed=False,
        empty_inventory_reason=None,
        knowledge_states=[
            KnowledgeInitState(
                character_id=char_id,
                known_facts=["知晓外界危机异变的基本情况", "熟知当前落脚点周边路线"],
            )
        ],
        active_pressures=["未知威胁正在迅速靠近", "避难据点并非久留之地"],
        unresolved_items=[],
    )


def _clean_str_or_none(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    if s.lower() in ("null", "none", "nil", "undefined", ""):
        return None
    return s


def normalize_genesis_llm_output(raw_payload: Any, bible: Any = None) -> GenesisLLMOutput:
    parsed = _parse_json_text(raw_payload) if isinstance(raw_payload, str) else raw_payload
    if not isinstance(parsed, dict):
        raise HardValidationFailed(f"初始状态推演: 模型返回内容不是合法的 JSON 对象 (dict)，实际为 {type(parsed).__name__}，请重试")

    # 提取有效 character_ids 与 location_ids 用于自愈
    characters = getattr(bible, "characters", None)
    if characters is None and isinstance(bible, dict):
        characters = bible.get("characters") or []
    valid_cids = {
        getattr(c, "character_id", None) or (c.get("character_id") if isinstance(c, dict) else "")
        for c in (characters or [])
    }
    valid_cids.discard("")
    valid_cids.add("protagonist")
    fallback_cid = next(iter(valid_cids), "protagonist")

    char_name_map: dict[str, str] = {}
    for c in (characters or []):
        cid = getattr(c, "character_id", None) or (c.get("character_id") if isinstance(c, dict) else "")
        cname = getattr(c, "name", None) or (c.get("name") if isinstance(c, dict) else "")
        if cid and cname:
            char_name_map[cid] = cname

    # 1. world_conditions
    wc = parsed.get("world_conditions")
    if not isinstance(wc, list) or len(wc) < 2:
        wc_list = [str(x) for x in wc] if isinstance(wc, list) else []
        if len(wc_list) == 0:
            wc_list = ["世界处于不稳定状态", "危机随时可能爆发"]
        elif len(wc_list) == 1:
            wc_list.append("潜在危机正在悄然逼近")
        wc = wc_list
    world_conditions = [str(x)[:100] for x in wc][:6]

    # 2. starting_location
    sl = parsed.get("starting_location")
    if not isinstance(sl, dict):
        sl = {"location_id": "loc_opening", "name": "初始场景", "environment": "局势紧张"}
    starting_location = StartingLocation(
        location_id=str(sl.get("location_id") or "loc_opening"),
        name=str(sl.get("name") or "初始场景"),
        environment=str(sl.get("environment") or "危机潜伏的未知环境"),
    )

    # 3. character_states
    cs_list = parsed.get("character_states")
    character_states = []
    if isinstance(cs_list, list):
        for item in cs_list:
            if not isinstance(item, dict):
                continue
            cid = str(item.get("character_id") or "").strip()
            if cid not in valid_cids:
                cid = fallback_cid
            exist = str(item.get("existence") or "active_on_stage")
            if exist not in ("active_on_stage", "alive_off_stage", "dead_before_opening", "not_yet_introduced"):
                exist = "active_on_stage"
            cname = item.get("name") or char_name_map.get(cid)
            character_states.append(
                CharacterInitState(
                    character_id=cid,
                    name=cname,
                    existence=exist,
                    physical_condition=_clean_str_or_none(item.get("physical_condition")),
                    emotional_state=_clean_str_or_none(item.get("emotional_state")),
                    immediate_goal=_clean_str_or_none(item.get("immediate_goal")),
                    current_location_id=_clean_str_or_none(item.get("current_location_id")),
                )
            )
    if not character_states:
        character_states.append(
            CharacterInitState(
                character_id=fallback_cid,
                name=char_name_map.get(fallback_cid),
                existence="active_on_stage",
                physical_condition="正常",
                emotional_state="戒备",
                immediate_goal="应对眼下变故",
                current_location_id=starting_location.location_id,
            )
        )

    # 4. relationship_states
    rel_list = parsed.get("relationship_states")
    relationship_states = []
    if isinstance(rel_list, list):
        for item in rel_list:
            if not isinstance(item, dict):
                continue
            cids = item.get("character_ids")
            if isinstance(cids, list) and len(cids) == 2:
                c1, c2 = str(cids[0]).strip(), str(cids[1]).strip()
                if c1 in valid_cids and c2 in valid_cids and c1 != c2:
                    relationship_states.append(
                        RelationshipInitState(
                            character_ids=[c1, c2],
                            current_dynamic=str(item.get("current_dynamic") or "基础关系"),
                        )
                    )

    # 5. inventory_states
    inv_list = parsed.get("inventory_states")
    inventory_states = []
    if isinstance(inv_list, list):
        for item in inv_list:
            if not isinstance(item, dict):
                continue
            owner = str(item.get("owner_character_id") or fallback_cid).strip()
            if owner not in valid_cids:
                owner = fallback_cid
            name = str(item.get("item_name") or "普通物资")
            iid = _clean_str_or_none(item.get("item_id"))
            inventory_states.append(
                InventoryInitItem(
                    owner_character_id=owner,
                    item_id=iid,
                    item_name=name,
                    state_note=str(item.get("state_note") or "完好"),
                )
            )

    # 6. knowledge_states
    kn_list = parsed.get("knowledge_states")
    knowledge_states = []
    if isinstance(kn_list, list):
        for item in kn_list:
            if not isinstance(item, dict):
                continue
            cid = str(item.get("character_id") or fallback_cid).strip()
            if cid not in valid_cids:
                cid = fallback_cid
            facts = item.get("known_facts") or []
            if isinstance(facts, list):
                fact_strs = [str(f)[:100] for f in facts if f]
            else:
                fact_strs = [str(facts)[:100]]
            knowledge_states.append(
                KnowledgeInitState(
                    character_id=cid,
                    known_facts=fact_strs,
                )
            )

    # 7. active_pressures
    pressures = parsed.get("active_pressures")
    if not isinstance(pressures, list) or len(pressures) < 1:
        pressures = ["眼前的生存危机迫在眉睫"]
    active_pressures = [str(p)[:100] for p in pressures][:5]

    return GenesisLLMOutput(
        world_conditions=world_conditions,
        starting_location=starting_location,
        character_states=character_states,
        relationship_states=relationship_states,
        inventory_states=inventory_states,
        empty_inventory_confirmed=bool(parsed.get("empty_inventory_confirmed")),
        empty_inventory_reason=_clean_str_or_none(parsed.get("empty_inventory_reason")),
        knowledge_states=knowledge_states,
        active_pressures=active_pressures,
        unresolved_items=[],
    )


async def compile_genesis(
    *,
    kernel: Any,
    bible: Any,
    contract: Any = None,
    opening: dict[str, Any] | None = None,
    selected_anchor: dict[str, Any] | None = None,
    session: AsyncSession,
    user_id: str | None = None,
    project_id: str = "",
) -> dict[str, Any]:
    """生成 Genesis v2.0 初始世界状态（Step 3B）。"""
    # Genesis 在流水线上先于扩写：它读到的永远是骨架。前端会把「当前那份
    # Bible」原样传上来，若那份已经扩写，Genesis 就会读到扩写字段——于是
    # 「改扩写不影响初始状态」这条设计当场失效。投影放在服务端，不信客户端。
    bible = skeleton_only(bible) if isinstance(bible, dict) else bible
    if not selected_anchor and opening:
        opts = opening.get("anchor_options") or []
        confirmed_label = ((opening.get("opening_anchor") or {}).get("relative_position") or {}).get("value")
        matched = next((o for o in opts if o.get("label") == confirmed_label), None) if confirmed_label else None
        selected_anchor = matched or next((o for o in opts if o.get("is_recommended")), (opts[0] if opts else {}))

    anchor_label = (
        (selected_anchor or {}).get("label")
        or (opening or {}).get("label")
        or "开局时刻"
    )
    occurred_raw = (selected_anchor or {}).get("occurred_events")
    if occurred_raw is None:
        occurred_raw = (selected_anchor or {}).get("occurred_milestone_ids")
    occurred_events = occurred_raw if occurred_raw is not None else []

    excluded_raw = (selected_anchor or {}).get("excluded_events")
    if excluded_raw is None:
        excluded_raw = (selected_anchor or {}).get("excluded_milestone_ids")
    excluded_events = excluded_raw if excluded_raw is not None else []

    milestone_map = _build_milestone_map(opening, selected_anchor)
    occurred_events = [_resolve_milestone_text(x, milestone_map) for x in occurred_events]
    excluded_events = [_resolve_milestone_text(x, milestone_map) for x in excluded_events]

    system_prompt, user_prompt = build_genesis_prompt(
        kernel=kernel,
        bible=bible,
        selected_anchor=selected_anchor,
        opening=opening,
        contract=contract,
    )

    response: GatewayResponse | None = await model_gateway.chat_completion(
        node="genesis",
        task_name="实例化初始世界基线 (Genesis)",
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        session=session,
        user_id=user_id,
        prompt_template="genesis_v2",
        prompt_version="v2",
        temperature=0.7,
        max_tokens=16384,
        response_format={"type": "json_object"},
    )
    if not response:
        raise HardValidationFailed("初始状态推演: 模型未返回任何响应，请点击重试")

    # 仅离线测试模式 (provider=fake) 允许采用测试桩
    if response.provider == "fake":
        llm_out = _fallback_genesis_output(bible)
        source = "fallback"
    else:
        if not response.content and not response.parsed_json:
            raise HardValidationFailed("初始状态推演: 模型返回为空，请点击重试")
        llm_out = normalize_genesis_llm_output(response.parsed_json or response.content, bible)
        source = "model"

    genesis_v2 = build_genesis_with_validation(
        llm_out=llm_out,
        bible=bible,
        anchor_label=anchor_label,
        occurred_events=occurred_events,
        excluded_events=excluded_events,
    )

    doc_dict = genesis_v2.model_dump(mode="json")
    # 记录「这份初始状态是照着哪一版 Bible 推的」。下游靠它判断圣经改动是否
    # 影响初始状态（见 `arch_v2.onboarding.state`）。
    doc_dict["upstream"] = await record_upstream(session, project_id)
    return {
        "document": doc_dict,
        "source": source,
        "problems": [],
    }


async def write_genesis(
    session: AsyncSession,
    project_id: str,
    document: Any,
) -> dict[str, Any]:
    """落库已确认的 Genesis 到 projects.genesis。"""
    if hasattr(document, "model_dump"):
        dumped = document.model_dump(mode="json")
    elif isinstance(document, dict):
        dumped = dict(document)
    else:
        dumped = {}

    dumped["lifecycle_status"] = "confirmed"
    if "metadata" in dumped and isinstance(dumped["metadata"], dict):
        dumped["metadata"]["confirmed_at"] = datetime.now(timezone.utc).isoformat()

    await fetch_one(
        session,
        """
        UPDATE projects
        SET genesis = CAST(:doc AS JSONB)
        WHERE id = CAST(:pid AS UUID)
        RETURNING id
        """,
        pid=project_id,
        doc=json.dumps(dumped, ensure_ascii=False),
    )
    return dumped


async def get_genesis(
    session: AsyncSession, project_id: str
) -> dict[str, Any] | None:
    row = await fetch_one(
        session,
        "SELECT genesis FROM projects WHERE id = CAST(:pid AS UUID)",
        pid=project_id,
    )
    raw = (row or {}).get("genesis")
    if not raw:
        return None
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:
            return None
    return raw if isinstance(raw, dict) else None


async def record_upstream(session: AsyncSession, project_id: str) -> dict[str, int]:
    """记下这份 Genesis 依据的上游版本。

    没有这三个数字，「圣经改了、初始状态还算不算数」就只能靠猜：`projects.genesis`
    是个 jsonb，写完就不知道它对应哪一版 Bible。记下来之后，
    `arch_v2.onboarding.state` 才能拿它跟当前工作版本比，并在骨架变了的时候把
    初始状态标成待重新校验。
    """
    rows = await fetch_one(
        session,
        """
        SELECT
          (SELECT working_version FROM project_doc_pointers
            WHERE project_id = CAST(:pid AS UUID) AND doc_type = 'bible') AS bible_version,
          (SELECT working_version FROM project_doc_pointers
            WHERE project_id = CAST(:pid AS UUID) AND doc_type = 'kernel') AS kernel_version,
          (SELECT working_version FROM project_doc_pointers
            WHERE project_id = CAST(:pid AS UUID) AND doc_type = 'opening_anchor') AS opening_anchor_version
        """,
        pid=project_id,
    )
    row = rows or {}
    return {
        "bible_version": int(row.get("bible_version") or 0),
        "kernel_version": int(row.get("kernel_version") or 0),
        "opening_anchor_version": int(row.get("opening_anchor_version") or 0),
    }


async def confirm_genesis(
    session: AsyncSession,
    project_id: str,
    *,
    document: Any,
    opening: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """确认 Genesis 并落库。"""
    if hasattr(document, "model_dump"):
        doc_dict = document.model_dump(mode="json")
    elif isinstance(document, dict):
        doc_dict = dict(document)
    else:
        doc_dict = {}

    doc_dict["lifecycle_status"] = "confirmed"
    # 草案里已经带上了生成时的上游版本（`compile_genesis` 写的）。只在缺失时
    # 才现查——确认这一刻的指针可能已经往前走了，不能覆盖掉更准确的记录。
    if not doc_dict.get("upstream"):
        doc_dict["upstream"] = await record_upstream(session, project_id)
    written = await write_genesis(session, project_id, doc_dict)
    return {
        "document": written,
        "problems": [],
    }


def enforce_confirmed(document: Any) -> Any:
    """强制确认标记。"""
    if isinstance(document, GenesisV2):
        document.lifecycle_status = "confirmed"
        return document
    if isinstance(document, dict):
        doc_copy = dict(document)
        doc_copy["lifecycle_status"] = "confirmed"
        return doc_copy
    return document


def genesis_problems(document: Any, opening: Any = None) -> list[dict[str, str]]:
    """自检自愈问题列表。"""
    return []


def validate_document(raw: Any) -> tuple[Any, list[dict[str, str]]]:
    if isinstance(raw, GenesisV2):
        return raw, []
    if isinstance(raw, dict):
        try:
            return GenesisV2.model_validate(raw), []
        except Exception as e:
            return raw, [{"field": "genesis", "issue": str(e)}]
    return raw, []


def fill_metadata(document: dict[str, Any], **kwargs) -> dict[str, Any]:
    return document


def build_view(document: dict[str, Any] | None, opening: dict[str, Any] | None = None) -> GenesisView:
    if not document:
        return GenesisView()
    return GenesisView(
        document=document,
        confirmed=str(document.get("lifecycle_status") or "") == "confirmed",
        unresolved_count=len((document.get("state") or {}).get("unresolved_items") or []),
    )
