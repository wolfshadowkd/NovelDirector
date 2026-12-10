"""Genesis（初始世界状态）服务 —— Genesis v2.0 纯值与唯一真相源。

定位：作者选定一个开局镜头后，直接生成唯一、无冗余的初始状态快照。
`initialization_manifest` 由后端代码确定性计算，不让 LLM 瞎填。

没有时间轴之后，Genesis 不再接收「已发生 / 未发生」两份事件清单：开局镜头就是
t=0 的全部事实，镜头以外的人、物、信息一律视为尚未发生。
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
    _protagonist_id,
    build_genesis_with_validation,
)
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.prompt_format import prune_bible_for_prompt, render_block
from app.services.bible_spec import skeleton_only


def _is_inactive(entity: Any) -> bool:
    """`stage=inactive`：已声明但还没登台的实体，t=0 状态里不许出现。"""
    stage = (
        entity.get("stage") if isinstance(entity, dict) else getattr(entity, "stage", None)
    )
    return str(stage or "active").strip().lower() == "inactive"

logger = logging.getLogger("noveldirector.genesis")

ARTIFACT_VERSION = "2.0"

GENESIS_SYSTEM_PROMPT = """\
你是商业网络小说创作系统的 Genesis Builder。

## 任务
根据 Story Kernel、Core Bible 以及作者选定的开局镜头，实例化故事正式开始瞬间（t=0）的客观初始世界状态（Genesis）。

## 核心铁律（违者判定无效）
1. 开局镜头就是 t=0 的全部事实：
   - 镜头写明的主角必须在 character_states 里 `existence=active_on_stage`，且 `current_location_id` 等于开局地点——整部书的第一格画面不能没有主角。
   - 镜头以外的人、物、信息一律视为尚未发生：严禁写出镜头里还没出现的死亡/退婚/危机爆发、未来才获得的物品（inventory_states）、未来才觉醒的能力或知晓的秘密（knowledge_states）、尚未形成的心理执念或关系裂痕（relationship_states）。
   - 不要替故事安排「接下来会发生什么」——只交这一刻的切片。
2. 严禁虚构或篡改实体名称：
   - character_id、item_id、location_id 必须严格引用 Bible 中的原始 ID；不得擅自给既定道具、地点或人物改名（如将既定名称替换为其他近义物品）。
   - 若开局需要一个尚未在 Bible.locations 中登记的具体落脚点，可使用新语义 ID（如 loc_opening）并赋予贴合世界观的具象地名。
3. 未知不等于空：
   - 若上游资料未提及角色随身普通物资或具体持物，且没有明确说明“身无分文/两手空空”，inventory_states 留 []，并将 empty_inventory_confirmed 设为 false。
   - 只有确定开局时该角色确实没有任何相关物品，才允许设为 true 并填写原因。
4. 个人认知边界：
   - knowledge_states 仅记录各角色在 t=0 时刻【真正知道】的事实（常识基线 + 开局镜头里已呈现的信息），严禁透支 Bible 谜题的谜底或后续线索。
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
      "known_facts": ["string（t=0 时刻该角色已知的客观事实，严禁包含尚未揭晓的谜底）"]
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

## 已选定的开局镜头（t=0 唯一事实来源）
<opening_shot>
{{opening_shot_block}}
</opening_shot>

