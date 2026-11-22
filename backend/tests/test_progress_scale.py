"""`progress` 的量纲：同名字段两套刻度，模型一律按百分数写。

真实故障（2026-11-01）：点「确认推进此步」报

    服务内部错误（DBAPIError），请查看后端日志

日志里是：

    numeric field overflow
    [SQL: UPDATE plot_threads SET progress = $1, updated_at = now() ...]
    [parameters: (25, ...)]

`plot_threads.progress` 是 `NUMERIC(4,3)`（上限 9.999）且 `CHECK BETWEEN 0 AND 1`，
而 `goals.progress` 是 `NUMERIC(5,2)`，语义就是 0~100。模型看两个字段都叫
progress，一律写 25——对目标是对的，对剧情线直接溢出。

选项生成阶段的提示词当时只说「thread.progress 是 0-1 小数」的那句在**自定义推进**
路径里，`_OPTIONS_SYSTEM` 完全没提量纲，所以 system_option 全是百分数。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.services import director as director_service
from app.services.common import (
    coerce_progress,
    int_or_none,
    number_or_none,
    percent_0_100,
    ratio_0_1,
)
from app.services.state.rules import validate_items

# ---------------------------------------------------------------------------
# 换算本身
# ---------------------------------------------------------------------------


def test_ratio_accepts_percent_and_fraction() -> None:
    assert ratio_0_1(25) == 0.25
    assert ratio_0_1("25") == 0.25
    assert ratio_0_1("25%") == 0.25
    assert ratio_0_1(0.25) == 0.25
    # 1 就是 100%，不要被当成 1%
    assert ratio_0_1(1) == 1.0


def test_ratio_clamps_the_impossible() -> None:
    assert ratio_0_1(150) == 1.0
    assert ratio_0_1(-3) == 0.0


def test_unparsable_values_are_not_invented() -> None:
    for bad in (None, "", "  ", "高", True, {"a": 1}, [1]):
        assert number_or_none(bad) is None
        assert ratio_0_1(bad) is None
        assert percent_0_100(bad) is None
        # 认不出来就原样留着，交给硬规则说清楚
        assert coerce_progress("thread", bad) == bad


def test_goal_keeps_its_own_scale() -> None:
    """goal 是 0~100，不能跟着 thread 一起除以 100。"""
    assert coerce_progress("goal", 25) == 25.0
    assert coerce_progress("goal", 150) == 100.0
    assert coerce_progress("thread", 25) == 0.25


# ---------------------------------------------------------------------------
# 模型边界
# ---------------------------------------------------------------------------


def test_model_boundary_converts_thread_progress() -> None:
    items = director_service._normalize_items(
        [
            {
                "seq": 1,
                "entity_type": "thread",
                "entity_id": "t1",
                "field": "progress",
                "to_value": 25,
            }
        ]
    )
    assert items is not None
    assert items[0]["to_value"] == 0.25


def test_model_boundary_leaves_goal_progress_alone() -> None:
    items = director_service._normalize_items(
        [
            {
                "seq": 1,
                "entity_type": "goal",
                "entity_id": "g1",
                "field": "structural_progress",
                "to_value": 50,
            }
        ]
    )
    assert items is not None
    assert items[0]["to_value"] == 50.0


# ---------------------------------------------------------------------------
# 端到端
# ---------------------------------------------------------------------------


async def _seed_thread(session_factory, project_id: str) -> str:
    async with session_factory() as session:
        thread_id = str(
            (
                await session.execute(
                    text(
                        """
                        INSERT INTO plot_threads (project_id, name, type, progress)
                        VALUES (:pid, '腕表逆跳主线', 'main', 0.1)
                        RETURNING id
                        """
                    ),
                    {"pid": project_id},
                )
            ).scalar_one()
        )
        await session.commit()
    return thread_id


@pytest.mark.asyncio
async def test_generated_option_with_percent_progress_commits(
    client, project, session_factory, monkeypatch
):
    """这是作者报的那条路径：模型给 25，提交后库里必须是 0.25。"""
    from app.services.model_gateway import GatewayResponse

    pid = project["project"]["id"]
    cid = project["chapter_id"]
    thread_id = await _seed_thread(session_factory, pid)

    payload = {
        "options": [
            {
                "type": "advance_main",
                "title": "腕表逆跳的代价",
                "description": "陆鸣在秒针逆跳的瞬间把沈夜拖出坍塌区。",
                "risk_warning": "会惊动守夜人。",
                "scores": {"narrative_progress": 8},
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "thread",
                        "entity_id": thread_id,
                        "field": "progress",
                        # 模型按百分数写——线上那条就是 25。
                        "to_value": 25,
                    }
                ],
                "action_contract": {
                    "actors": [],
                    "required_knowledge": [],
                    "referenced_threads": [thread_id],
                    "target_entities": [],
                    "rule_refs": [],
                },
            }
        ]
    }

    async def fake_invoke(*, node, messages, **kwargs):
        return GatewayResponse(
            content="{}",
            parsed_json=payload,
            node=node,
            provider="stub",
            model="stub-v1",
            latency_ms=1,
        )

    monkeypatch.setattr("app.services.director.model_gateway.invoke", fake_invoke)
    monkeypatch.setattr(
        director_service.model_config_manager,
        "get_config",
        lambda: SimpleNamespace(provider="openai_compatible"),
    )

    ds = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()
    batch = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/options",
        headers={"X-Idempotency-Key": "progress-scale"},
    )
    assert batch.status_code == 200, batch.text
    option = next(o for o in batch.json()["options"] if o["title"] == "腕表逆跳的代价")

    stored = option["predicted_delta"]["items"][0]["to_value"]
    assert stored == 0.25, "落库的 predicted_delta 就该是 0~1 的比例"

    res = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/select",
        json={"option_id": option["id"]},
    )
    assert res.status_code == 200, res.text

    async with session_factory() as session:
        progress = (
            await session.execute(
                text("SELECT progress FROM plot_threads WHERE id = :tid"),
                {"tid": thread_id},
            )
        ).scalar_one()
    assert float(progress) == 0.25


@pytest.mark.asyncio
async def test_option_stored_with_percent_before_the_fix_still_commits(
    client, project, session_factory
):
    """修复前已经落库的选项（to_value=25）也要能提交，否则作者只能「换一批」。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    thread_id = await _seed_thread(session_factory, pid)
    ds = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()

    async with session_factory() as session:
        option_id = str(
            (
                await session.execute(
                    text(
                        """
                        INSERT INTO choice_options
                            (project_id, session_id, type, title, description,
                             predicted_delta, action_contract, scores, passed_filter)
                        VALUES
                            (:pid, :sid, 'advance_main', '腕表逆跳的代价', '旧数据',
                             CAST(:delta AS jsonb), CAST(:contract AS jsonb),
                             '{}'::jsonb, TRUE)
                        RETURNING id
                        """
                    ),
                    {
                        "pid": pid,
                        "sid": ds["id"],
                        "delta": json.dumps(
                            {
                                "summary": "主线推进",
                                "items": [
                                    {
                                        "seq": 1,
                                        "entity_type": "thread",
                                        "entity_id": thread_id,
                                        "field": "progress",
                                        "to_value": 25,
                                    }
                                ],
                            },
                            ensure_ascii=False,
                        ),
                        "contract": json.dumps(
                            {
                                "actors": [],
                                "required_knowledge": [],
                                "referenced_threads": [thread_id],
                                "target_entities": [],
                                "rule_refs": [],
                            }
                        ),
                    },
                )
            ).scalar_one()
        )
        await session.commit()

    res = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/select",
        json={"option_id": option_id},
    )
    assert res.status_code == 200, res.text

    async with session_factory() as session:
        progress = (
            await session.execute(
                text("SELECT progress FROM plot_threads WHERE id = :tid"),
                {"tid": thread_id},
            )
        ).scalar_one()
    assert float(progress) == 0.25


