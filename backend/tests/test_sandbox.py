"""沙盒舞台：设计、落库与跨章存活的时钟 / 线索 / 触发器。"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa
from sqlalchemy import text

from app.schemas.sandbox import Sandbox, SandboxClock, SandboxClue, SandboxTrigger
from app.services import sandbox as engine
from app.services import sandbox_planner, sandbox_store

USER = "00000000-0000-0000-0000-000000000001"


def _clock(**over) -> SandboxClock:
    base = {
        "clock_id": "clk_01",
        "name": "大厅封锁",
        "kind": "countdown",
        "total_steps": 4,
        "visible_signal": "壁灯每暗一格，脚步声近一截",
        "on_expire": "大厅封锁，家具开始猎杀",
        "ticks_on": ["犹豫", "浪费时间"],
    }
    base.update(over)
    return SandboxClock(**base)


def _clue(**over) -> SandboxClue:
    base = {
        "clue_id": "clue_01",
        "surface": "扶手上有一道不属于任何家具的编号",
        "reveals": "这栋宅子被人编号管理",
        "discoverable_by": ["观察", "触摸"],
    }
    base.update(over)
    return SandboxClue(**base)


def test_countdown_clock_starts_full():
    """没填 step 的倒计时从满格开始：0 不该被读成「已经到期」。"""
    assert _clock().step == 4


def test_tick_only_when_the_action_matches():
    """玩家找人聊天不该推进钟；犹豫与浪费时间才走。"""
    box = Sandbox(name="大厅", boundary="出口被封", clocks=[_clock()])

    engine.tick_clocks(box, engine.TurnContext(action_text="他靠在墙边聊了两句家常"))
    assert box.clock("clk_01").step == 4

    events = engine.tick_clocks(box, engine.TurnContext(action_text="他在门口犹豫，又退了半步"))
    assert box.clock("clk_01").step == 3
    assert events == []


def test_countdown_expiry_reports_the_consequence():
    box = Sandbox(
        name="大厅",
        boundary="出口被封",
        clocks=[_clock(step=1)],
    )
    events = engine.tick_clocks(box, engine.TurnContext(action_text="他继续浪费时间"))
    clock = box.clock("clk_01")
    assert clock.step == 0 and clock.spent is True
    assert events == ["大厅封锁到期：大厅封锁，家具开始猎杀"]


def test_progress_clock_fills_up():
    box = Sandbox(
        name="大厅",
        boundary="出口被封",
        clocks=[
            _clock(
                clock_id="clk_02",
                name="恐惧循环",
                kind="progress",
                total_steps=2,
                on_expire="循环被打破",
                ticks_on=["解说到位"],
            )
        ],
    )
    engine.tick_clocks(box, engine.TurnContext(action_text="他抓住节奏来了一段解说到位"))
    assert box.clock("clk_02").step == 1
    events = engine.tick_clocks(box, engine.TurnContext(action_text="又是一段解说到位"))
    assert box.clock("clk_02").spent is True
    assert events == ["恐惧循环满格：循环被打破"]


def test_clue_matches_by_observable_action():
    box = Sandbox(name="大厅", boundary="出口被封", clue_pool=[_clue()])
    assert engine.find_clues(box, engine.TurnContext(action_text="他伸手触摸扶手")) != []
    assert box.clue("clue_01").found is True
    # 已经发现的不再重复计入。
    assert engine.find_clues(box, engine.TurnContext(action_text="触摸扶手")) == []


def test_trigger_fires_on_state_threshold_not_on_chapter():
    box = Sandbox(
        name="大厅",
        boundary="出口被封",
        triggers=[
            SandboxTrigger(
                trigger_id="trg_01",
                name="解锁 2 级面板",
                when=[{"kind": "counter", "key": "explanations", "op": "gte", "value": 3}],
                then="面板升到 2 级",
            )
        ],
    )
    ctx = engine.TurnContext(
        action_text="他继续解说",
        state={"world_snapshot": {"world_flags": {"counters": {"explanations": 2}}}},
    )
    assert engine.fire_triggers(box, ctx) == []

    ctx.state["world_snapshot"]["world_flags"]["counters"]["explanations"] = 3
    fired = engine.fire_triggers(box, ctx, turn_no=4)
    assert fired == ["解锁 2 级面板：面板升到 2 级"]
    assert box.triggers[0].fired_at_turn == 4
    # once=True：再满足也不重复解锁。
    assert engine.fire_triggers(box, ctx, turn_no=5) == []


def test_trigger_can_depend_on_a_found_clue():
    box = Sandbox(
        name="大厅",
        boundary="出口被封",
        clue_pool=[_clue(found=True)],
        triggers=[
            SandboxTrigger(
                trigger_id="trg_02",
                when=[{"kind": "clue", "key": "clue_01", "op": "has"}],
                then="主角知道宅子被编号",
            )
        ],
    )
    assert engine.fire_triggers(box, engine.TurnContext()) == ["trg_02：主角知道宅子被编号"]


def test_missed_clues_are_converted_not_reported():
    """作者没去查的线索：换舞台时转成新压力，而不是报「伏笔未回收」。"""
    box = Sandbox(name="大厅", boundary="出口被封", clue_pool=[_clue()])
    converted = engine.convert_missed_clues(box)
    assert box.clue("clue_01").converted_to == "unresolved_pressure"
    assert converted and "更危险" in converted[0]


def test_exit_condition_needs_a_judgeable_flag():
    box = Sandbox(
        name="大厅",
        boundary="出口被封",
        exit_condition="拿到住户证的瞬间离开（flag:has_residence_permit）",
    )
    assert engine.exit_condition_met(box, engine.TurnContext(state={})) is False
    state = {"world_snapshot": {"world_flags": {"has_residence_permit": True}}}
    assert engine.exit_condition_met(box, engine.TurnContext(state=state)) is True


def test_sandbox_without_flag_does_not_auto_exit():
    """没有可判定依据就不自动换舞台：宁可由作者手动触发。"""
    box = Sandbox(name="大厅", boundary="出口被封", exit_condition="变得足够强的时候")
    state = {"world_snapshot": {"world_flags": {"anything": True}}}
    assert engine.exit_condition_met(box, engine.TurnContext(state=state)) is False


def test_normalizer_drops_chapter_promises():
    """含「第 3 章」的边界是剧情规划，不是局势：丢掉并报告。"""
    sandbox, problems = sandbox_planner.normalize_sandbox(
        {
            "name": "大厅",
            "boundary": "第 3 章之前主角走不出大厅",
            "exit_condition": "第 3 章拿到住户证",
            "clocks": [{"clock_id": "clk_01", "ticks_on": ["犹豫"], "on_expire": "第 4 章猎杀"}],
        }
    )
    assert sandbox.boundary == ""
    assert sandbox.exit_condition == ""
    assert sandbox.clocks[0].on_expire == ""
    assert any("章号承诺" in p for p in problems)


def test_normalizer_drops_a_clock_nobody_ticks():
    """没有推进条件的钟是装饰：丢掉而不是留着显示。"""
    sandbox, problems = sandbox_planner.normalize_sandbox(
        {
            "name": "大厅",
            "boundary": "出口被封",
            "exit_condition": "离开大厅（flag:left_hall）",
            "clocks": [{"clock_id": "clk_01", "name": "会自己走的钟"}],
        }
    )
    assert sandbox.clocks == []
    assert any("不动" in p for p in problems)


@pytest.mark.asyncio
async def test_sandbox_survives_across_chapters(client, project, session_factory):
    """沙盒挂在项目上而不是章上：换章之后时钟与线索都还在。"""
    pid = project["project"]["id"]
    chapter_id = project["chapter_id"]

    box = Sandbox(
        project_id=pid,
        branch_no=1,
        seq_no=1,
        name="大厅",
        boundary="出口被封",
        exit_condition="离开大厅（flag:left_hall）",
        clocks=[_clock()],
        clue_pool=[_clue()],
    )
    async with session_factory() as session:
        saved = await sandbox_store.save_sandbox(session, box)
        await sandbox_store.bind_chapter(session, pid, chapter_id, saved.id)
        await session.commit()

    async with session_factory() as session:
        current = await sandbox_store.current_sandbox(session, pid)
        assert current is not None
        current.clock("clk_01").step = 2
        current.clue("clue_01").found = True
        await sandbox_store.save_sandbox(session, current)
        await session.commit()

    async with session_factory() as session:
        reloaded = await sandbox_store.current_sandbox(session, pid)
        assert reloaded.clock("clk_01").step == 2
        assert reloaded.clue("clue_01").found is True
        # 章节可以反查自己的沙盒。
        bound = await sandbox_store.chapter_sandbox(session, chapter_id)
        assert bound is not None and bound.id == reloaded.id


@pytest.mark.asyncio
async def test_only_one_active_sandbox_per_branch(client, project, session_factory):
    pid = project["project"]["id"]
    async with session_factory() as session:
        first = await sandbox_store.save_sandbox(
            session,
            Sandbox(project_id=pid, branch_no=1, seq_no=1, name="一层大厅", boundary="门被封"),
        )
        await sandbox_store.exit_current_sandbox(session, pid, first.id)
        await sandbox_store.save_sandbox(
            session, Sandbox(project_id=pid, branch_no=1, seq_no=2, name="灰雾街", boundary="雾里有东西")
        )
        await session.commit()

    response = await client.get(f"/api/projects/{pid}/sandbox/current")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sandbox"]["name"] == "灰雾街"
    assert [row["name"] for row in body["history"]] == ["一层大厅", "灰雾街"]
    assert body["history"][0]["status"] == "exited"


def test_director_prompt_describes_the_stage_not_a_chapter_plan():
    """导演台拿到的是局势：边界 / 出口 / 时钟 / 已发现线索，而不是「必须完成的路标」。"""
    from app.services.director_v3 import build_director_user_prompt

    box = Sandbox(
        name="一层大厅",
        boundary="只要离开大厅，家具就会把你做成家具",
        exit_condition="拿到住户证（flag:has_permit）",
        active_forces=[
            {"force_id": "char_antagonist_01", "name": "笑面先生", "want": "把主角变成家具"}
        ],
        clocks=[_clock(step=3)],
        clue_pool=[_clue(found=True), _clue(clue_id="clue_02", found=False)],
    )
    prompt = build_director_user_prompt(
        chapter_no=2,
        chapter_title="评分31",
        current_turn=1,
        estimated_turns=3,
        chapter_blueprint={
            "chapter_no": 2,
            "working_title": "评分31",
            "chapter_goal": "让主角在大厅里被规则逼到必须选一边",
            "entry_premise": "承接第 1 章",
            "waypoints": [],
            "exit_hook": {"hook_type": "cliffhanger", "hook_target": "评分归零"},
        },
        runtime_state={},
        contract={},
        sandbox=box,
    )

    assert "当前舞台（局势，不是大纲）" in prompt
    assert "只要离开大厅" in prompt
    assert "笑面先生" in prompt
    assert "大厅封锁 剩 3/4" in prompt or "大厅封锁" in prompt
    # 已发现的线索进提示词，没发现的不能替主角「发现」。
    assert "扶手上有一道不属于任何家具的编号" in prompt
    assert "clue_02" not in prompt
    # 三个意图方向必须写清楚：以前导演只会「用 A/B/C 达成同一个目标」。
    assert "激进破局" in prompt and "迂回试探" in prompt and "妥协 / 另类脑洞" in prompt


def test_director_prompt_without_sandbox_keeps_old_behaviour():
    """旧章节没有舞台：不能凭空出现一段空的「边界」，也不该出现意图方向硬约束。"""
    from app.services.director_v3 import build_director_user_prompt

    prompt = build_director_user_prompt(
        chapter_no=1,
        chapter_title="一章",
        current_turn=1,
        estimated_turns=3,
        chapter_blueprint={
            "chapter_no": 1,
            "working_title": "一章",
            "waypoints": [],
            "exit_hook": {"hook_type": "cliffhanger", "hook_target": "门外有人"},
        },
        runtime_state={},
        contract={},
        sandbox=None,
    )
    assert "当前舞台（局势，不是大纲）" not in prompt
    assert "舞台规则（本回合必须遵守）" not in prompt


def test_cached_chapter_context_picks_up_a_sandbox_confirmed_later():
    """舞台在章节打开之后才确认时，缓存里的 None 不能把它挡住。

    真实故障：作者先打开导演台（缓存 ctx.sandbox=None），再去沙盒页确认舞台，
    回到导演台仍然显示「这本书还没有舞台」——只有重启进程才恢复。
    """
    from app.services.chapter_execution import _sync_sandbox

    box = Sandbox(name="一层大厅", boundary="离开大厅就会被做成家具")
    ctx: dict[str, Any] = {"sandbox": None}

    _sync_sandbox(ctx, box)
    assert ctx["sandbox"] is box

    # 一次读库抖动 / 旧项目读到 None，不能擦掉已经确认过的舞台。
    _sync_sandbox(ctx, None)
    assert ctx["sandbox"] is box


@pytest.mark.asyncio
async def test_director_option_generation_forwards_the_stage_to_the_prompt(monkeypatch):
    """真实故障：导演台把 sandbox 传给 generate_director_options_v3，函数签名里没有，
    整批方案直接 TypeError，页面只剩「方案没生成出来」。

    这里只验一条：舞台一路传到提示词构建函数。提示词内容本身由
    `test_director_prompt_describes_the_stage_not_a_chapter_plan` 覆盖。
    """
    from unittest.mock import AsyncMock

    from app.services import director_v3

    captured: dict[str, Any] = {}

    class _Stop(Exception):
        pass

    def fake_build(**kwargs: Any) -> str:
        captured.update(kwargs)
        raise _Stop("stop after prompt build")

    monkeypatch.setattr(director_v3, "build_director_user_prompt", fake_build)
    monkeypatch.setattr(
        director_v3.model_gateway, "chat_completion", AsyncMock(return_value=None)
    )

    box = Sandbox(name="一层大厅", boundary="离开大厅就会被做成家具")
    with pytest.raises(_Stop):
        await director_v3.generate_director_options_v3(
            session=AsyncMock(),
            chapter_no=1,
            chapter_title="一章",
            current_turn=1,
            estimated_turns=3,
            chapter_blueprint={"chapter_no": 1, "waypoints": [], "exit_hook": {}},
            runtime_state={},
            contract={},
            sandbox=box,
        )
    assert captured["sandbox"] is box


def test_chapter_tick_budget_survives_the_round_trip_to_the_database():
    """章级结算额度必须跟着沙盒落库：只活在内存里，重启后同一个钟会被再扣一遍。"""
    clock = _clock()
    engine.tick_clocks_for_chapter(Sandbox(name="大厅", clocks=[clock]), engine.TurnContext(action_text="他犹豫了"))
    assert clock.chapter_ticks == 4

    dumped = clock.model_dump(mode="json")
    assert dumped["chapter_ticks"] == 4
    restored = SandboxClock.model_validate(dumped)
    assert restored.chapter_ticks == 4


def test_chapter_settlement_does_not_re_charge_the_same_chapter():
    """章定稿结算不能把同一章重复扣一遍。

    真实故障：回合结算已经把「这一拍犹豫」写回沙盒，章定稿又按整章正文
    「命中即走满 4 格」再扣一次——钟从 4 直接掉到 0，作者看到的是
    「我没浪费那么多时间，钟却空了」。
    """
    box = Sandbox(name="大厅", boundary="出口被封", clocks=[_clock()])
    action = engine.TurnContext(action_text="他在门口犹豫了很久，一直在浪费时间")

    engine.tick_clocks(box, action)
    assert box.clock("clk_01").step == 3

    engine.tick_clocks_for_chapter(box, action)
    assert box.clock("clk_01").step == 0  # 章级上限 4 格：3 + 1
    assert box.clock("clk_01").spent is True

    # 同一个钟跨到下一章：章级额度已用完，不因「正文里又提到犹豫」再扣
    box2 = Sandbox(name="二层", boundary="门被锁", clocks=[_clock(step=6, total_steps=4)])
    engine.tick_clocks_for_chapter(box2, action)
    assert box2.clock("clk_01").step == 2
    engine.tick_clocks_for_chapter(box2, action)
    assert box2.clock("clk_01").step == 2


def test_chapter_tick_budget_survives_the_round_trip_to_the_database():
    """章级结算额度必须跟着沙盒落库：只活在内存里，重启后同一个钟会被再扣一遍。"""
    clock = _clock()
    engine.tick_clocks_for_chapter(Sandbox(name="大厅", clocks=[clock]), engine.TurnContext(action_text="他犹豫了"))
    assert clock.chapter_ticks == 4

    dumped = clock.model_dump(mode="json")
    assert dumped["chapter_ticks"] == 4
    restored = SandboxClock.model_validate(dumped)
    assert restored.chapter_ticks == 4


@pytest.mark.asyncio
async def test_v3_chapter_with_turn_scenes_can_render_prose(client, project, session_factory, monkeypatch):
    """V3 章节没有 beats 行，但导演台推演出了场景摘要：正文必须能渲染出来。

    真实故障：「正文与校审」的渲染按钮只认旧 beat 链路，新章节一路回
    `chapter has no Beats to render`，作者推演完三拍之后没有任何地方能出稿。
    """
    from app.services import chapter_execution as ce

    pid = project["project"]["id"]
    chapter_id = project["chapter_id"]
    cache_key = f"{pid}:{chapter_id}"

    async with session_factory() as session:
        await ce.get_or_create_execution_context(session, pid, chapter_id)
    ctx = ce._EXECUTION_STATE_CACHE[cache_key]

    prose = "他把传单翻过来，背面那行字是灰的。" * 20

    async def fake_render(session, ctx_in, *, user_id=None):
        # 真实实现会在 `ctx_in` 上写回正文与字数；这里至少写回正文，
        # 字数由生产代码自己从渲染结果里数。
        ctx_in["full_prose"] = prose
        ctx_in["prose_rendered"] = True
        return prose

    monkeypatch.setattr(ce, "_render_chapter_prose", fake_render)
    ctx["scene_summaries"] = [
        {"turn_no": 1, "summary": "他在大厅醒来", "beats": [{"beat_no": 1, "action": "爬起来"}]}
    ]
    ctx["status"] = "in_progress"
    ce._EXECUTION_STATE_CACHE[cache_key] = ctx

    # 入口只排任务（整章成稿要几十秒，同步请求会撞客户端超时）；这里绕开
    # 真实后台 worker，直接跑任务体，再把产出读回来。
    async with session_factory() as session:
        job_id = await ce.render_service.start_scene_render_job(
            session, pid, chapter_id, beats_total=1
        )
    task = ce.render_service._BACKGROUND_RENDERS.pop(job_id)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    async with session_factory() as session:
        out = await ce._render_and_store_chapter_prose(session, pid, chapter_id)

    assert out["version"] == 1
    assert out["beats_total"] == 1
    assert out["word_count"] == len(prose)

    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT content, is_current, gate_status FROM chapter_versions "
                    "WHERE chapter_id = :cid"
                ),
                {"cid": chapter_id},
            )
        ).mappings().first()
        assert row["is_current"] is True
        # 还没过闸：这一版不能被下游当成已过闸的定稿。
        assert row["gate_status"] == "draft"
        assert "传单" in row["content"]

    ce._EXECUTION_STATE_CACHE.pop(cache_key, None)


def test_draft_load_restores_where_the_author_stopped():
    """草稿恢复要带回「演到第几拍」与场景摘要、策略、锚点。

    真实故障：`load()` 的恢复清单漏了 `current_turn` / `scene_summaries` /
    `anchor_pool`——断点里明明存着，重启后导演台却回到第 1 回合，作者已经
    推演过的几场在界面上全部消失。
    """
    import asyncio

    from app.services import chapter_draft

    checkpoint = {
        "current_turn": 3,
        "completed_turn": 2,
        "scene_summaries": [{"turn_no": 1, "summary": "他醒来"}, {"turn_no": 2, "summary": "他跑了"}],
        "declared_style": [{"turn_no": 1}],
        "chapter_strategy": {"strategy_id": "S1", "scene_budget": 3},
        "anchor_pool": [{"anchor_id": "wp_1", "must_hit": True}],
        "strategy_options": [{"strategy_id": "S1"}],
        "strategy_source": "user",
        "prose_rendered": False,
    }

    async def run():
        # fetch_one 走 SQL；这里只换掉它，验的是「存了的东西回得来」。
        from unittest.mock import patch

        with patch.object(
            chapter_draft, "fetch_one", AsyncMock(return_value={"annotations": {"checkpoint": checkpoint}})
        ):
            ctx: dict[str, Any] = {}
            await chapter_draft.load(ctx, AsyncMock(), "ch1")
        return ctx

    ctx = asyncio.run(run())
    assert ctx["current_turn"] == 3
    assert len(ctx["scene_summaries"]) == 2
    assert ctx["anchor_pool"][0]["anchor_id"] == "wp_1"
    assert ctx["strategy_source"] == "user"
    # 断点里是「只有摘要、正文还没渲染」：重启后不能把它读成已有正文。
    assert ctx["prose_rendered"] is False