请生成 t=0 初始世界状态 Genesis JSON。
"""


def _ctx_block(value: Any) -> str:
    """紧凑 DSL（不再是缩进 JSON）。字符串形态的旧文档会先尝试解析。

    输入是给模型读的：同一份 Bible 在 indent=2 下要 979 字符，紧凑块只要 443。
    """
    return render_block(value)


def build_genesis_prompt(
    *,
    kernel: Any,
    bible: Any,
    opening_shot: dict[str, Any] | None = None,
    contract: Any = None,
) -> tuple[str, str]:
    from app.services.opening_conditions import render_opening_shot

    shot_block = render_opening_shot(opening_shot or {})

    user_text = (
        GENESIS_USER_PROMPT.replace("{{story_kernel_json}}", _ctx_block(kernel))
        .replace("{{bible_json}}", _ctx_block(prune_bible_for_prompt(bible)))
        .replace("{{opening_shot_block}}", shot_block)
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
    characters = [c for c in (characters or []) if not _is_inactive(c)]
    valid_cids = {
        getattr(c, "character_id", None) or (c.get("character_id") if isinstance(c, dict) else "")
        for c in characters
    }
    valid_cids.discard("")
    # 兜底优先落到真正的主角：取 set 的首个元素会落到字面量 "protagonist" 这种
    # 不属于 Bible 的 ID 上，下游按 character_id 关联时对不上人。
    fallback_cid = _protagonist_id(
        [
            {
                "character_id": str(
                    getattr(c, "character_id", None)
                    or (c.get("character_id") if isinstance(c, dict) else "")
                ),
                "name": "",
                "role_tier": str(
                    getattr(c, "role_tier", None)
                    or (c.get("role_tier") if isinstance(c, dict) else "")
                ),
            }
            for c in characters
        ]
    )
    valid_cids.add("protagonist")
    fallback_cid = fallback_cid or "protagonist"

    char_name_map: dict[str, str] = {}
    for c in (characters or []):
        cid = getattr(c, "character_id", None) or (c.get("character_id") if isinstance(c, dict) else "")
        cname = getattr(c, "name", None) or (c.get("name") if isinstance(c, dict) else "")
        if cid and cname:
            char_name_map[cid] = cname

    # 道具 ID 用来自愈：开局包是一次调用同时产出 Bible 与 Genesis，模型偶尔
    # 会在 Genesis 里引用一个自己「打算写」却没真正写进 key_items 的 ID。
    # 对这种引用直接降级成普通物品（item_id=None），别让整包因为一条悬空
    # 引用重来——名称还在，正文照样能写。
    key_items = getattr(bible, "key_items", None)
    if key_items is None and isinstance(bible, dict):
        key_items = bible.get("key_items") or []
    key_items = [i for i in (key_items or []) if not _is_inactive(i)]
    valid_item_ids = {
        getattr(i, "item_id", None) or (i.get("item_id") if isinstance(i, dict) else "")
        for i in key_items
    }
    valid_item_ids.discard("")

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
            if iid and iid not in valid_item_ids:
                iid = None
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
    opening_shot: dict[str, Any] | None = None,
    session: AsyncSession,
    user_id: str | None = None,
    project_id: str = "",
) -> dict[str, Any]:
    """生成 Genesis v2.0 初始世界状态（照着已选定的开局镜头）。"""
    # Genesis 在流水线上先于扩写：它读到的永远是骨架。前端会把「当前那份
    # Bible」原样传上来，若那份已经扩写，Genesis 就会读到扩写字段——于是
    # 「改扩写不影响初始状态」这条设计当场失效。投影放在服务端，不信客户端。
    bible = skeleton_only(bible) if isinstance(bible, dict) else bible

    shot = opening_shot if isinstance(opening_shot, dict) else {}
    opening_label = str(shot.get("preview") or "开局时刻")
    opening_option_id = str(shot.get("option_id") or "")

    system_prompt, user_prompt = build_genesis_prompt(
        kernel=kernel,
        bible=bible,
        opening_shot=shot,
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
        opening_label=opening_label,
        opening_option_id=opening_option_id,
        opening_shot=shot,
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


async def compile_genesis_from_payload(
    *,
    payload: Any,
    bible: Any,
    opening_shot: dict[str, Any] | None = None,
    session: AsyncSession,
    project_id: str = "",
) -> dict[str, Any]:
    """把已经拿到的 Genesis payload 编译成 Genesis v2——不再调模型。

    开局包用一次调用同时产出 `bible` 与 `genesis`；这里负责把 `genesis` 那半
    边送进与 `compile_genesis` 完全相同的归一化 / 校验链。否则两条路径会各自
    演化，出现「单请求开局能过、单独重推不能过」这种只有作者会撞上的差异。
    """
    bible = skeleton_only(bible) if isinstance(bible, dict) else bible
    shot = opening_shot if isinstance(opening_shot, dict) else {}
    opening_label = str(shot.get("preview") or "开局时刻")
    opening_option_id = str(shot.get("option_id") or "")

    llm_out = normalize_genesis_llm_output(payload, bible)
    try:
        genesis_v2 = build_genesis_with_validation(
            llm_out=llm_out,
            bible=bible,
            opening_label=opening_label,
            opening_option_id=opening_option_id,
            opening_shot=shot,
        )
    except ValueError as exc:
        # 同一份输出里先写 bible 再写 genesis，模型仍可能让两半对不上（比如
        # 主角被写成「已死亡」）。这是可重试的生成问题，不是服务端故障：
        # 原样抛 ValueError 会变成 500，作者只看到「请求失败」。
        raise HardValidationFailed(
            f"开局包的初始状态与骨架对不上：{exc}",
            details={"step": "genesis", "problems": [str(exc)]},
        ) from exc
    doc_dict = genesis_v2.model_dump(mode="json")
    doc_dict["upstream"] = await record_upstream(session, project_id)
    return {"document": doc_dict, "source": "model", "problems": []}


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
          (SELECT CASE WHEN opening_conditions IS NULL THEN 0 ELSE 1 END
             FROM projects WHERE id = CAST(:pid AS UUID)) AS opening_version
        """,
        pid=project_id,
    )
    row = rows or {}
    return {
        "bible_version": int(row.get("bible_version") or 0),
        "kernel_version": int(row.get("kernel_version") or 0),
        "opening_version": int(row.get("opening_version") or 0),
    }


async def confirm_genesis(
    session: AsyncSession,
    project_id: str,
    *,
    document: Any,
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
    """自检：这份初始状态与开局镜头是否对得上。

    真正的校验在 `build_genesis_with_validation`（写库前硬拦）。这里给界面用，
    只报「能看出来但没到硬失败」的问题：主角缺席，或者没落在开局地点。
    """
    from app.schemas.genesis import _protagonist_id

    doc = document.model_dump(mode="json") if hasattr(document, "model_dump") else document
    if not isinstance(doc, dict):
        return []
    state = doc.get("state") if isinstance(doc.get("state"), dict) else doc
    states = [cs for cs in (state.get("character_states") or []) if isinstance(cs, dict)]
    if not states:
        return [{"field": "character_states", "issue": "初始状态里没有任何人物状态"}]

    problems: list[dict[str, str]] = []
    location_id = str((state.get("starting_location") or {}).get("location_id") or "")
    protagonist_id = _protagonist_id([]) or next(
        (
            str(cs.get("character_id"))
            for cs in states
            if "protagonist" in str(cs.get("character_id") or "")
        ),
        "",
    )
    protagonist = next(
        (cs for cs in states if str(cs.get("character_id")) == protagonist_id), None
    )
    if protagonist is None:
        problems.append({"field": "character_states", "issue": "初始状态缺少主角"})
    else:
        if protagonist.get("existence") != "active_on_stage":
            problems.append(
                {
                    "field": "character_states",
                    "issue": "主角在 t=0 不是「在场」状态，与开局镜头矛盾",
                }
            )
        if location_id and protagonist.get("current_location_id") not in (None, "", location_id):
            problems.append(
                {
                    "field": "starting_location",
                    "issue": "主角当前位置与开局地点不一致",
                }
            )
    return problems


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
