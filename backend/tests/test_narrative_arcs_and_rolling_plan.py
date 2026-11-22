from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app.services import contract_compiler, narrative_arcs, rolling_plan


@pytest.mark.asyncio
async def test_narrative_arcs_lifecycle(session_factory) -> None:
    """测试跨章节剧情弧（Narrative Arc）创建、里程碑推进及自动完成。"""
    async with session_factory() as session:
        project_id = str(uuid.uuid4())
        user_id = "00000000-0000-0000-0000-000000000001"

        await session.execute(
            text(
                """
                INSERT INTO projects (id, user_id, title, seed_idea, genre_primary, status, state_version, created_at, updated_at)
                VALUES (:pid, :uid, '剧情弧测试作品', '急诊循环', 'suspense', 'serializing', 0, now(), now())
                """
            ),
            {"pid": project_id, "uid": user_id},
        )
        await session.commit()

        # 1. 创建一条主线剧情弧
        arc = await narrative_arcs.create_arc(
            session,
            project_id,
            name="苏晚身份之谜",
            arc_type="mystery_foreshadow",
            volume_no=1,
            core_promise="揭开为何苏晚认识上一轮循环的主角",
            milestones=[
                {"seq": 1, "desc": "发现苏晚知道林澈名字", "status": "pending"},
                {"seq": 2, "desc": "找到苏晚上一轮留下的怀表刻痕", "status": "pending"},
            ],
            target_chapters=[1, 2, 3],
        )
        assert arc["name"] == "苏晚身份之谜"
        assert arc["status"] == "active"
        assert len(arc["milestones"]) == 2

        # 2. 推进第一个里程碑
        arc = await narrative_arcs.advance_milestone(
            session, project_id, str(arc["id"]), milestone_idx=0, chapter_no=1
        )
        assert arc["milestones"][0]["status"] == "achieved"
        assert arc["milestones"][0]["reached_chapter"] == 1
        assert arc["status"] == "active"

        # 3. 推进第二个里程碑 -> 自动触发 resolved
        arc = await narrative_arcs.advance_milestone(
            session, project_id, str(arc["id"]), milestone_idx=1, chapter_no=3
        )
        assert arc["milestones"][1]["status"] == "achieved"
        assert arc["status"] == "resolved"


@pytest.mark.asyncio
async def test_rolling_plan_horizon_and_dynamic_replan(session_factory) -> None:
    """测试滚动大纲：近端 3 章精细大纲、远期骨架，以及未来未定稿章节动态重算。"""
    async with session_factory() as session:
        project_id = str(uuid.uuid4())
        user_id = "00000000-0000-0000-0000-000000000001"

        await session.execute(
            text(
                """
                INSERT INTO projects (id, user_id, title, seed_idea, genre_primary, status, state_version, created_at, updated_at)
                VALUES (:pid, :uid, '滚动大纲测试作品', '急诊循环', 'suspense', 'serializing', 0, now(), now())
                """
            ),
            {"pid": project_id, "uid": user_id},
        )

        # 插入 6 个章节与目标
        for c_no in range(1, 7):
            gid = str(uuid.uuid4())
            cid = str(uuid.uuid4())
            ch_status = "finalized" if c_no == 1 else "outlined"
            await session.execute(
                text(
                    """
                    INSERT INTO goals (id, project_id, level, description, status)
                    VALUES (:gid, :pid, 'chapter', :desc, 'active')
                    """
                ),
                {"gid": gid, "pid": project_id, "desc": f"第{c_no}章目标"},
            )
            await session.execute(
                text(
                    """
                    INSERT INTO chapters (id, project_id, chapter_no, title, status, goal_id)
                    VALUES (:cid, :pid, :cno, :title, :st, :gid)
                    """
                ),
                {"cid": cid, "pid": project_id, "cno": c_no, "title": f"第{c_no}章", "st": ch_status, "gid": gid},
            )

        # 创建覆盖 1~3 章的活跃剧情弧
        await narrative_arcs.create_arc(
            session,
            project_id,
            name="急诊危机线",
            target_chapters=[1, 2, 3],
        )
        await session.commit()

        # 1. 查询当前第 1 章为基准、视界为 2 的滚动计划
        # 详细：第 1, 2, 3 章；远期骨架：第 4, 5, 6 章
        plan = await rolling_plan.get_rolling_plan(session, project_id, current_chapter_no=1, horizon=2)
        assert len(plan["detailed_horizon"]) == 3
        assert len(plan["distant_skeleton"]) == 3
        # 详细章节包含 active_arcs 标记
        assert "急诊危机线" in plan["detailed_horizon"][0]["active_arcs"]

        # 2. 动态重算第 2 章与第 3 章目标（第 1 章已 finalized 不受影响）
        replanned = await rolling_plan.replan_horizon(
            session,
            project_id,
            from_chapter_no=2,
            horizon=2,
            chapter_updates=[
                {"chapter_no": 1, "title": "尝试修改已定稿第1章（应被忽略）"},
                {"chapter_no": 2, "title": "第2章：新的调查转折", "goal_text": "在档案室遭遇阻击"},
            ],
        )

        from app.db.session import fetch_one

        ch1_row = await fetch_one(
            session,
            "SELECT title FROM chapters WHERE project_id = :pid AND chapter_no = 1",
            pid=project_id,
        )
        assert ch1_row["title"] == "第1章"  # 已定稿章节得到保护

        ch2 = next(c for c in replanned["detailed_horizon"] if c["chapter_no"] == 2)
        assert ch2["title"] == "第2章：新的调查转折"
        assert ch2["goal_text"] == "在档案室遭遇阻击"


