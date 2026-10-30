"""FR-DIR-05 / 评审 §2.3：自定义推进的模型输出必须硬校验，不得静默落桩。

旧实现是 `if "items" in res.parsed_json else fake_llm.custom_delta(...)`：模型
只要返回一个没有 `items` 的 JSON（或者 `{"state_delta": {...}}` 这种换了层壳
的形状），那次**真实**调用就被丢掉，改由桩函数编一条 `timeline` 事件、顺便把
作者整句话写进 `character.current_goal`。作者看到的是「已推进」，状态里躺的
是桩编的东西。

这些用例锁住新行为：形状不对就 422 并把原始输出回传，且状态一个字节都不动。
"""

from __future__ import annotations

import pytest

from app.db.session import fetch_all
from app.services import fake_llm


async def _characters(client, project_id: str) -> dict[str, dict]:
    state = (await client.get(f"/api/projects/{project_id}/state")).json()
    return {row["name"]: row for row in state["characters"]}


async def _new_session(client, project_id: str, chapter_id: str) -> dict:
    response = await client.post(
        f"/api/projects/{project_id}/chapters/{chapter_id}/sessions"
    )
    assert response.status_code == 201, response.text
    return response.json()


def _force_extractor(monkeypatch, payload) -> None:
    """让 DeltaExtractor 原样返回 payload。

    provider=fake 时网关把 `fallback_fn()` 的返回值直接当作 `parsed_json`
    （见 `model_gateway.invoke` 的 fake 分支），所以这就是「模型输出了什么」。
    """
    monkeypatch.setattr(fake_llm, "custom_delta", lambda *a, **k: payload)


async def _custom_options(session_factory, project_id: str) -> list[dict]:
    async with session_factory() as session:
        return await fetch_all(
            session,
            "SELECT id, source, passed_filter FROM choice_options "
            "WHERE project_id = :pid AND source = 'custom'",
            pid=project_id,
        )


# ---------------------------------------------------------------------------
# 乱形状 → 422，不静默降级
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "hint"),
    [
        # 模型把结果写成自然语言段落（最常见的一种跑偏）
        ({"narrative": "林昭去面馆打听昨晚的钟声"}, "items"),
        # 键名写错
        ({"state_changes": []}, "items"),
        # items 不是数组
        ({"items": "林昭去面馆"}, "结构不合法"),
        # items 是数组，但元素不是对象
        ({"items": ["林昭去面馆"]}, "结构不合法"),
        # 字段不在字段字典里（character 没有 mood 这个字段）
        (
            {
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "character",
                        "entity_id": None,
                        "field": "mood",
                        "to_value": "紧张",
                    }
                ]
            },
            "结构不合法",
        ),
        # 顶层不是对象
        (["林昭去面馆"], "JSON 对象"),
    ],
)
@pytest.mark.asyncio
async def test_malformed_extractor_output_is_rejected(
    client, project, session_factory, monkeypatch, payload, hint
):
    pid = project["project"]["id"]
    ds = await _new_session(client, pid, project["chapter_id"])
    _force_extractor(monkeypatch, payload)

    response = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/custom/draft",
        json={"text": "林昭去面馆打听昨晚的钟声"},
    )

    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "HARD_VALIDATION_FAILED"
    assert hint in error["message"], error
    # 原始输出必须回传，否则前端和日志都无法定位模型到底吐了什么。
    assert error["details"]["raw"] == payload

    # 关键断言：没有落桩。选项表为空、状态版本没动。
    assert await _custom_options(session_factory, pid) == []
    state = (await client.get(f"/api/projects/{pid}/state")).json()
    assert state["state_version"] == 0


