"""测试项目级创作配置字段 (pov_mode, story_scale, chapter_word_target, opening_style)

验证：
1. 平台默认联动规则正确性 (fanqie, qidian, faloo, jjwxc, zhihu, fallback)
2. create_draft 持久化与覆写机制
3. derive_clauses 视角一致性条款生成
4. normalize_anchor_proposal 开局切入偏好联动
"""

import uuid
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import projects as project_service
from app.services import kernel as kernel_service
from app.services.opening_conditions import normalize_anchor_proposal, build_anchor_proposal_prompt


def test_platform_creation_defaults():
    # 1. 验证各平台默认配置
    fq = project_service.get_platform_creation_defaults("fanqie")
    assert fq["story_scale"] == "long"
    assert fq["word_count_target"] == 500_000
    assert fq["chapter_word_target"] == 2000
    assert fq["pov_mode"] == "third_limited"
    assert fq["opening_style"] == "auto"

    qd = project_service.get_platform_creation_defaults("qidian")
    assert qd["story_scale"] == "long"
    assert qd["word_count_target"] == 800_000
    assert qd["chapter_word_target"] == 2500
    assert qd["pov_mode"] == "third_limited"
    assert qd["opening_style"] == "auto"

    fl = project_service.get_platform_creation_defaults("faloo")
    assert fl["story_scale"] == "long"
    assert fl["word_count_target"] == 600_000
    assert fl["chapter_word_target"] == 2000
    assert fl["opening_style"] == "in_medias_res"

    jj = project_service.get_platform_creation_defaults("jjwxc")
    assert jj["story_scale"] == "medium"
    assert jj["word_count_target"] == 300_000
    assert jj["chapter_word_target"] == 3000

    zh = project_service.get_platform_creation_defaults("zhihu")
    assert zh["story_scale"] == "short"
    assert zh["word_count_target"] == 30_000
    assert zh["chapter_word_target"] == 4000
    assert zh["pov_mode"] == "first_person"
    assert zh["opening_style"] == "in_medias_res"

    # 兜底默认值
    unknown = project_service.get_platform_creation_defaults("unknown_xyz")
    assert unknown["story_scale"] == "long"
    assert unknown["word_count_target"] == 800_000


def test_derive_clauses_pov_consistency():
    kernel = {
        "story_premise": "林寻发现停摆怀表能回溯时间",
        "story_identity": {"title": "停摆之钟", "primary_genre": "末世危机"},
        "protagonist_core": {"name": "林寻", "role": "拾荒者"},
        "narrative_engine": {"core_engine_type": "危机逃生"},
        "reader_promise": {"core_reading_experience": "悬疑破局"},
        "core_payoffs": [],
        "creative_boundaries": {},
        "open_questions": [],
    }

    # 默认/第三人称有限视角
    clauses_third = kernel_service.derive_clauses(kernel, pov_mode="third_limited")
    pov_c = next((c for c in clauses_third if c["id"] == "kernel.pov_consistency"), None)
    assert pov_c is not None
    assert "第三人称有限视角" in pov_c["content"]
    assert pov_c["params"]["pov_mode"] == "third_limited"

    # 第一人称
    clauses_first = kernel_service.derive_clauses(kernel, pov_mode="first_person")
    pov_c1 = next((c for c in clauses_first if c["id"] == "kernel.pov_consistency"), None)
    assert pov_c1 is not None
    assert "第一人称（“我”）" in pov_c1["content"]
    assert pov_c1["params"]["pov_mode"] == "first_person"

    # 第三人称多视角
    clauses_multi = kernel_service.derive_clauses(kernel, pov_mode="third_multiple")
    pov_cm = next((c for c in clauses_multi if c["id"] == "kernel.pov_consistency"), None)
    assert pov_cm is not None
    assert "第三人称多视角" in pov_cm["content"]


def test_normalize_anchor_proposal_with_opening_style():
    raw_payload = {
        "story_milestones": [
            {"milestone_id": "M1", "summary": "林寻在避难所清理残旧物资"},
            {"milestone_id": "M2", "summary": "警报骤响，好友陈默在外遇袭死亡"},
            {"milestone_id": "M3", "summary": "林寻捡到停摆怀表触发首次回溯"},
        ],
        "anchor_options": [
            {
                "option_id": "A",
                "label": "暴风雨前的平静",
                "opening_scene_preview": "林寻在昏暗地下室数着剩余饼干",
                "pacing_note": "日常铺垫起步",
                "occurred_milestone_ids": [],
                "excluded_milestone_ids": ["M1", "M2", "M3"],
                "is_recommended": False,
            },
            {
                "option_id": "B",
                "label": "绝望突围时刻",
                "opening_scene_preview": "警报撕裂防空洞，陈默倒在血泊中",
                "pacing_note": "危机切入高冲突",
                "occurred_milestone_ids": ["M1", "M2"],
                "excluded_milestone_ids": ["M3"],
                "is_recommended": True,
            },
        ],
    }

    # 当指定 chronological 顺叙偏好时，选项 A (occurred: []) 应被锁定为推荐项
    proposal_chrono = normalize_anchor_proposal(raw_payload, opening_style="chronological")
    opt_a = next(o for o in proposal_chrono.anchor_options if o.option_id == "A")
    opt_b = next(o for o in proposal_chrono.anchor_options if o.option_id == "B")
    assert opt_a.is_recommended is True
    assert opt_b.is_recommended is False

    # 当指定 in_medias_res 危机切入时，选项 B 应被锁定为推荐项
    proposal_in_medias = normalize_anchor_proposal(raw_payload, opening_style="in_medias_res")
    opt_a2 = next(o for o in proposal_in_medias.anchor_options if o.option_id == "A")
    opt_b2 = next(o for o in proposal_in_medias.anchor_options if o.option_id == "B")
    assert opt_a2.is_recommended is False
    assert opt_b2.is_recommended is True