@pytest.mark.asyncio
async def test_two_stage_contract_compiler(session_factory) -> None:
    """测试两阶段契约编译器：Baseline v0（基础不变量）与 Compiled v1（结构与剧情弧扩展）。"""
    async with session_factory() as session:
        project_id = str(uuid.uuid4())
        user_id = "00000000-0000-0000-0000-000000000001"

        await session.execute(
            text(
                """
                INSERT INTO projects (id, user_id, title, seed_idea, genre_primary, platform_id, status, state_version, created_at, updated_at)
                VALUES (:pid, :uid, '契约编译器测试', '医疗循环', 'suspense', 'fanqie', 'serializing', 0, now(), now())
                """
            ),
            {"pid": project_id, "uid": user_id},
        )

        from app.services.common import json_dumps

        # 写入版本与圣经规则
        await session.execute(
            text(
                """
                INSERT INTO world_bible_versions (project_id, version, snapshot)
                VALUES (:pid, 1, '{}'::jsonb)
                """
            ),
            {"pid": project_id},
        )
        await session.execute(
            text(
                """
                INSERT INTO world_bibles (project_id, current_version, rules)
                VALUES (:pid, 1, CAST(:rules AS JSONB))
                """
            ),
            {
                "pid": project_id,
                "rules": json_dumps([
                    {
                        "id": str(uuid.uuid4()),
                        "name": "循环回溯法则",
                        "layer": "hard",
                        "category": "world",
                        "judge": "code:entity.timeline_order",
                        "content": "每次回溯不得超过24小时",
                        "status": "confirmed",
                    }
                ]),
            },
        )

        # 创建一条剧情弧
        await narrative_arcs.create_arc(
            session,
            project_id,
            name="首卷高潮弧",
            core_promise="主角首次成功救活危重病人",
            target_chapters=[1, 2, 3],
        )
        await session.commit()

        # 1. 编译 Baseline v0
        base_v0 = await contract_compiler.compile_baseline_v0(session, project_id)
        assert base_v0["stage"] == "baseline_v0"
        assert len(base_v0["world_invariants"]) == 1
        assert base_v0["world_invariants"][0]["name"] == "循环回溯法则"

        # 2. 编译 Plan v1
        plan_v1 = await contract_compiler.compile_plan_v1(session, project_id)
        assert plan_v1["stage"] == "compiled_v1"
        assert len(plan_v1["structural_constraints"]) == 1
        assert plan_v1["structural_constraints"][0]["arc_name"] == "首卷高潮弧"
        assert plan_v1["structural_constraints"][0]["waive_allowed"] is True