@pytest.mark.asyncio
async def test_extractor_output_with_unknown_entity_id_is_not_silently_accepted(
    client, project, session_factory, monkeypatch
):
    """字段合法但实体不存在：draft 照收，硬过滤把它标成未通过，不伪造数据。"""
    pid = project["project"]["id"]
    ds = await _new_session(client, pid, project["chapter_id"])
    _force_extractor(
        monkeypatch,
        {
            "summary": "一个不存在的人改了目标",
            "items": [
                {
                    "seq": 1,
                    "entity_type": "character",
                    "entity_id": "11111111-1111-1111-1111-111111111111",
                    "field": "current_goal",
                    "to_value": "去东海岸",
                }
            ],
        },
    )

    response = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/custom/draft",
        json={"text": "让一个不存在的人改道出海"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["passed_filter"] is False
    assert body["violations"], body

    # 未通过的草案不能提交（FR-DIR-03：不合法要给出字段级冲突）。
    commit = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/custom/commit",
        json={"option_id": body["option"]["id"]},
        headers={"X-Idempotency-Key": "bad-draft"},
    )
    assert commit.status_code == 422, commit.text
    state = (await client.get(f"/api/projects/{pid}/state")).json()
    assert state["state_version"] == 0


# ---------------------------------------------------------------------------
# 正常形状：容忍外壳，保留模型给的字段，draft / commit 两步走
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tolerated_wrapper_keeps_model_values_and_commits_in_two_steps(
    client, project, session_factory, monkeypatch
):
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    hero = (await _characters(client, pid))["林昭"]
    ds = await _new_session(client, pid, cid)
    author_text = "让林昭先去面馆问老板，重点突出悬疑感"

    # 模型把结果包在 state_delta 里（旧代码就是在这一步把真实输出丢掉的）。
    _force_extractor(
        monkeypatch,
        {
            "state_delta": {
                "summary": "林昭去面馆打听昨晚的钟声",
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "character",
                        "entity_id": hero["id"],
                        "field": "current_goal",
                        "to_value": "查清钟楼为何停在十一点五十九分",
                        "reason": "作者指定",
                    },
                    {
                        "seq": 2,
                        "entity_type": "timeline",
                        "field": "add_event",
                        "to_value": {
                            "summary": "林昭在面馆打听昨晚的钟声",
                            "story_time_sort": 9000,
                            "chapter_no": 1,
                            "loop_iteration": 1,
                        },
                        "reason": "作者指定",
                    },
                ],
            }
        },
    )

    draft = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/custom/draft",
        json={"text": author_text},
    )
    assert draft.status_code == 200, draft.text
    body = draft.json()

    # 模型给的值原样保留 —— 不是桩函数编的。
    goals = [i["to_value"] for i in body["draft"]["items"] if i["field"] == "current_goal"]
    assert goals == ["查清钟楼为何停在十一点五十九分"]
    assert body["passed_filter"] is True
    assert body["violations"] == []
    # 人话摘要能直接给作者看，不调模型。
    assert "查清钟楼为何停在十一点五十九分" in body["preview"]
    # 第一步不写状态。
    assert body["state_version"] == 0
    assert (await client.get(f"/api/projects/{pid}/state")).json()["state_version"] == 0

    commit = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/custom/commit",
        json={"option_id": body["option"]["id"], "expected_state_version": 0},
        headers={"X-Idempotency-Key": "custom-two-step"},
    )
    assert commit.status_code == 200, commit.text
    assert commit.json()["commit"]["state_version"] == 1

    state = (await client.get(f"/api/projects/{pid}/state")).json()
    after = {row["name"]: row for row in state["characters"]}["林昭"]
    assert after["current_goal"] == "查清钟楼为何停在十一点五十九分"
    # 作者原话只落在审计字段，没有污染任何状态值。
    assert author_text not in after["current_goal"]
    assert any("面馆" in (e.get("summary") or "") for e in state["timeline"])

    async with session_factory() as session:
        rows = await fetch_all(
            session,
            "SELECT user_custom_input FROM state_deltas WHERE project_id = :pid",
            pid=pid,
        )
    assert rows and rows[-1]["user_custom_input"] == author_text
