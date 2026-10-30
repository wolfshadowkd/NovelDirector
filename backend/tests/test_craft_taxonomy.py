"""钩子/拍子/爽点词表：全书同一个钩子是产品缺陷，不是简化。"""

from __future__ import annotations

import pytest

from app.db.session import fetch_all
from app.services import craft


def test_hook_types_normalize_from_code_and_label():
    assert craft.normalize_hook_type("cliffhanger") == "cliffhanger"
    assert craft.normalize_hook_type("Cliffhanger") == "cliffhanger"
    assert craft.normalize_hook_type("断章悬念") == "cliffhanger"
    assert craft.normalize_hook_type("telenovela") is None
    assert craft.normalize_hook_type(None) is None


def test_infer_hook_type_rotates_instead_of_always_mystery():
    hooks = [
        craft.infer_hook_type({"chapter_no": no, "goal_text": ""})
        for no in range(1, 9)
    ]
    assert len(set(hooks)) >= 5
    assert hooks[1] != hooks[2]


def test_infer_hook_type_prefers_explicit_and_beat_evidence():
    assert craft.infer_hook_type({"hook_type": "reversal"}) == "reversal"
    assert (
        craft.infer_hook_type(
            {
                "chapter_no": 4,
                "scenes": [{"beats": [{"beat_type": "cliffhanger"}]}],
            }
        )
        == "cliffhanger"
    )


def test_repeated_hook_warning_respects_cooldown():
    warning = craft.repeated_hook_warning(["cliffhanger"], "cliffhanger")
    assert warning and "断章悬念" in warning
    # 反转的冷却更长，且最近没用过时不该提示。
    assert craft.repeated_hook_warning(["reveal"], "reversal") is None


def test_unknown_beat_type_degrades_to_action():
    assert craft.normalize_beat_type("revelation") == "revelation"
    assert craft.normalize_beat_type("twist") == "revelation"
    assert craft.normalize_beat_type("nonsense") == "action"
    assert craft.normalize_beat_type(None) == "action"


@pytest.mark.asyncio
async def test_onboarding_does_not_stamp_every_chapter_with_the_same_hook(
    project, session_factory
):
    async with session_factory() as session:
        hooks = await fetch_all(
            session,
            "SELECT ref_no, hook_type FROM goals WHERE project_id = :pid "
            "AND level = 'chapter' ORDER BY ref_no",
            pid=project["project"]["id"],
        )
    assert hooks
    assert all(row["hook_type"] for row in hooks)
    if len(hooks) >= 2:
        assert len({row["hook_type"] for row in hooks}) >= 2
