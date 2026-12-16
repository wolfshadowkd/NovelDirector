from __future__ import annotations

import os
from typing import get_args

import pytest
from sqlalchemy import create_engine, text

from app.schemas.contracts import DeltaSource, EntityType

_ASYNC_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://sean@127.0.0.1:5433/noveldirector_test",
)
SYNC_URL = os.getenv(
    "TEST_DATABASE_URL_SYNC",
    _ASYNC_URL.replace("+asyncpg", "+psycopg2"),
)


@pytest.fixture(scope="module")
def engine():
    engine = create_engine(SYNC_URL)
    yield engine
    engine.dispose()


def _enum_values(conn, name: str) -> set[str]:
    rows = conn.execute(
        text(
            "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
            "WHERE t.typname = :name"
        ),
        {"name": name},
    )
    return {row[0] for row in rows}


def test_migration_head_and_table_count(engine):
    with engine.connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        # 0027：Architecture v2（Canon / Delta Draft / Chapter Spec / Provenance /
        # Unknown / 伏笔证据链）。
        # 0028：`director_turns.degrade_reason`——降级要说出「为什么」，否则
        # 超时、写坏 JSON、全被状态规则拦下在页面上是同一句「模型没有返回可用结果」。
        # 0029：清掉 `projects.setup_state.intake.analysis`——「创意解析」节点已下线，
        # 老书的解析产物不能再留一个能读回去的入口（不增删表，只改数据）。
        # 0030：Story Kernel 去掉三段式 `{value,status,source}`，改为纯值文档 + 文档级
        # `lifecycle_status`（不增删表，只转换 `projects.kernel` 与 kernel 快照的 JSON）。
        # 0031：项目级创作配置字段 (pov_mode, story_scale, chapter_word_target, opening_style)。
        # 0032：文档信封、双版本指针与AI修订预览表 (project_document_versions, project_doc_pointers, revision_previews)。
        # 0033：拓宽创作配置字段 (pov_mode, story_scale, opening_style) 以支持定稿版枚举。
        # 0034：三层压力体系 L0 (projects.pressure_canon / pressure_canon_version)。
        # 0035：质量闸门状态 (chapter_versions.gate_status / chapters.gate_detail)。
        # 0036：回合级执行断点 (chapter_execution_checkpoints)。
        # 0038：`bible_worlds` 增加独立的世界背景 / 当前表象
        #       （之前投影层把同一句话复制进 background/setting/summary，四段一模一样）。
        # 0039：沙盒舞台沙盒模式 (sandboxes) + chapters.sandbox_id / annotations。
        # 0040：Bible 九张实体表增加 stage（active / inactive）——骨架期要同时登记
        #       「已登台」与「已声明但未登台」的后备实体。
        # 0041：卷的运行时事实 (goals.start_chapter / end_chapter + projects.volume_ladder)
        #       ——章号范围是封卷那一刻才成立的事实，不是开书前排出来的计划。
        # 0042：删除 director_turns.degrade_reason——降级机制整体下线，不再有读写方。
        # 每次新增迁移都要改这里——它钉的是「库到底跑到了哪一版」，
        # 不改就会出现「代码以为有这一列、库其实没有」的静默 500。
        assert version == "0042"
        count = conn.execute(
            text("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
        ).scalar_one()
        # 41 design tables + narrative_branches + 0012 的四张 + gate_results/gate_waivers
        # + 0016 的六张（project_snapshots / plugin_registry / character_goals /
        #   narrative_state_entries / beat_performances / actor_proposals）
        # + alembic_version；0017 下线了 story_kernels（Kernel 回到 projects 列），
        # 0018 下线了 narrative_contracts（Contract 回到 world_bibles.rules）；
        # 0027 新增十张（story_bibles / canon_events / delta_drafts /
        #   delta_draft_items / chapter_specs / validation_runs / dependency_edges /
        #   unknown_items / foreshadow_events / canon_commits）。
        assert count >= 67


def test_story_kernels_table_is_gone(engine):
    """§6.1：当前 Kernel 就在 projects 行上，专表已下线。

    留着专表意味着同一份身份有两个真相源——`projects.premise` 和
    `story_kernels.premise`，改了一个忘另一个就是静默的脏读。
    """
    with engine.connect() as conn:
        assert conn.execute(text("SELECT to_regclass('public.story_kernels')")).scalar() is None


def test_narrative_contracts_table_is_gone(engine):
    """§6.2：Contract 不是一张表，是平台规则包 + 圣经里的规则条目。

    留着专表就会出现「规则在契约表里、圣经 rules 里也有一份」的双真相源，
    闸门读哪一份都能说得通，于是两边不一致时没人发现。
    """
    with engine.connect() as conn:
        assert (
            conn.execute(text("SELECT to_regclass('public.narrative_contracts')")).scalar()
            is None
        )


def test_enum_contracts_match_pydantic(engine):
    # `character_goal` 已经端到端接上（projector + FIELD_DICTIONARY + StateView），
    # 所以这里必须是等号：DB 枚举与 Pydantic 的 EntityType 一一对应。
    # 早先它只到 schema 层时，这里故意留着差集，接上后自动收紧。
    with engine.connect() as conn:
        assert _enum_values(conn, "delta_source") >= set(get_args(DeltaSource))
        assert _enum_values(conn, "delta_item_entity") == set(get_args(EntityType))
        # 呈现方式只记在 beat_delta_items.mode 一处；delta_items 上不再有
        # presentation_requirement / presentation_state 两份派生真值（0020）。
        assert _enum_values(conn, "presentation_mode") == {
            "enact",
            "mention",
            "consequence",
            "offstage",
        }
        assert _enum_values(conn, "presentation_requirement") == set()
        assert _enum_values(conn, "presentation_state") == set()


def test_delta_items_has_only_must_present(engine):
    """§6.7：呈现义务就是一个布尔，方式由 beat_delta_items.mode 记录。"""
    with engine.connect() as conn:
        columns = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'delta_items'"
                )
            )
        }
        assert "must_present" in columns
        assert "presentation_requirement" not in columns
        assert "presentation_state" not in columns


def test_seed_taxonomy(engine):
    with engine.connect() as conn:
        genres = conn.execute(text("SELECT count(*) FROM genres")).scalar_one()
        platforms = conn.execute(
            text("SELECT count(*) FROM platform_profiles")
        ).scalar_one()
        assert genres >= 15
        assert platforms >= 2
