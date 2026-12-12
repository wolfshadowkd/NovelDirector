"""草稿区收尾：定稿时必须**写 final 并删掉 checkpoint**。

这条链路曾经整段是死的：模块里有两个同名 `save`，后者覆盖前者；唯一调用点
`save(session, project_id, chapter_id, ctx)` 的实参顺序跟两个定义都不匹配，
于是每次定稿都抛 `TypeError`，被外层 `except Exception` 记成一条 warning 咽掉。

后果不是「少存了一份备份」，而是注释里写要防的那件事一直存在：重新打开已定稿
的章节，`load()` 会把定稿前最后一拍的候选选项灌回 ctx，作者在写完的章里又能
看到三个可以再选的方案。
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from app.services import chapter_draft


async def _annotations(session, chapter_id: str) -> dict:
    row = await session.execute(
        text("SELECT annotations FROM chapters WHERE id = :cid"),
        {"cid": chapter_id},
    )
    return row.scalar_one() or {}


@pytest.mark.asyncio
async def test_finalize_writes_final_and_drops_the_checkpoint(project, session_factory):
    pid = project["project"]["id"]
    chapter_id = project["chapter_id"]

    # 定稿前最后一拍的检查点：三个候选方案 + 运行时状态。
    checkpoint = {
        "current_options": [{"id": "A"}, {"id": "B"}, {"id": "C"}],
        "current_turn": 3,
        "full_prose": "",
    }
    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE chapters SET annotations = jsonb_build_object("
                "'checkpoint', CAST(:cp AS jsonb)) WHERE id = :cid"
            ),
            {"cid": chapter_id, "cp": json.dumps(checkpoint)},
        )
        await session.commit()

        ctx = {"full_prose": "他把传单翻过来，背面那行字是灰的。", "current_turn": 3}
        await chapter_draft.save_final(session, pid, chapter_id, ctx)

    async with session_factory() as session:
        annotations = await _annotations(session, chapter_id)

    assert "final" in annotations, "定稿现场没写进去"
    assert annotations["final"]["full_prose"].startswith("他把传单翻过来")
    assert "checkpoint" not in annotations, "候选稿检查点没删：重开这一章会灌回旧候选"


@pytest.mark.asyncio
async def test_load_does_not_restore_options_after_finalize(project, session_factory):
    """端到端看一眼作者视角：定稿后再 load，不能再冒出候选方案。"""
    pid = project["project"]["id"]
    chapter_id = project["chapter_id"]

    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE chapters SET annotations = jsonb_build_object("
                "'checkpoint', CAST(:cp AS jsonb)) WHERE id = :cid"
            ),
            {
                "cid": chapter_id,
                "cp": json.dumps({"current_options": [{"id": "A"}], "current_turn": 2}),
            },
        )
        await session.commit()
        await chapter_draft.save_final(session, pid, chapter_id, {"current_turn": 2})

    async with session_factory() as session:
        fresh: dict = {}
        await chapter_draft.load(fresh, session, chapter_id)

    assert "current_options" not in fresh
    assert "current_turn" not in fresh


@pytest.mark.asyncio
async def test_save_final_without_session_is_a_no_op(project):
    """没有 session 时安静返回：定稿链路允许在无库上下文里跑。"""
    await chapter_draft.save_final(None, project["project"]["id"], project["chapter_id"], {})


def test_no_second_save_shadows_the_first():
    """同名函数覆盖是最难发现的一类 bug：静态检查看得见，运行时看不见。

    钉住模块只导出一个写入口（`save_final`），别再把 `save` 加回来。
    """
    assert "save_final" in chapter_draft.__all__
    assert "save" not in chapter_draft.__all__
    assert not hasattr(chapter_draft, "save")
