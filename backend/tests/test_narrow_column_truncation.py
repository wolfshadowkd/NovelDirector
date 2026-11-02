"""模型写的字符串必须放得进列宽——否则整条写路径一起作废。

两次真实故障，同一个根因：

1. 2026-11-01，导演台每轮都报「服务内部错误（DBAPIError）」：

       value too long for type character varying(60)
       [SQL: INSERT INTO choice_options (..., title, ...)]
       [parameters: (..., '推进「主线：林越在末世中利用"时之回溯"反复尝试拯救
                      好友陈默，逐渐发现死亡并非偶然，而是世界线收束的"锚点"，
                      并开始接触"观测者"留下的蛛丝马迹。」', ...)]

   `plot_threads.name` 允许 100 字，`choice_options.title` 只允许 60。两条约束
   的差值就是全部空间：`_option_specs()` 把线索名原样拼进 `f"推进「{name}」"`，
   于是一条超长标题让**整轮选项** 500——作者一个选项都拿不到。

2. 同一处 `plot_threads.name` 本身也只有 100 字，而它由 `f"主线：{volume_goal}"`
   拼出来，`volume_goal` 是模型自由发挥的整句。超长时建书在**最后一步** 500，
   前面生成的圣经、大纲、分章细纲全部白做。

降级可以，但不能把整轮炸掉。这里钉住三件事：裁剪不越界、模板标题优先取短标签、
两条写路径在超长输入下仍然成功。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.schemas.contracts import OnboardingCompleteRequest
from app.services import director as director_service
from app.services.common import clip_text
from app.services.onboarding import complete_onboarding

USER = "00000000-0000-0000-0000-000000000001"

#: 与线上日志里那条真实标题同构：模型把整句剧情写进了线索名。
PRODUCTION_NAME = (
    "主线：林越在末世中利用「时之回溯」反复尝试拯救好友陈默，"
    "逐渐发现死亡并非偶然，而是世界线收束的「锚点」，"
    "并开始接触「观测者」留下的蛛丝马迹。"
)


def _state_with_thread_name(name: str) -> dict:
    return {
        "characters": [
            {"id": "c1", "name": "林越", "role": "protagonist", "status": "alive"},
            {"id": "c2", "name": "陈默", "role": "ally", "status": "alive"},
        ],
        "threads": [
            {"id": "t1", "name": name, "type": "main", "state": "active", "progress": 0.2}
        ],
        "foreshadows": [],
        "relationships": [
            {"id": "r1", "from_character": "c1", "to_character": "c2", "trust": 50}
        ],
        "timeline": [{"story_time_sort": 1000}],
    }


# ---------------------------------------------------------------------------
# 裁剪本身
# ---------------------------------------------------------------------------


def test_clip_text_never_exceeds_the_limit():
    assert len(clip_text(PRODUCTION_NAME, 60)) == 60
    # 超长时留省略号，而不是硬切掉半句话。
    assert clip_text(PRODUCTION_NAME, 60).endswith("…")
    # 没超长的原样返回，别给正常标题加省略号。
    assert clip_text("推进「主线」", 60) == "推进「主线」"
    # 换行/多空格先归一，否则列宽算不准。
    assert clip_text("推进\n「主线」", 60) == "推进 「主线」"
    # 空值不会变成 "None"。
    assert clip_text(None, 60) == ""


def test_short_label_prefers_the_first_clause():
    """整句线索名压成卡片上读得懂的短语，而不是前 13 个字。"""
    assert director_service._short_label(PRODUCTION_NAME) == "主线"
    assert director_service._short_label("调查钟楼真相") == "调查钟楼真相"
    assert director_service._short_label("") == ""


def test_short_label_does_not_return_a_string_that_still_has_a_separator():
    """没有「：」但有「，」时，不能把带逗号的整句当成第一个分句。

    `str.split(sep)` 在分隔符不存在时返回整串——不先判存在，第一轮就会命中。
    """
    assert director_service._short_label("主线，林越回到十秒前") == "主线"
    assert director_service._short_label("第13声钟，停在十一点五十九分") == "第13声钟"


# ---------------------------------------------------------------------------
# 导演台：选项标题
# ---------------------------------------------------------------------------


def test_rule_template_titles_fit_the_column():
    """降级路径的每个标题都必须 ≤ 60——它是 `source='rule_template'` 的写入口。"""
    specs = director_service._option_specs(
        _state_with_thread_name(PRODUCTION_NAME), {"chapter_no": 1, "title": "第32次死亡"}
    )
    assert specs
    for spec in specs:
        assert len(spec["title"]) <= director_service.OPTION_TITLE_LIMIT, spec["title"]

    advance = next(s for s in specs if s["type"] == "advance_main")
    assert advance["title"] == "推进「主线」"


def test_rule_template_titles_fit_without_any_separator():
    """没有分句可切时（整段没标点），仍然要靠裁剪兜住。"""
    specs = director_service._option_specs(
        _state_with_thread_name("主线" + "很长很长的剧情描述" * 12),
        {"chapter_no": 1, "title": "第32次死亡"},
    )
    assert specs
    for spec in specs:
        assert len(spec["title"]) <= director_service.OPTION_TITLE_LIMIT, spec["title"]


@pytest.mark.asyncio
async def test_long_thread_name_still_returns_options(client, project, session_factory):
    """端到端：把主线名改成线上那句整句，这一轮仍然要出选项，而不是 500。

    不 mock 任何东西：走真实的 `_option_specs()` → INSERT 路径。
    """
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    assert 60 < len(PRODUCTION_NAME) <= 100, "样本必须落在两条列宽之间才有意义"

    async with session_factory() as s:
        await s.execute(
            text(
                "UPDATE plot_threads SET name = :name "
                "WHERE project_id = :pid AND type = 'main'"
            ),
            {"name": PRODUCTION_NAME, "pid": pid},
        )
        await s.commit()

    session = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()
    res = await client.post(
        f"/api/projects/{pid}/sessions/{session['id']}/options",
        headers={"X-Idempotency-Key": "opt-long-title"},
    )
    assert res.status_code == 200, res.text

    batch = res.json()
    assert batch["options"], "超长线索名不能把整轮选项一起带走"

    advance = next(o for o in batch["options"] if o["type"] == "advance_main")
    assert len(advance["title"]) <= director_service.OPTION_TITLE_LIMIT
    assert advance["title"] == "推进「主线」"
    # 描述是 TEXT，可以保留完整上下文——被压掉的只有标题。
    assert "世界线收束" in advance["description"]


# ---------------------------------------------------------------------------
# 建书：主线名本身
# ---------------------------------------------------------------------------


def _onboarding_payload(volume_goal: str) -> OnboardingCompleteRequest:
    return OnboardingCompleteRequest(
        title="回溯救友",
        seed_idea="林越能回到十秒前，他决定救回陈默。",
        genre_primary="apocalypse",
        platform_id="fanqie",
        world_bible={"hidden_truth": "死亡是世界线收束的锚点"},
        characters=[
            {
                "name": "林越",
                "role": "protagonist",
                "core_desire": "救回陈默",
                "core_fear": "发现自己才是锚点",
                "flaw": "不肯放手",
                "traits": ["偏执"],
                "speech_style": "短句",
                "initial_level": 1,
            }
        ],
        factions=[],
        plan={
            "volume_title": "第1卷：回溯",
            "volume_goal": volume_goal,
            "chapters": [
                {
                    "title": "第1章 十秒",
                    "goal_text": "第一次回溯",
                    "conflict": "时间不够",
                    "hook_text": "陈默已经死过三次",
                    "scenes": [
                        {
                            "location_name": "天台",
                            "goal_text": "拦住陈默",
                            "beats": [
                                {"beat_type": "action", "summary": "林越冲向栏杆"},
                                {"beat_type": "revelation", "summary": "他看见自己的尸体"},
                            ],
                        }
                    ],
                }
            ],
        },
        length_preset="standard",
    )


@pytest.mark.asyncio
async def test_long_volume_goal_does_not_break_onboarding(session_factory):
    """`volume_goal` 是模型整句，`plot_threads.name` 只有 100 字。

    超长时必须在**落库前**截断：建书失败发生在最后一步，代价是前面生成的
    圣经、大纲、细纲全部作废。
    """
    long_goal = "林越在末世中利用时之回溯反复尝试拯救好友陈默" * 8
    assert len(f"主线：{long_goal}") > 100

    async with session_factory() as session:
        created = await complete_onboarding(session, USER, _onboarding_payload(long_goal))
    pid = created["project_id"]

    async with session_factory() as session:
        name = (
            await session.execute(
                text("SELECT name FROM plot_threads WHERE project_id = :pid"),
                {"pid": pid},
            )
        ).scalar_one()

    assert len(name) <= 100
    assert name.startswith("主线：")
