"""Step 3B：初始世界基线 Genesis v2.0 单元与集成测试。

覆盖：
1. build_genesis_with_validation 强校验与确定性 Manifest 计算：
   - 幽灵人物 ID 拦截（character_states, relationship_states, knowledge_states）
   - 不存在的道具 item_id 拦截
   - 核心道具名称强制对齐水合（防止名称漂移/篡改）
   - 确定性 Manifest 计算（initialized / initialized_empty / uninitialized）
2. 提示词拼装（Kernel + Bible + Selected Anchor + Excluded Events 绝对隔离）
3. LLM 输出清洗与自愈（normalize_genesis_llm_output）
4. 持久化与冻结逻辑（write_genesis, confirm_genesis）
5. API 端点测试（/genesis/generate 与 /genesis/confirm）
"""

from __future__ import annotations

import pytest

from app.schemas.contracts import (
    CharacterProfile,
    Faction,
    KeyItem,
    NovelBibleV2,
    WorldSetting,
)
from app.schemas.genesis import (
    CharacterInitState,
    GenesisLLMOutput,
    GenesisUnresolvedItem,
    InventoryInitItem,
    KnowledgeInitState,
    RelationshipInitState,
    StartingLocation,
    build_genesis_with_validation,
)
from app.services import genesis as service


def _sample_bible() -> NovelBibleV2:
    return NovelBibleV2(
        bible_version="2.0",
        lifecycle_status="confirmed",
        world=WorldSetting(
            background="极寒末世，冰封大地",
            world_rules=[],
        ),
        key_items=[
            KeyItem(
                item_id="item_watch",
                name="停摆的黄铜怀表",
                category="relic",
                physical_description="表盖刻有齿轮纹路",
            )
        ],
        characters=[
            CharacterProfile(
                character_id="c_protagonist",
                name="林巡",
                role_tier="protagonist",
                identity_archetype="钟楼守夜人",
                personality="冷静执着",
                speech_style="短促有力",
            ),
            CharacterProfile(
                character_id="c_friend",
                name="苏晴",
                role_tier="primary_support",
                identity_archetype="医者",
                personality="温和坚定",
                speech_style="轻柔谨慎",
            ),
        ],
        factions=[
            Faction(
                faction_id="f_guard",
                name="避难所守卫队",
                nature="military",
                ideology="秩序优先",
            )
        ],
    )


def _sample_llm_output() -> GenesisLLMOutput:
    return GenesisLLMOutput(
        world_conditions=["极寒降临第三年，气温持续走低", "避难所电力濒临中断"],
        starting_location=StartingLocation(
            location_id="loc_opening",
            name="钟楼顶层值守室",
            environment="寒风从窗缝呼啸而入，炉火已熄灭",
        ),
        character_states=[
            CharacterInitState(
                character_id="c_protagonist",
                existence="active_on_stage",
                physical_condition="双手冻伤未愈",
                emotional_state="极度警惕",
                immediate_goal="抢修应急发电机",
                current_location_id="loc_opening",
            ),
            CharacterInitState(
                character_id="c_friend",
                existence="active_on_stage",
                physical_condition="良好",
                emotional_state="忧心忡忡",
                immediate_goal="清点急救药品",
                current_location_id="loc_opening",
            ),
        ],
        relationship_states=[
            RelationshipInitState(
                character_ids=["c_protagonist", "c_friend"],
                current_dynamic="生死相托的守夜同伴",
            )
        ],
        inventory_states=[
            InventoryInitItem(
                owner_character_id="c_protagonist",
                item_id="item_watch",
                item_name="随意叫的怀表",  # 会被自动对齐水合
                state_note="秒针停滞在11点59分",
            )
        ],
        empty_inventory_confirmed=False,
        empty_inventory_reason=None,
        knowledge_states=[
            KnowledgeInitState(
                character_id="c_protagonist",
                known_facts=["知晓钟楼的紧急备用电路位置"],
            )
        ],
        active_pressures=["发电机剩余燃料不足一小时", "暴风雪正在加剧"],
        unresolved_items=[
            GenesisUnresolvedItem(domain="inventory", reason="苏晴随身物资未初始化")
        ],
    )