@pytest.mark.asyncio
async def test_create_draft_creation_config_persistence(session_factory):
    user_id = "00000000-0000-0000-0000-000000000001"
    draft_id = str(uuid.uuid4())
    async with session_factory() as session:
        # 模拟用户在知乎平台立项，体量 short，字数 3万，单章 4000，第一人称
        row = await project_service.create_draft(
            session,
            user_id,
            draft_id=draft_id,
            title="知乎悬疑短篇",
            seed_idea="一个能通过梦境预知谋杀的侦探",
            platform_id="zhihu",
            pov_mode="first_person",
            story_scale="short",
            word_count_target=30000,
            chapter_word_target=4000,
            opening_style="in_medias_res",
        )
        assert str(row["id"]) == draft_id
        assert row["pov_mode"] == "first_person"
        assert row["story_scale"] == "short"
        assert row["word_count_target"] == 30000
        assert row["chapter_word_target"] == 4000
        assert row["opening_style"] == "in_medias_res"

        # 测试再次调用 create_draft（幂等更新）微调字数与体量
        updated_row = await project_service.create_draft(
            session,
            user_id,
            draft_id=draft_id,
            title="知乎悬疑中篇",
            seed_idea="一个能通过梦境预知谋杀的侦探",
            platform_id="zhihu",
            pov_mode="first_person",
            story_scale="medium",
            word_count_target=100000,
            chapter_word_target=3500,
            opening_style="chronological",
        )
        assert str(updated_row["id"]) == draft_id
        assert updated_row["story_scale"] == "medium"
        assert updated_row["word_count_target"] == 100000
        assert updated_row["chapter_word_target"] == 3500
        assert updated_row["opening_style"] == "chronological"

        # 测试定稿版新枚举：short_1_5w, novella_5_15w, crisis_in_medias_res, third_omniscient
        final_row = await project_service.create_draft(
            session,
            user_id,
            draft_id=draft_id,
            title="定稿版配置测试",
            seed_idea="一个能通过梦境预知谋杀的侦探",
            platform_id="zhihu",
            pov_mode="third_omniscient",
            story_scale="novella_5_15w",
            word_count_target=120000,
            chapter_word_target=3000,
            opening_style="chronological_from_zero",
        )
        assert str(final_row["id"]) == draft_id
        assert final_row["pov_mode"] == "third_omniscient"
        assert final_row["story_scale"] == "novella_5_15w"
        assert final_row["opening_style"] == "chronological_from_zero"


def test_project_creative_config_model():
    from app.schemas.creative_config import (
        ProjectCreativeConfig,
        PovConfig,
        normalize_story_scale,
        normalize_opening_style,
    )

    # 1. 验证三维正交 PovConfig 互转
    pov = PovConfig.from_legacy_mode("third_limited")
    assert pov.person == "third_person"
    assert pov.focalization == "limited"
    assert pov.perspective_mode == "single"
    assert pov.to_legacy_mode() == "third_limited"

    pov_omni = PovConfig.from_legacy_mode("third_omniscient")
    assert pov_omni.focalization == "omniscient"
    assert pov_omni.to_legacy_mode() == "third_omniscient"

    # 2. 验证 ProjectCreativeConfig 实例化与默认值
    cfg = ProjectCreativeConfig(
        original_idea="全知视角的史诗故事",
        user_constraints=["严禁主角死亡"],
        pov=pov_omni,
        story_scale="long_50w_plus",
        opening_style="crisis_in_medias_res",
    )
    assert cfg.pov.focalization == "omniscient"
    assert cfg.story_scale == "long_50w_plus"
    assert cfg.opening_style == "crisis_in_medias_res"

    # 3. 验证归一化助手
    assert normalize_story_scale("short") == "short_1_5w"
    assert normalize_story_scale("medium") == "medium_15_50w"
    assert normalize_story_scale("long") == "long_50w_plus"
    assert normalize_story_scale("novella_5_15w") == "novella_5_15w"

    assert normalize_opening_style("chronological") == "chronological_from_zero"
    assert normalize_opening_style("in_medias_res") == "crisis_in_medias_res"
    assert normalize_opening_style("flashback") == "flashback_suspense"
    assert normalize_opening_style("auto") == "auto"
