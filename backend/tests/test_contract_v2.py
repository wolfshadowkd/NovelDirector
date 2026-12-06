import pytest
from app.schemas.contract_v2 import (
    CharacterVoiceGuard,
    SemanticGuardrailsLLMOutput,
    StyleAndToneGuard,
)
from app.services.contract_v2 import (
    compile_baseline_contract,
    upgrade_to_structural_contract,
)


@pytest.fixture
def mock_kernel():
    return {
        "story_identity": {"primary_genre": "末世", "tone_execution": "冷峻压迫与人性微光"},
        "protagonist_core": {"temperament": "冷静克制，利益优先但有底线"},
        "commercial_positioning": {"execution_risks": ["避免前期节奏过于拖沓"]},
        "creative_boundaries": {
            "must_preserve": ["保留时间循环机制的不可预测性"],
            "must_avoid": ["严禁给主角机械降神式的无敌金手指"],
        },
    }


@pytest.fixture
def mock_bible():
    return {
        "characters": [
            {
                "character_id": "c_protagonist",
                "name": "陆沉",
                "role_tier": "protagonist",
                "identity": "幸存者",
                "personality": "冷静克制",
                "speech_style": "短促有力，直击要害",
                "stable_traits": ["冷静", "谨慎"],
                "baseline_goal": "活过第三次循环",
            },
            {
                "character_id": "c_partner",
                "name": "苏晓",
                "role_tier": "key_partner",
                "identity": "搜寻队副队长",
                "personality": "热忱乐观",
                "speech_style": "幽默爽朗，爱开玩笑",
                "stable_traits": ["勇敢", "乐观"],
                "baseline_goal": "保护避难所同伴",
            },
        ],
        "relationships": [],
        "world": {
            "world_rules": [
                {"rule_id": "wr_1", "name": "黑雾侵蚀", "description": "暴露在黑雾中超过3分钟将发生畸变"}
            ]
        },
        "power_systems": [
            {
                "system_id": "ps_1",
                "name": "回溯怀表",
                "limitations_and_costs": ["每次回溯消耗10%寿命", "记忆保留但身体重置"],
            }
        ],
        "mystery_registry": [
            {
                "mystery_id": "m_1",
                "question": "黑雾降临的源头是什么？",
                "truth_summary": None,
                "reveal_stage": "finale",
                "must_hide_until_reveal": ["源头是人类军方的空间折叠实验"],
            }
        ],
        "unresolved_items": [
            {"domain": "faction", "field": "factions", "reason": "第1卷未涉及外部势力"}
        ],
    }


@pytest.fixture
def mock_genesis():
    return {
        "opening_anchor_label": "末日倒计时3小时：主角发现停滞怀表",
        "excluded_events": ["好友苏晓为掩护主角牺牲", "怀表发生第2次深度同调"],
    }


def test_compile_baseline_contract_deterministic(mock_kernel, mock_bible, mock_genesis):
    llm_output = SemanticGuardrailsLLMOutput(
        character_voice_guards=[
            CharacterVoiceGuard(
                character_id="c_protagonist",
                character_name="陆沉",
                must_reflect=["行动果断", "话少但句句扣死生存目标"],
                forbidden_ooc=["情绪失控嚎啕大哭", "无脑逞英雄"],
            )
        ],
        style_and_tone_guard=StyleAndToneGuard(
            tone_rules=["强化环境压迫感", "对话精简生动"],
            banned_jargon_or_cliches=["倒吸一口凉气", "恐怖如斯"],
        ),
        baseline_conflict_warnings=[],
    )

    contract = compile_baseline_contract(
        kernel=mock_kernel,
        bible=mock_bible,
        genesis=mock_genesis,
        llm_guards=llm_output,
    )

    assert contract.contract_version == "2.0"
    assert contract.contract_stage == "baseline"
    # 验证时间线禁区：100% 由 Genesis.excluded_events 编译
    assert len(contract.timeline_guards) == 2
    assert contract.timeline_guards[0].event_description == "好友苏晓为掩护主角牺牲"
    assert contract.timeline_guards[0].unlocked is False

    # 验证剧透保密锁：来自 Bible.mystery_registry
    assert len(contract.secrecy_guards) == 1
    assert contract.secrecy_guards[0].mystery_id == "m_1"
    assert "源头是人类军方的空间折叠实验" in contract.secrecy_guards[0].must_hide_items

    # 验证规则上限：来自 world_rules & power_systems
    assert len(contract.rule_ceilings) == 2
    assert contract.rule_ceilings[0].name == "黑雾侵蚀"
    assert "每次回溯消耗10%寿命" in contract.rule_ceilings[1].constraint

    # 验证未决字段
    assert len(contract.open_undecided_fields) == 1
    assert "faction.factions" in contract.open_undecided_fields[0]

    # 验证必须保留/避免
    assert contract.must_preserve == ["保留时间循环机制的不可预测性"]
    assert contract.must_avoid == ["严禁给主角机械降神式的无敌金手指"]

    # 验证人物防 OOC
    assert len(contract.character_voice_guards) == 1
    assert contract.character_voice_guards[0].character_name == "陆沉"


