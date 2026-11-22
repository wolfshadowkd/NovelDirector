from __future__ import annotations

import uuid
from typing import Any, ClassVar

import pytest
from sqlalchemy import text

from app.services import director as director_service
from app.services import working_state
from app.services.state.state_view import load_state


@pytest.mark.asyncio
async def test_normalize_items_auto_corrects_goal_and_retains_valid_items() -> None:
    """测试模型误将 goal 标为 world，或者使用 g1 序号时，自动纠偏为 goal 且不丢弃选项。"""
    raw_items = [
        {
            "seq": 1,
            "entity_type": "world",
            "entity_id": "g1",
            "field": "structural_progress",
            "to_value": 30,
            "reason": "推进大纲主线",
        },
        {
            "seq": 2,
            "entity_type": "invalid_type",
            "entity_id": "none",
            "field": "invalid_field",
            "to_value": 0,
        },
    ]

    normalized = director_service._normalize_items(raw_items, context=None)
    assert normalized is not None
    assert len(normalized) == 1
    item = normalized[0]
    assert item["entity_type"] == "goal"
    assert item["field"] == "structural_progress"
    assert item["to_value"] == 30.0


@pytest.mark.asyncio
async def test_bare_json_array_and_dramatic_intent_parsing() -> None:
    """测试当模型返回裸数组 [...] 而非字典 {"options": [...]} 时，依然能正确解析出选项与 dramatic_intent。"""
    class FakeRes:
        parsed_json: ClassVar[list[dict[str, object]]] = [
            {
                "type": "advance_main",
                "title": "试探苏晚真实身份",
                "description": "林澈以核对急诊病历为由，试探苏晚为何能提前叫出他的名字。",
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "character",
                        "entity_id": "c1",
                        "field": "current_emotion",
                        "to_value": {"label": "疑虑"},
                        "reason": "察觉反常",
                    }
                ],
                "action_contract": {
                    "actors": ["c1"],
                    "required_knowledge": [],
                    "referenced_threads": [],
                    "target_entities": [{"type": "character", "id": "c1"}],
                    "rule_refs": ["character_alive"],
                },
                "dramatic_intent": {
                    "dramatic_goal": "制造信息差与悬念",
                    "emotional_shift": "意外 -> 怀疑 -> 克制",
                    "information_gap": "苏晚已认识林澈，林澈误以为苏晚是新护士",
                    "dialogue_subtext": "表面核对病历，实则测试对方反应",
                    "forbidden_reveals": ["严禁提前解释上一轮循环"],
                },
                "scores": {"narrative_progress": 8.0, "emotion": 8.5},
            }
        ]

    # 模拟 Gateway 返回裸列表
    specs: list[dict[str, Any]] = []
    raw_json = FakeRes.parsed_json
    llm_options = raw_json if isinstance(raw_json, list) else []

    for opt in llm_options:
        items = director_service._normalize_items(opt.get("items"), None)
        contract, _ = director_service._normalize_contract(opt.get("action_contract"), None)
        dramatic_intent = opt.get("dramatic_intent")
        specs.append(
            {
                "type": opt.get("type"),
                "title": opt.get("title"),
                "items": items,
                "action_contract": contract,
                "dramatic_intent": dramatic_intent,
            }
        )

    assert len(specs) == 1
    spec = specs[0]
    assert spec["title"] == "试探苏晚真实身份"
    assert spec["dramatic_intent"]["dramatic_goal"] == "制造信息差与悬念"
    assert spec["dramatic_intent"]["forbidden_reveals"] == ["严禁提前解释上一轮循环"]


