"""滚动开卷：在当前卷写完之后，规划下一卷的章/场/拍。

产品最大的承载问题不是"写不好一章"，而是**写完一卷就没有下一卷**：`goals`
只在 onboard 时建一次，`chapters` 用完之后导演台无处可去。这里提供一条受控
的追加路径，保证：

* 只有上一卷全部定稿/发布之后才允许开新卷（防止规划无限膨胀），
  `force=true` 是显式的越权开关，会写进审计事件；
* 每一章都带上钩子类型与必须发生的事件，新章直接可进导演台推进；
* 规划是**追加**而不是覆盖：新 `plan_versions` 版本，旧版本与旧章节的组织
  关系保持不变（版本化规划，见 versioning.md）。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, HardValidationFailed
from app.db.session import fetch_all, fetch_one
from app.schemas.contracts import NextVolumeRequest
from app.services import craft
from app.services import volume_state as volume_state_service
from app.services.analytics import record_event
from app.services.common import json_dumps, transaction

FINALIZED_CHAPTER_STATES = {"finalized", "published"}


async def _volume_state(
    session: AsyncSession, project_id: str
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """已物化的卷 + 全书目标。

    卷的查询走 `volume_state.list_volumes`，不在这里再写一份 SQL：那份 SQL 同时
    被导演台续排、封卷、终稿对账用着，两处各写一遍必然有一处忘了加
    `start_chapter`（旧实现就是这样丢了章号范围）。
    """
    volumes = await volume_state_service.list_volumes(session, project_id)
    book = await fetch_one(
        session,
        "SELECT id, title FROM goals WHERE project_id = :pid AND level = 'book' "
        "ORDER BY ref_no LIMIT 1",
        pid=project_id,
    )
    return volumes, book


def _validate_chapters(
    payload: NextVolumeRequest, previous_hooks: list[str]
) -> list[dict[str, Any]]:
    """Validate the submitted volume and collect non-fatal hook warnings."""
    warnings: list[dict[str, Any]] = []
    allowed = sorted(craft.HOOK_TYPES)
    history = list(previous_hooks)
    for index, chapter in enumerate(payload.chapters, start=1):
        if not chapter.title.strip():
            raise HardValidationFailed(
                "planned chapter needs a title", details={"index": index}
            )
        if not chapter.goal_text.strip():
            raise HardValidationFailed(
                "planned chapter needs a goal_text (it becomes must_happen)",
                details={"index": index, "title": chapter.title},
            )
        if not chapter.scenes:
            raise HardValidationFailed(
                "planned chapter needs at least one scene",
                details={"index": index, "title": chapter.title},
            )
        for scene_index, scene in enumerate(chapter.scenes, start=1):
            if not scene.beats:
                raise HardValidationFailed(
                    "planned scene needs at least one beat",
                    details={
                        "index": index,
                        "scene_index": scene_index,
                        "location": scene.location_name,
                    },
                )
        if chapter.hook_type and not craft.normalize_hook_type(chapter.hook_type):
            raise HardValidationFailed(
                "unknown hook_type",
                details={
                    "index": index,
                    "hook_type": chapter.hook_type,
                    "allowed": allowed,
                },
            )
        hook = craft.normalize_hook_type(chapter.hook_type)
        if hook:
            # 不硬拒：作者明确选的钩子要被尊重，重复只作提示返回。
            warning = craft.repeated_hook_warning(history, hook)
            if warning:
                warnings.append({"index": index, "warning": warning})
            history.append(hook)
    return warnings


async def plan_next_volume(
    session: AsyncSession,
    project_id: str,
    user_id: str,
    payload: NextVolumeRequest,
) -> dict[str, Any]:
    """Append the next volume (chapters + scenes + beats) to the plan."""
    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )
        volumes, book = await _volume_state(session, project_id)
        if not book:
            raise Conflict(
                "project has no book goal; finish onboarding before planning a volume",
                details={"project_id": project_id},
            )

        if volumes:
            # 门禁只看**当前活跃卷**，不看 ref_no 最大的那一卷。
            #
            # 旧实现取 `volumes[-1]`：建书时把 4 个卷壳全插了，最后一卷 0 章，
            # `complete` 恒为 False，于是「滚动开卷」在任何多卷项目上永远 409。
            # 现在建书只物化第一阶、封卷才抬下一阶，最后一卷就是正在写的那一卷。
            last = next(
                (v for v in volumes if v.get("status") == "active"), volumes[-1]
            )
            chapters = int(last.get("chapters") or 0)
            finalized = int(last.get("finalized") or 0)
            complete = chapters > 0 and finalized == chapters
            if not complete and not payload.force:
                raise Conflict(
                    "上一卷还没有写完：请先定稿本卷全部章节，或显式 force 追加",
                    details={
                        "volume_id": str(last["id"]),
                        "volume_ref_no": last.get("ref_no"),
                        "chapters": chapters,
                        "finalized": finalized,
                        "force_hint": "force=true",
                    },
                )

        # 上一卷的章末钩子用于轮换提示；越靠近新卷越重要。
        previous_hooks = [
            str(row["hook_type"] or "")
            for row in await fetch_all(
                session,
                "SELECT hook_type FROM goals WHERE project_id = :pid "
                "AND level = 'chapter' ORDER BY ref_no DESC, id LIMIT 8",
                pid=project_id,
            )
        ]
        previous_hooks.reverse()
        warnings = _validate_chapters(payload, previous_hooks)

        plan_row = await fetch_one(
            session,
            "SELECT COALESCE(MAX(version), 0) AS v FROM plan_versions WHERE project_id = :pid",
            pid=project_id,
        )
        next_plan_version = int(plan_row["v"]) + 1
        current_plan = await fetch_one(
            session,
            "SELECT id FROM plan_versions WHERE project_id = :pid AND is_current",
            pid=project_id,
        )

        snapshot = {
            "kind": "volume_append",
            "volume_title": payload.title,
            "volume_goal": payload.goal,
            "chapters": [
                {
                    "title": chapter.title,
                    "goal_text": chapter.goal_text,
                    "hook_type": craft.normalize_hook_type(chapter.hook_type)
                    or craft.infer_hook_type(chapter.model_dump()),
                    "scenes": [
                        {
                            "location_name": scene.location_name,
                            "goal_text": scene.goal_text,
                            "beats": [
                                {"beat_type": beat.beat_type, "summary": beat.summary}
                                for beat in scene.beats
                            ],
                        }
                        for scene in chapter.scenes
                    ],
                }
                for chapter in payload.chapters
            ],
        }
        plan = await fetch_one(
            session,
            """
            INSERT INTO plan_versions
                (project_id, version, kind, plan_snapshot, note, is_current)
            VALUES (:pid, :version, 'volume', CAST(:snapshot AS JSONB), :note, FALSE)
            RETURNING *
            """,
            pid=project_id,
            version=next_plan_version,
            snapshot=json_dumps(snapshot),
            note=f"滚动开卷：{payload.title}",
        )
        plan_version_id = str(plan["id"])

        # 同一时刻只能有一卷 active：手工开新卷等于把上一卷封口。
        # 不封的话，`next_chapter` 取「第一个 active 卷」会永远取到旧的那一卷。
        active_volume = next((v for v in volumes if v.get("status") == "active"), None)
        if active_volume is not None:
            last_chapter = await fetch_one(
                session,
                "SELECT COALESCE(MAX(c.chapter_no), 0) AS n FROM chapters c "
                "JOIN goals g ON g.id = c.goal_id WHERE g.parent_id = :gid",
                gid=active_volume["id"],
            )
            await session.execute(
                text(
                    "UPDATE goals SET status = 'achieved', end_chapter = :end, "
                    "progress = 100, structural_completion = 1, updated_at = now() "
                    "WHERE project_id = :pid AND id = :gid"
                ),
                {
                    "pid": project_id,
                    "gid": active_volume["id"],
                    "end": int((last_chapter or {}).get("n") or 0) or None,
                },
            )

        next_volume_no = int((volumes[-1].get("ref_no") if volumes else 0) or 0) + 1
        volume = await fetch_one(
            session,
            """
            INSERT INTO goals
                (project_id, parent_id, level, ref_no, title, description, status,
                 progress, structural_completion, promised_payoff, hook_type,
                 plan_version_id, start_chapter)
            VALUES (:pid, :parent, 'volume', :ref, :title, :description, 'active',
                    0.02, 0.02, :payoff, 'milestone', :plan, :start)
            RETURNING *
            """,
            pid=project_id,
            parent=str(book["id"]),
            ref=next_volume_no,
            title=payload.title,
            description=payload.goal,
            payoff=payload.goal,
            plan=plan_version_id,
            start=None,
        )

        chapter_row = await fetch_one(
            session,
            "SELECT COALESCE(MAX(chapter_no), 0) AS n FROM chapters WHERE project_id = :pid",
            pid=project_id,
        )
        next_chapter_no = int(chapter_row["n"]) + 1
        # 开卷那一刻才写 start_chapter：它是事实，不是计划。
        await session.execute(
            text(
                "UPDATE goals SET start_chapter = :start, updated_at = now() "
                "WHERE project_id = :pid AND id = :gid"
            ),
            {"pid": project_id, "gid": volume["id"], "start": next_chapter_no},
        )
        # 新卷沿用上一章的篇幅档位（FR-ONB-08）：同一本书不该因为开新卷而
        # 悄悄换掉字数区间，那会让校审硬校验突然全红。
        preset_row = await fetch_one(
            session,
            "SELECT length_preset FROM chapters WHERE project_id = :pid "
            "ORDER BY chapter_no DESC LIMIT 1",
            pid=project_id,
        )
        chapter_preset = (preset_row or {}).get("length_preset") or "standard"

        protagonist = await fetch_one(
            session,
            "SELECT id FROM characters WHERE project_id = :pid "
            "AND role IN ('protagonist', 'deuteragonist') "
            "ORDER BY CASE role WHEN 'protagonist' THEN 0 ELSE 1 END, created_at LIMIT 1",
            pid=project_id,
        )
        pov_character = (protagonist or {}).get("id")
        created_chapters: list[dict[str, Any]] = []
        hook_history = previous_hooks
        for offset, chapter in enumerate(payload.chapters):
            chapter_no = next_chapter_no + offset
            hook_type = (
                craft.normalize_hook_type(chapter.hook_type)
                or craft.infer_hook_type({**chapter.model_dump(), "chapter_no": chapter_no})
            )
            must_happen = [chapter.goal_text.strip()]
            for extra in chapter.must_happen:
                text_value = (extra or "").strip()
                if text_value and text_value not in must_happen:
                    must_happen.append(text_value)

            goal = await fetch_one(
                session,
                """
                INSERT INTO goals
                    (project_id, parent_id, level, ref_no, title, description,
                     must_happen, promised_payoff, hook_type, structural_completion,
                     status, plan_version_id)
                VALUES (:pid, :parent, 'chapter', :no, :title, :description,
                        CAST(:must AS JSONB), :payoff, :hook, 0, 'active', :plan)
                RETURNING *
                """,
                pid=project_id,
                parent=str(volume["id"]),
                no=chapter_no,
                title=chapter.title.strip(),
                description=chapter.goal_text.strip(),
                must=json_dumps(must_happen),
                payoff=(chapter.hook_text or "").strip(),
                hook=hook_type,
                plan=plan_version_id,
            )
            hook_history.append(hook_type)

            warning = craft.repeated_hook_warning(hook_history[:-1], hook_type)
            if warning:
                warnings.append({"chapter_no": chapter_no, "warning": warning})

            # 只有"下一章"进导演台；其余保持 outlined，避免一开卷就有一堆
            # 半成品章节同时挂在推进列表里。
            new_chapter = await fetch_one(
                session,
                """
                INSERT INTO chapters
                    (project_id, chapter_no, title, goal_id, status, pov_character,
                     word_count, state_version_before, state_version_after, recap,
                     plan_version_id, length_preset)
                VALUES (:pid, :no, :title, :goal, :status, :pov, 0, 0, 0, :recap,
                        :plan, :preset)
                RETURNING *
                """,
                pid=project_id,
                no=chapter_no,
                title=chapter.title.strip(),
                goal=str(goal["id"]),
                status="directing" if offset == 0 else "outlined",
                pov=pov_character,
                recap=chapter.goal_text.strip(),
                plan=plan_version_id,
                preset=chapter_preset,
            )

            for scene_index, scene in enumerate(chapter.scenes, start=1):
                scene_row = await fetch_one(
                    session,
                    """
                    INSERT INTO scenes
                        (project_id, chapter_id, seq, pov_character, location_name,
                         goal_text, conflict, outcome, summary)
                    VALUES (:pid, :cid, :seq, :pov, :loc, :goal, :conflict, NULL,
                            :summary)
                    RETURNING *
                    """,
                    pid=project_id,
                    cid=str(new_chapter["id"]),
                    seq=scene_index,
                    pov=pov_character,
                    loc=scene.location_name,
                    goal=scene.goal_text,
                    conflict=scene.conflict,
                    summary=scene.summary,
                )
                for beat_index, beat in enumerate(scene.beats, start=1):
                    beat_type = craft.normalize_beat_type(beat.beat_type)
                    await session.execute(
                        text(
                            """
                            INSERT INTO beats
                                (project_id, chapter_id, scene_id, seq, beat_type,
                                 delta_summary)
                            VALUES (:pid, :cid, :sid, :seq, :type, :summary)
                            """
                        ),
                        {
                            "pid": project_id,
                            "cid": str(new_chapter["id"]),
                            "sid": str(scene_row["id"]),
                            "seq": beat_index,
                            "type": beat_type,
                            "summary": beat.summary,
                        },
                    )

            created_chapters.append(
                {
                    "chapter_id": str(new_chapter["id"]),
                    "chapter_no": chapter_no,
                    "title": chapter.title,
                    "goal_id": str(goal["id"]),
                    "hook_type": hook_type,
                    "status": new_chapter["status"],
                }
            )

        await session.execute(
            text("UPDATE plan_versions SET is_current = FALSE WHERE project_id = :pid"),
            {"pid": project_id},
        )
        await session.execute(
            text(
                "UPDATE plan_versions SET is_current = TRUE, "
                "plan_snapshot = plan_snapshot || CAST(:snapshot AS JSONB) "
                "WHERE id = :id"
            ),
            {
                "snapshot": json_dumps(
                    {
                        "previous_plan_version_id": str((current_plan or {}).get("id"))
                        if current_plan
                        else None,
                        "volumes": [
                            {
                                "volume_goal_id": str(volume["id"]),
                                "ref_no": next_volume_no,
                                "title": payload.title,
                                "chapter_ids": [row["chapter_id"] for row in created_chapters],
                            }
                        ],
                    }
                ),
                "id": plan_version_id,
            },
        )
        await session.execute(
            text(
                "UPDATE projects SET current_plan_version_id = :plan, updated_at = now() "
                "WHERE id = :pid"
            ),
            {"plan": plan_version_id, "pid": project_id},
        )

        await record_event(
            session,
            event_type="volume_planned",
            user_id=user_id,
            project_id=project_id,
            payload={
                "volume_id": str(volume["id"]),
                "volume_ref_no": next_volume_no,
                "chapter_count": len(created_chapters),
                "forced": payload.force,
            },
        )

    return {
        "plan_version_id": plan_version_id,
        "plan_version": next_plan_version,
        "volume_id": str(volume["id"]),
        "volume_ref_no": next_volume_no,
        "title": payload.title,
        "chapters": created_chapters,
        "warnings": warnings,
    }