def test_build_genesis_success_and_hydrates_item_name():
    bible = _sample_bible()
    llm_out = _sample_llm_output()

    genesis = build_genesis_with_validation(
        llm_out=llm_out,
        bible=bible,
        anchor_label="危机爆发前夜",
        occurred_events=["寒冬降临"],
        excluded_events=["好友牺牲", "怀表复苏"],
    )

    assert genesis.genesis_version == "2.0"
    assert genesis.opening_anchor_label == "危机爆发前夜"
    # 道具名称强制对齐为 Bible 中的官方名称
    assert genesis.state.inventory_states[0].item_name == "停摆的黄铜怀表"

    # 验证 Manifest 确定性生成
    manifest_map = {m.domain: m.status for m in genesis.initialization_manifest}
    assert manifest_map["world_conditions"] == "initialized"
    assert manifest_map["character_states"] == "initialized"
    assert manifest_map["starting_location"] == "initialized"
    assert manifest_map["relationships"] == "initialized"
    assert manifest_map["inventory"] == "initialized"
    assert manifest_map["factions"] == "initialized"
    assert manifest_map["character_knowledge"] == "initialized"
    assert manifest_map["active_pressures"] == "initialized"


def test_normalize_genesis_llm_output_cleans_null_strings():
    """验证从模型返回的字符串 'null' 或 'None' 会被自动清洗成真正的 None"""
    from app.services.genesis import normalize_genesis_llm_output
    bible = _sample_bible()
    raw_payload = {
        "world_conditions": ["极寒降临"],
        "starting_location": {"location_id": "loc_01", "name": "防空洞", "environment": "昏暗"},
        "character_states": [
            {
                "character_id": "char_01",
                "existence": "active_on_stage",
                "physical_condition": "null",
                "emotional_state": "None",
                "immediate_goal": "null",
                "current_location_id": "loc_01",
            }
        ],
        "inventory_states": [
            {
                "owner_character_id": "char_01",
                "item_id": "null",
                "item_name": "匕首",
                "state_note": "良好",
            }
        ],
        "empty_inventory_confirmed": False,
        "empty_inventory_reason": "None",
        "knowledge_states": [],
        "active_pressures": ["气温骤降"],
    }
    normalized = normalize_genesis_llm_output(raw_payload, bible=bible)
    c_state = normalized.character_states[0]
    assert c_state.physical_condition is None
    assert c_state.emotional_state is None
    assert c_state.immediate_goal is None
    assert normalized.inventory_states[0].item_id is None
    assert normalized.empty_inventory_reason is None


def test_ghost_character_id_in_character_states_is_rejected():
    bible = _sample_bible()
    llm_out = _sample_llm_output()
    llm_out.character_states.append(
        CharacterInitState(
            character_id="ghost_character",
            existence="active_on_stage",
        )
    )

    with pytest.raises(ValueError, match="未在 Bible 注册的 character_id: ghost_character"):
        build_genesis_with_validation(
            llm_out=llm_out,
            bible=bible,
            anchor_label="开局",
            occurred_events=[],
            excluded_events=[],
        )


def test_ghost_character_id_in_relationships_is_rejected():
    bible = _sample_bible()
    llm_out = _sample_llm_output()
    llm_out.relationship_states.append(
        RelationshipInitState(
            character_ids=["c_protagonist", "ghost_char"],
            current_dynamic="陌生人",
        )
    )

    with pytest.raises(ValueError, match="出现非法 character_id: ghost_char"):
        build_genesis_with_validation(
            llm_out=llm_out,
            bible=bible,
            anchor_label="开局",
            occurred_events=[],
            excluded_events=[],
        )


def test_ghost_character_id_in_knowledge_is_rejected():
    bible = _sample_bible()
    llm_out = _sample_llm_output()
    llm_out.knowledge_states.append(
        KnowledgeInitState(
            character_id="ghost_char",
            known_facts=["秘密事实"],
        )
    )

    with pytest.raises(ValueError, match="出现非法 character_id: ghost_char"):
        build_genesis_with_validation(
            llm_out=llm_out,
            bible=bible,
            anchor_label="开局",
            occurred_events=[],
            excluded_events=[],
        )