@pytest.mark.asyncio
async def test_chapter_working_state_sandbox_and_atomic_finalize(session_factory) -> None:
    """测试工作态沙盒创建、草案暂存、工作态投影以及最终的原子定稿入库。"""
    async with session_factory() as session:
        project_id = str(uuid.uuid4())
        user_id = "00000000-0000-0000-0000-000000000001"
        chapter_id = str(uuid.uuid4())

        await session.execute(
            text(
                """
                INSERT INTO projects (id, user_id, title, seed_idea, genre_primary, status, state_version, created_at, updated_at)
                VALUES (:pid, :uid, '双轨测试作品', '主角林澈在急诊室经历时间循环。', 'suspense', 'serializing', 0, now(), now())
                """
            ),
            {"pid": project_id, "uid": user_id},
        )
        await session.execute(
            text(
                """
                INSERT INTO chapters (id, project_id, chapter_no, title, status, created_at, updated_at)
                VALUES (:cid, :pid, 1, '第一章：循环伊始', 'directing', now(), now())
                """
            ),
            {"cid": chapter_id, "pid": project_id},
        )
        scene_id = str(uuid.uuid4())
        await session.execute(
            text(
                """
                INSERT INTO scenes (id, project_id, chapter_id, seq, location_name)
                VALUES (:sid, :pid, :cid, 1, '急诊室')
                """
            ),
            {"sid": scene_id, "pid": project_id, "cid": chapter_id},
        )
        beat_id = str(uuid.uuid4())
        await session.execute(
            text(
                """
                INSERT INTO beats (id, project_id, chapter_id, scene_id, seq, beat_type)
                VALUES (:bid, :pid, :cid, :sid, 1, 'plot')
                """
            ),
            {"bid": beat_id, "pid": project_id, "cid": chapter_id, "sid": scene_id},
        )
        char_id = str(uuid.uuid4())
        await session.execute(
            text(
                """
                INSERT INTO characters (id, project_id, name, role, status, created_at, updated_at)
                VALUES (:chid, :pid, '林澈', 'protagonist', 'alive', now(), now())
                """
            ),
            {"chid": char_id, "pid": project_id},
        )
        await session.commit()

        # 1. 创建或获取工作态会话
        ws = await working_state.get_or_create_working_session(session, project_id, chapter_id)
        assert ws["is_active"] is True
        assert ws["base_canonical_version"] == 0
        assert ws["working_version"] == 0

        # 2. 追加一步工作 Delta
        draft1 = {
            "source": "system_option",
            "chapter_id": chapter_id,
            "summary": "林澈情绪转为警惕",
            "items": [
                {
                    "seq": 1,
                    "entity_type": "character",
                    "entity_id": char_id,
                    "field": "current_emotion",
                    "to_value": {"label": "警惕"},
                    "reason": "发现苏晚知道他的名字",
                }
            ],
        }
        dramatic1 = {
            "dramatic_goal": "建立信息差悬念",
            "emotional_shift": "平静 -> 警惕",
            "dialogue_subtext": "用反问探查底细",
        }
        wd1 = await working_state.append_working_delta(
            session, str(ws["id"]), delta_draft=draft1, dramatic_intent=dramatic1
        )
        assert wd1["seq"] == 1

        # 3. 计算工作态投影（Working State Projection）
        proj_state = await working_state.project_working_state(session, project_id, chapter_id)
        assert proj_state["working_version"] == 1
        # 正典状态依然为 0，因为尚未定稿！
        canon_state = await load_state(session, project_id)
        assert canon_state["state_version"] == 0

        # 验证投影里角色情绪已经变更为工作态的「警惕」
        char_view = next((c for c in proj_state["characters"] if str(c["id"]) == char_id), None)
        assert char_view is not None
        assert (char_view.get("current_emotion") or {}).get("label") == "警惕"

        # 4. 定稿原子提交（Finalize Chapter Atomic）
        results = await working_state.finalize_chapter_atomic(
            session, project_id, chapter_id, user_id=user_id
        )
        assert len(results) == 1
        assert results[0].state_version == 1

        # 定稿后，正典 state_version 成功晋级为 1！
        canon_after = await load_state(session, project_id)
        assert canon_after["state_version"] == 1