def test_compile_baseline_contract_with_milestone_resolution(mock_kernel, mock_bible):
    genesis = {
        "excluded_events": ["M5", "M6"],
    }
    opening = {
        "story_milestones": [
            {"milestone_id": "M5", "summary": "苏晓为救避难所牺牲"},
            {"milestone_id": "M6", "summary": "怀表发生深度同调破损"},
        ]
    }
    contract = compile_baseline_contract(
        kernel=mock_kernel,
        bible=mock_bible,
        genesis=genesis,
        llm_guards=None,
        opening=opening,
    )
    assert len(contract.timeline_guards) == 2
    assert contract.timeline_guards[0].event_description == "M5：苏晓为救避难所牺牲"
    assert "在事件「M5：苏晓为救避难所牺牲」正式发生并提交前" in contract.timeline_guards[0].blocking_rule
    assert contract.timeline_guards[1].event_description == "M6：怀表发生深度同调破损"



def test_upgrade_to_structural_contract(mock_kernel, mock_bible, mock_genesis):
    baseline = compile_baseline_contract(
        kernel=mock_kernel,
        bible=mock_bible,
        genesis=mock_genesis,
        llm_guards=None,
    )
    assert baseline.contract_stage == "baseline"
    assert baseline.structural_obligations is None

    architecture = {
        "ending_requirements": {
            "required_resolutions": [{"question": "怀表的真正归属？"}],
            "outcome_boundaries": [{"boundary_type": "prohibited", "description": "全员无意义团灭"}],
        },
        "story_spine": {
            "core_causal_chain": [{"content": "起因：黑雾突降"}, {"content": "经过：初次循环破局"}],
        },
    }

    plan = {
        "chapters": [
            {
                "chapter_no": 1,
                "must_happen": ["主角拿到怀表", "避难所警报响起", "主角拿到怀表"],  # 测试去重
                "hook_type": "倒计时逼近悬念",
                "target_beat_count": 7,
            },
            {
                "chapter_no": 2,
                "must_happen": ["首次遭遇畸变体"],
                "hook_type": "同伴遇袭",
                "target_beat_count": 7,
            },
        ],
        "foreshadow_windows": [
            {
                "foreshadow_id": "fw_1",
                "description": "怀表背面的神秘刻字",
                "plant_by_chapter": 1,
                "no_reveal_before_chapter": 3,
                "close_by_chapter": 5,
            }
        ],
    }

    new_guards = [
        CharacterVoiceGuard(
            character_id="c_new",
            character_name="林巡查官",
            must_reflect=["冷酷制度执行者"],
            forbidden_ooc=["违抗军令私自放人"],
        )
    ]

    structural = upgrade_to_structural_contract(
        baseline=baseline,
        bible_v1=mock_bible,
        architecture=architecture,
        plan=plan,
        new_char_guards=new_guards,
    )

    assert structural.contract_stage == "structural"
    assert structural.structural_obligations is not None
    # 验证去重
    assert len(structural.structural_obligations.chapter_obligations[0].must_happen) == 2
    assert structural.structural_obligations.chapter_obligations[0].must_happen == ["主角拿到怀表", "避难所警报响起"]
    # 验证结局边界与因果链
    assert "怀表的真正归属？" in structural.structural_obligations.required_resolutions
    assert "全员无意义团灭" in structural.structural_obligations.prohibited_endings
    # 验证新角色护栏增量合并
    char_ids = {g.character_id for g in structural.character_voice_guards}
    assert "c_new" in char_ids


def test_app_openapi_includes_contract_v2_endpoints():
    from app.main import app

    openapi = app.openapi()
    assert "/api/projects/{project_id}/contract/v2/compile-baseline" in openapi["paths"]
    assert "/api/projects/{project_id}/bible/sync" in openapi["paths"]
    assert "/api/projects/{project_id}/contract/v2/upgrade-structural" in openapi["paths"]
    assert "/api/projects/{project_id}/runtime-state/v2/init" in openapi["paths"]


@pytest.mark.asyncio
async def test_compile_baseline_contract_endpoint_success(client, project, mock_kernel, mock_bible, mock_genesis):
    pid = project["project"]["id"]
    res = await client.post(
        f"/api/projects/{pid}/contract/v2/compile-baseline",
        json={
            "kernel": mock_kernel,
            "bible": mock_bible,
            "genesis": mock_genesis,
        },
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert "contract" in data
    # 端点落的是新的 Story Contract（八类约束），不再组装 StoryContractV2：
    # 后者把开局禁区与章节路标写进了契约，那些属于 Genesis 与规划。
    contract = data["contract"]
    assert contract["contract_version"] == "1.0"
    assert contract["contract_type"] == "baseline"
    assert isinstance(contract["narrative_constraints"], dict)
    assert isinstance(contract["conflict_resolution"], dict)
    assert "problems" in data


def test_compile_baseline_contract_supports_climax_reveal_stage(mock_kernel, mock_bible, mock_genesis):
    mock_bible["mystery_registry"] = [
        {
            "mystery_id": "m_climax",
            "question": "终局前夜的叛徒是谁？",
            "reveal_stage": "climax",
            "must_hide_until_reveal": ["副队长是双面间谍"],
        }
    ]
    contract = compile_baseline_contract(
        kernel=mock_kernel,
        bible=mock_bible,
        genesis=mock_genesis,
    )
    assert len(contract.secrecy_guards) == 1
    assert contract.secrecy_guards[0].reveal_stage == "climax"
    assert contract.secrecy_guards[0].must_hide_items == ["副队长是双面间谍"]