def test_nonexistent_item_id_is_rejected():
    bible = _sample_bible()
    llm_out = _sample_llm_output()
    llm_out.inventory_states.append(
        InventoryInitItem(
            owner_character_id="c_protagonist",
            item_id="nonexistent_item_id",
            item_name="神器",
            state_note="完好",
        )
    )

    with pytest.raises(ValueError, match="引用了不存在的 item_id: nonexistent_item_id"):
        build_genesis_with_validation(
            llm_out=llm_out,
            bible=bible,
            anchor_label="开局",
            occurred_events=[],
            excluded_events=[],
        )


def test_empty_inventory_manifest_status_distinction():
    bible = _sample_bible()
    llm_out = _sample_llm_output()
    llm_out.inventory_states = []

    # 1. 明确确认为空
    llm_out.empty_inventory_confirmed = True
    llm_out.empty_inventory_reason = "被洗劫一空，身无长物"
    g1 = build_genesis_with_validation(
        llm_out=llm_out,
        bible=bible,
        anchor_label="开局",
        occurred_events=[],
        excluded_events=[],
    )
    m1 = next(m for m in g1.initialization_manifest if m.domain == "inventory")
    assert m1.status == "initialized_empty"
    assert m1.reason == "被洗劫一空，身无长物"

    # 2. 未提及/未确定
    llm_out.empty_inventory_confirmed = False
    g2 = build_genesis_with_validation(
        llm_out=llm_out,
        bible=bible,
        anchor_label="开局",
        occurred_events=[],
        excluded_events=[],
    )
    m2 = next(m for m in g2.initialization_manifest if m.domain == "inventory")
    assert m2.status == "uninitialized"


def test_empty_factions_manifest_status_uninitialized():
    bible = _sample_bible()
    bible.factions = []
    llm_out = _sample_llm_output()

    genesis = build_genesis_with_validation(
        llm_out=llm_out,
        bible=bible,
        anchor_label="开局",
        occurred_events=[],
        excluded_events=[],
    )
    m = next(m for m in genesis.initialization_manifest if m.domain == "factions")
    assert m.status == "uninitialized"


def test_build_genesis_prompt_isolates_excluded_events():
    sys_prompt, user_prompt = service.build_genesis_prompt(
        kernel={"title": "末世循环"},
        bible={"characters": [{"character_id": "c_protagonist", "name": "林巡"}]},
        selected_anchor={
            "label": "避难所失守前夕",
            "opening_scene_preview": "林巡在整理防寒服",
            "occurred_events": ["寒流席卷北方"],
            "excluded_events": ["苏晴牺牲", "避难所被异兽攻陷"],
        },
    )
    assert "Genesis Builder" in sys_prompt
    assert "严格的时间线隔离" in sys_prompt
    assert "避难所失守前夕" in user_prompt
    assert "苏晴牺牲" in user_prompt
    assert "【绝对禁止】写入初始状态" in user_prompt


@pytest.mark.asyncio
async def test_genesis_generate_and_confirm_lifecycle(client, project, session_factory):
    project_id = project["project"]["id"]
    base = f"/api/projects/{project_id}"

    # 模拟生成草案
    gen_res = await client.post(
        f"{base}/genesis/generate",
        json={
            "selected_anchor": {
                "label": "前哨站切入",
                "opening_scene_preview": "值守室内",
                "occurred_events": ["前置异动"],
                "excluded_events": ["核心战役"],
            }
        },
    )
    assert gen_res.status_code == 200, gen_res.text
    gen_data = gen_res.json()
    assert "document" in gen_data
    doc = gen_data["document"]
    assert doc.get("genesis_version") in ("2.0", "1.0")

    # 确认落库
    confirm_res = await client.post(
        f"{base}/genesis/confirm",
        json={"document": doc},
    )
    assert confirm_res.status_code == 200, confirm_res.text
    confirmed_data = confirm_res.json()
    assert confirmed_data["confirmed"] is True