@pytest.mark.asyncio
async def test_progress_that_is_not_a_number_is_a_readable_422(
    client, project, session_factory
):
    """`progress: "高"` 不能变成 500，要在提交前用中文说清楚。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    thread_id = await _seed_thread(session_factory, pid)
    ds = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()

    async with session_factory() as session:
        option_id = str(
            (
                await session.execute(
                    text(
                        """
                        INSERT INTO choice_options
                            (project_id, session_id, type, title, description,
                             predicted_delta, action_contract, scores, passed_filter)
                        VALUES
                            (:pid, :sid, 'advance_main', '量纲写错', '旧数据',
                             CAST(:delta AS jsonb), CAST(:contract AS jsonb),
                             '{}'::jsonb, TRUE)
                        RETURNING id
                        """
                    ),
                    {
                        "pid": pid,
                        "sid": ds["id"],
                        "delta": json.dumps(
                            {
                                "summary": "主线推进",
                                "items": [
                                    {
                                        "seq": 1,
                                        "entity_type": "thread",
                                        "entity_id": thread_id,
                                        "field": "progress",
                                        "to_value": "高",
                                    }
                                ],
                            },
                            ensure_ascii=False,
                        ),
                        "contract": json.dumps(
                            {
                                "actors": [],
                                "required_knowledge": [],
                                "referenced_threads": [thread_id],
                                "target_entities": [],
                                "rule_refs": [],
                            }
                        ),
                    },
                )
            ).scalar_one()
        )
        await session.commit()

    res = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/select",
        json={"option_id": option_id},
    )
    assert res.status_code == 422, res.text
    body = res.text
    assert "progress" in body
    assert "500" not in body


@pytest.mark.asyncio
async def test_rule_layer_names_the_progress_shape(project, session_factory):
    pid = project["project"]["id"]
    async with session_factory() as session:
        violations = await validate_items(
            session,
            pid,
            [
                {
                    "seq": 1,
                    "entity_type": "thread",
                    "entity_id": project.get("character_id")
                    or "11111111-1111-1111-1111-111111111111",
                    "field": "progress",
                    "to_value": "高",
                }
            ],
            1,
        )
    assert [v["rule"] for v in violations] == ["progress_shape"]
    assert "0~1" in violations[0]["message"]


# ---------------------------------------------------------------------------
# 同一类问题的其它入口：模型给的「数字」不一定是整数
# ---------------------------------------------------------------------------


def test_int_or_none_parses_only_real_integers() -> None:
    assert int_or_none("9000") == 9000
    assert int_or_none(9000.0) == 9000
    # 这些直接绑进 INTEGER 列会抛 invalid input syntax → DBAPIError → 500
    assert int_or_none("第9000位") is None
    assert int_or_none(None) is None
    assert int_or_none(True) is None


@pytest.mark.asyncio
async def test_non_integer_story_time_sort_is_a_readable_violation(
    project, session_factory
) -> None:
    pid = project["project"]["id"]
    async with session_factory() as session:
        violations = await validate_items(
            session,
            pid,
            [
                {
                    "seq": 1,
                    "entity_type": "timeline",
                    "entity_id": "11111111-1111-1111-1111-111111111111",
                    "field": "add_event",
                    "to_value": {"summary": "某事件", "story_time_sort": "第9000位"},
                }
            ],
            1,
        )
    assert [v["rule"] for v in violations] == ["timeline_shape"]
    assert "整数" in violations[0]["message"]
