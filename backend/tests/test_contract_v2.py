import pytest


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
        "opening_option_id": "A",
        "opening_label": "末日倒计时3小时：主角发现停滞怀表",
        "state": {"starting_location": {"location_id": "loc_clock", "name": "钟楼"}},
    }



def test_app_openapi_includes_contract_v2_endpoints():
    from app.main import app

    openapi = app.openapi()
    assert "/api/projects/{project_id}/contract/v2/compile-baseline" in openapi["paths"]
    assert "/api/projects/{project_id}/bible/sync" in openapi["paths"]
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
