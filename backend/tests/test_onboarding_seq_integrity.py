"""开书向导的序号必须由位置决定，不能信任模型给的 seq。

真实故障（2026-10-31）：模型给同一场的每个 Beat 都省略 `seq`（或都写 1），
`complete_onboarding` 直接落库，撞上 `beats(scene_id, seq)` 唯一约束，整次开书
以 IntegrityError 500 结束，作者只看到「服务内部错误（IntegrityError）」。

章号、场号、拍号都是位置信息，服务端重排一遍才是唯一可靠的来源。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.schemas.contracts import OnboardingCompleteRequest
from app.services.onboarding import complete_onboarding

USER = "00000000-0000-0000-0000-000000000001"


def _payload() -> OnboardingCompleteRequest:
    # 故意不写 chapter_no，两章的场景也不写 seq，Beat 全部复用 seq=1。
    plan = {
        "volume_title": "第1卷：尸潮",
        "volume_goal": "在尸潮封锁前找到地窖入口",
        "chapters": [
            {
                "title": "第1章 断电",
                "goal_text": "在停电的仓库里活过第一夜",
                "conflict": "尸群撞门",
                "hook_text": "库存的应急灯自己亮了",
                "scenes": [
                    {
                        "location_name": "仓库一层",
                        "goal_text": "封住卷帘门",
                        "conflict": "门轴被撞变形",
                        "beats": [
                            {"seq": 1, "beat_type": "action", "summary": "沈砚拖来货架"},
                            {"seq": 1, "beat_type": "tension", "summary": "卷帘门被撞出裂口"},
                            {"seq": 1, "beat_type": "cliffhanger", "summary": "应急灯突然亮起"},
                        ],
                    },
                    {
                        "location_name": "仓库二层",
                        "goal_text": "清点可用物资",
                        "beats": [
                            {"summary": "翻出半箱电池"},
                            {"summary": "发现上一位仓管的笔记"},
                        ],
                    },
                ],
            },
            {
                "title": "第2章 地窖",
                "goal_text": "顺着笔记找到地窖",
                "hook_text": "地窖里有人先到过",
                "scenes": [
                    {
                        "location_name": "仓库地下",
                        "goal_text": "打开地窖门",
                        "beats": [{"beat_type": "revelation", "summary": "门后有新鲜脚印"}],
                    }
                ],
            },
        ],
    }
    return OnboardingCompleteRequest(
        title="尸潮前夜",
        seed_idea="停电的仓库外挤满了撞门的尸群。",
        genre_primary="apocalypse",
        platform_id="fanqie",
        world_bible={"hidden_truth": "地窖里藏着第一批感染者的记录"},
        characters=[
            {
                "name": "沈砚",
                "role": "protagonist",
                "core_desire": "活下去",
                "core_fear": "变成它们",
                "flaw": "不相信任何人",
                "traits": ["冷静"],
                "speech_style": "短句",
                "initial_level": 1,
            }
        ],
        factions=[],
        plan=plan,
        length_preset="standard",
    )


@pytest.mark.asyncio
async def test_missing_or_duplicate_seq_does_not_break_onboarding(session_factory):
    async with session_factory() as session:
        created = await complete_onboarding(session, USER, _payload())
    pid = created["project_id"]

    async with session_factory() as session:
        chapters = (
            await session.execute(
                text(
                    "SELECT chapter_no FROM chapters WHERE project_id = :pid "
                    "ORDER BY chapter_no"
                ),
                {"pid": pid},
            )
        ).scalars().all()
        assert chapters == [1, 2]

        scenes = (
            await session.execute(
                text(
                    "SELECT c.chapter_no, s.seq FROM scenes s "
                    "JOIN chapters c ON c.id = s.chapter_id "
                    "WHERE s.project_id = :pid ORDER BY c.chapter_no, s.seq"
                ),
                {"pid": pid},
            )
        ).all()
        # 每章的场号从 1 连续，不跨章复用。
        assert [(row[0], row[1]) for row in scenes] == [(1, 1), (1, 2), (2, 1)]

        beats = (
            await session.execute(
                text(
                    """
                    SELECT s.seq, b.seq, b.beat_type
                    FROM beats b
                    JOIN scenes s ON s.id = b.scene_id
                    JOIN chapters c ON c.id = b.chapter_id
                    WHERE b.project_id = :pid
                    ORDER BY c.chapter_no, s.seq, b.seq
                    """
                ),
                {"pid": pid},
            )
        ).all()
        assert [(row[0], row[1]) for row in beats] == [
            (1, 1),
            (1, 2),
            (1, 3),
            (2, 1),
            (2, 2),
            (1, 1),
        ]
        # 拍子类型统一走 craft 词表，模型给的近似词不会原样落库。
        assert {row[2] for row in beats} <= {
            "setup",
            "action",
            "tension",
            "revelation",
            "cliffhanger",
            "hook",
            "transition",
            "payoff",
        }