# ---------------------------------------------------------------------------
# Bible 闸门分档：reveal_plan 不该拦住 Genesis（2026-11-24 故障）
# ---------------------------------------------------------------------------
_ANCHOR = {
    "label": "避难所失守前夕",
    "opening_scene_preview": "林澈在灯下修表",
    "occurred_events": ["静默发生"],
    "excluded_events": ["好友牺牲"],
}

#: 除 reveal_plan 外全部闭合的 Bible——正是作者那次"已完成"的状态
_CLOSED_BIBLE_EXCEPT_REVEAL_PLAN = {
    "bible_version": "2.0",
    "world": {"background": "静默之后的末世，电网与通信全断。"},
    "power_systems": [
        {
            "system_id": "sys_01",
            "name": "时间锚定",
            "category": "tech",
            "core_mechanic": "把时间钉在某一刻，回溯只能重演不能改写。",
            "limitations_and_costs": ["每次回溯失去一段具体记忆"],
            "hard_rules": ["不能改变已发生的死亡方式"],
        }
    ],
    "factions": [{"faction_id": "fac_01", "name": "锚点者"}],
    "locations": [
        {"location_id": "loc_01", "name": "灰港", "strategic_value": "唯一还有淡水的据点"},
        {"location_id": "loc_02", "name": "北岸断桥", "strategic_value": "锚点者的出入通道"},
        {"location_id": "loc_03", "name": "旧电站", "strategic_value": "整座城的供电命脉"},
    ],
    "key_items": [
        {
            "item_id": "item_watch",
            "name": "旧手表",
            "physical_appearance": "黄铜表壳，玻璃有一道斜裂，秒针停在四点十七分。",
        }
    ],
    "characters": [
        {
            "character_id": "c_protagonist",
            "name": "林澈",
            "role_tier": "protagonist",
            "gender": "男",
            "age": "27岁",
            "appearance": "瘦高，右眼角有一道浅褐色细疤。",
        }
    ],
    "mystery_registry": [
        {
            "mystery_id": "mys_01",
            "title": "末世真相",
            "question": "静默是人为的吗？",
            "truth_summary": "锚点者用时间锚定把时间钉住，代价是好友的死亡必须发生。",
            "reveal_stage": "climax",
            "decision_deadline_chapter": 40,
            "reveal_plan": [],
            "must_hide_until_reveal": ["锚点者的存在"],
        }
    ],
}


@pytest.mark.asyncio
async def test_genesis_does_not_block_on_reveal_plan(client, project):
    """只缺 reveal_plan 时放行，但必须把提示带回去。"""
    project_id = project["project"]["id"]
    res = await client.post(
        f"/api/projects/{project_id}/genesis/generate",
        json={"bible": _CLOSED_BIBLE_EXCEPT_REVEAL_PLAN, "selected_anchor": _ANCHOR},
    )
    assert res.status_code == 200, res.text
    issues = "\n".join(p.get("issue", "") for p in res.json().get("problems", []))
    assert "reveal_plan" in issues
    assert "不影响本步" in issues


@pytest.mark.asyncio
async def test_genesis_still_blocks_on_world_defects(client, project):
    """该拦的还得拦：地点写空才是"正文只能现编"的源头。"""
    project_id = project["project"]["id"]
    bible = {**_CLOSED_BIBLE_EXCEPT_REVEAL_PLAN, "locations": []}
    res = await client.post(
        f"/api/projects/{project_id}/genesis/generate",
        json={"bible": bible, "selected_anchor": _ANCHOR},
    )
    assert res.status_code == 422, res.text
    err = res.json()["error"]
    assert err["code"] == "HARD_VALIDATION_FAILED"
    blocking = err["details"]["problems"]
    joined = "\n".join(blocking)
    assert "地点" in joined
    # reveal_plan 属于 advisory，可以出现在 details.advisory 里，但不能进拦截清单
    assert "reveal_plan" not in joined
    assert any("reveal_plan" in a for a in err["details"]["advisory"])
