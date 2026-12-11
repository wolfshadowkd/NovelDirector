import pytest
from app.schemas.contracts import NovelBibleV2
from app.schemas.contract_v2 import ChapterObligation, StoryContractV2, StructuralObligations, StyleAndToneGuard
from app.schemas.genesis import (
    CharacterInitState,
    GenesisLLMOutput,
    GenesisV2,
    InventoryInitItem,
    KnowledgeInitState,
    ManifestEntry,
    RelationshipInitState,
    StartingLocation,
)
from app.services.runtime_state import init_runtime_state_v2


@pytest.fixture
def mock_genesis():
    llm_output = GenesisLLMOutput(
        starting_location=StartingLocation(
            location_id="loc_shelter",
            name="地下庇护所",
            environment="阴冷潮湿的地下二层通道",
        ),
        character_states=[
            CharacterInitState(
                character_id="c_protagonist",
                existence="active_on_stage",
                physical_condition="右臂轻微擦伤",
                emotional_state="高度戒备",
                starting_location_id="loc_shelter",
                immediate_goal="赶往配电房重启发电机",
            )
        ],
        relationship_states=[
            RelationshipInitState(
                character_ids=["c_protagonist", "c_partner"],
                relation_type="并肩战友",
                affinity=60,
                trust=80,
                current_dynamic="互相信任",
            )
        ],
        inventory_states=[
            InventoryInitItem(
                owner_character_id="c_protagonist",
                item_id="item_watch",
                item_name="银色停滞怀表",
                state_note="指针静止在 11:45",
            )
        ],
        knowledge_states=[
            KnowledgeInitState(
                character_id="c_protagonist",
                known_facts=["电网跳闸绝非意外", "避难所备用电源只能撑30分钟"],
            )
        ],
        world_conditions=["黑雾浓度缓慢上升", "室外气温骤降至零下5度"],
        active_pressures=["30分钟倒计时"],
    )
    return GenesisV2(
        opening_option_id="A",
        opening_label="危机爆发前10分钟",
        state=llm_output,
        initialization_manifest=[
            ManifestEntry(domain="character", entity_id="c_protagonist", status="initialized", reason="登场主角")
        ],
    )


@pytest.fixture
def mock_bible():
    return NovelBibleV2(
        world={"background_rules": "末日废土", "world_rules": []},
        power_systems=[],
        factions=[],
        locations=[],
        key_items=[],
        characters=[
            {
                "character_id": "c_protagonist",
                "name": "陆沉",
                "role_tier": "protagonist",
                "identity": "幸存者",
                "personality": "冷静果敢",
                "speech_style": "言简意赅",
                "stable_traits": ["谨慎"],
                "baseline_goal": "活过今天",
            }
        ],
        relationships=[],
        mystery_registry=[
            {
                "mystery_id": "m_fog",
                "question": "黑雾从何而来？",
                "truth_summary": None,
                "reveal_stage": "late",
            }
        ],
        common_knowledge_baseline=[],
        unresolved_items=[],
    )


@pytest.fixture
def mock_contract():
    return StoryContractV2(
        contract_stage="structural",
        style_and_tone_guard=StyleAndToneGuard(tone_rules=["注重细节描写"], banned_jargon_or_cliches=[]),
        structural_obligations=StructuralObligations(
            chapter_obligations=[
                ChapterObligation(
                    chapter_no=1,
                    must_happen=["重启发电机", "发现电缆被人工切断"],
                    hook_type="发现内鬼脚印",
                    exact_beat_count=7,
                )
            ]
        ),
    )


def test_init_runtime_state_v2(mock_genesis, mock_bible, mock_contract):
    architecture = {
        "narrative_threads": [
            {"thread_id": "t_power", "name": "配电危机线", "thread_type": "main"}
        ]
    }
    plan = {
        "foreshadow_windows": [
            {"foreshadow_id": "fw_cable", "description": "切断电缆的特殊工具痕迹", "close_by_chapter": 3}
        ]
    }

    state = init_runtime_state_v2(
        story_id="proj_123",
        genesis=mock_genesis,
        bible=mock_bible,
        contract=mock_contract,
        architecture=architecture,
        plan=plan,
    )

    # 验证基础元信息
    assert state.story_id == "proj_123"
    assert state.state_version == 0
    assert state.chapter_no == 1
    assert state.beat_no == 0

    # 验证快照层映射
    ws = state.world_snapshot
    assert ws.active_location_id == "loc_shelter"
    assert ws.active_location_env == "阴冷潮湿的地下二层通道"
    assert "c_protagonist" in ws.character_states
    p_state = ws.character_states["c_protagonist"]
    assert p_state.name == "陆沉"
    assert p_state.role_tier == "protagonist"
    assert p_state.physical_condition == "右臂轻微擦伤"
    assert p_state.emotional_state == "高度戒备"

    # 验证道具层与持久性
    assert len(ws.inventory_states) == 1
    assert ws.inventory_states[0].item_name == "银色停滞怀表"
    assert ws.inventory_states[0].persistence == "standard"

    # 验证认知层
    assert "c_protagonist" in ws.knowledge_states
    assert len(ws.knowledge_states["c_protagonist"].facts) == 2

    # 验证叙事追踪器层
    nt = state.narrative_tracker
    assert "t_power" in nt.threads
    assert "fw_cable" in nt.foreshadows
    assert "m_fog" in nt.mysteries
    assert nt.unlocked_timeline_guards == []
    # 验证第 1 章 must_happen
    assert len(nt.current_chapter_must_happen) == 2
    assert nt.current_chapter_must_happen[0].description == "重启发电机"
    assert nt.current_chapter_must_happen[0].fulfilled is False

    # 验证正文防复读上下文
    assert state.editorial_context.last_beat_ending_state is None
    assert state.editorial_context.recent_phrase_frequency == {}


def test_init_without_architecture_falls_back_to_a_default_thread(
    mock_genesis, mock_bible, mock_contract
):
    """没有架构的书（新书立项期 / 旧数据已清空）也要能开局。

    `init_runtime_state_v2` 从架构继承叙事线与人物弧光；架构为 None 时不能
    崩，退化出一条默认主线，后续章节再由规划补上。
    """
    state = init_runtime_state_v2(
        story_id="proj_no_arch",
        genesis=mock_genesis,
        bible=mock_bible,
        contract=mock_contract,
        architecture=None,
    )

    assert state.state_version == 0
    assert list(state.narrative_tracker.threads) == ["t1"]
    assert state.narrative_tracker.threads["t1"].thread_type == "main"
