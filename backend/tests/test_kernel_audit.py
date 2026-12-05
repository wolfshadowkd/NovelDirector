"""Kernel 审计（Auditor）的提示词与路由回归用例。

背景（2026-11-29 复盘）：

1. Kernel 和 Bible 共用一份 `PROMPT_B_SYSTEM`。Bible 的病灶是「静态档案偷跑开篇后
   的剧情」，Kernel 的病灶是「基调被加重 / 局部改了忘了同步 / 机制只有代价」——
   一份大杂烩提示词让模型把注意力分给 Kernel 里根本不存在的字段。
2. Kernel 只有二十来行，却和上千行的 Bible 一样被压成一行 JSON 喂进去，
   小参数模型会看漏字段。
3. 提示词里的「思考收敛硬约束」本身就在提示模型"先想一大堆再收敛"，
   而审计是纯比对任务，该关的思考应该在网关层关。

这组用例锁住：专用提示词被选中、控制参数齐全、文档展开排版、
不再喂「已确认 Kernel / 受保护字段路径」、提示词里没有思考指令。
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.services import document_envelope as doc_service
from app.services.bible_audit import BIBLE_AUDIT_SYSTEM
from app.services.kernel_audit import (
    KERNEL_AUDIT_SYSTEM,
    build_kernel_audit_user_prompt,
)

KERNEL = {
    "story_identity": {"title": "说谎时听见的奶茶", "primary_genre": "轻喜剧"},
    "story_premise": "店员能听见说谎顾客想喝什么。",
    "narrative_engine": {"core_mechanism": "收益是信息差，限制是只在说谎时听见。"},
}


def test_user_prompt_carries_the_full_control_spec():
    prompt = build_kernel_audit_user_prompt(
        raw_idea="一个奶茶店店员能听见说谎顾客想喝什么",
        constraints="节奏要轻松搞笑",
        selected_genre="light_comedy",
        tone_tags=["轻松幽默", "爽快打脸"],
        avoid_tags=["苦情绝症"],
        platform_id="fanqie",
        volume_tier="medium_15_50w",
        target_total_words=300000,
        target_chapter_words=2500,
        pov_mode="third_limited",
        opening_preference="crisis_in_medias_res",
        kernel=KERNEL,
    )

    assert "一个奶茶店店员能听见说谎顾客想喝什么" in prompt
    assert "节奏要轻松搞笑" in prompt
    assert "轻喜剧" in prompt
    assert "轻松幽默、爽快打脸" in prompt
    assert "苦情绝症" in prompt
    assert "番茄小说" in prompt
    assert "前三章必须显形核心金手指" in prompt
    assert "中长篇" in prompt
    assert "预计总字数约 30 万字" in prompt
    assert "第三人称有限视角" in prompt
    assert "突发危机" in prompt


def test_user_prompt_pretty_prints_the_document():
    """Kernel 只有二十来行，展开排版能显著降低看漏字段的概率。"""
    prompt = build_kernel_audit_user_prompt(raw_idea="脑洞", kernel=KERNEL)

    assert '\n  "story_premise"' in prompt, "文档应按 indent=2 展开"
    # 压缩成一行时整个文档只会出现在一行里
    assert json.dumps(KERNEL, ensure_ascii=False) not in prompt


def test_user_prompt_drops_upstream_kernel_and_protected_paths():
    """审计对象就是 Kernel 自己，不需要再喂一份"已确认 Kernel"。"""
    prompt = build_kernel_audit_user_prompt(raw_idea="脑洞", kernel=KERNEL)

    assert "已确认 Kernel" not in prompt
    assert "受保护字段路径" not in prompt


def test_system_prompt_has_no_thinking_directive():
    """审计是纯比对任务：提示词不该先教模型"想一大堆再收敛"。"""
    for phrase in ("Thinking Directive", "思考收敛", "推理思考过程"):
        assert phrase not in KERNEL_AUDIT_SYSTEM


def test_system_prompt_covers_every_blocking_criterion():
    """五类硬伤一条都不能少，否则模型只挑好抓的报。"""
    for phrase in ("违背用户意象或基调", "跨字段自相矛盾", "核心机制无正反馈", "体量不匹配", "占位符"):
        assert phrase in KERNEL_AUDIT_SYSTEM
    # 兜底规则：有硬冲突就必须 passed=false
    assert "blocking_conflicts 非空，passed 必须为 false" in KERNEL_AUDIT_SYSTEM


@pytest.mark.asyncio
async def test_audit_routes_kernel_to_the_dedicated_prompt():
    """`audit_document` 必须按 doc_type 选提示词，而不是一律用大杂烩。"""
    captured: dict = {}

    async def fake_completion(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            content=json.dumps({"passed": True, "blocking_conflicts": [], "warnings": []}),
            parsed_json=None,
            provider="stub",
        )

    envelope = SimpleNamespace(
        data=KERNEL,
        field_sources={},
        audit_cache=None,
        version=1,
        lifecycle_status="draft",
    )
    project_row = {
        "seed_idea": "一个奶茶店店员能听见说谎顾客想喝什么",
        "genre_primary": "light_comedy",
        "platform_id": "fanqie",
        "pov_mode": "third_limited",
        "story_scale": "long_50w_plus",
        "word_count_target": 500000,
        "chapter_word_target": 2500,
        "opening_style": "auto",
        "setup_state": {
            "drafts": {
                "constraints": "节奏要轻松搞笑",
                "tone_tags": ["轻松幽默"],
                "avoid_tags": ["苦情绝症"],
            }
        },
    }

    with (
        patch.object(doc_service, "get_working_envelope", AsyncMock(return_value=envelope)),
        patch.object(doc_service, "run_layer1_validation", lambda *a, **k: []),
        patch.object(doc_service, "fetch_one", AsyncMock(return_value=project_row)),
        patch.object(doc_service, "save_envelope", AsyncMock(return_value=envelope)),
        patch.object(doc_service.model_gateway, "chat_completion", fake_completion),
    ):
        report = await doc_service.audit_document(AsyncMock(), "proj_x", "kernel")

    assert report.passed is True
    system_prompt = captured["messages"][0]["content"]
    user_prompt = captured["messages"][1]["content"]
    assert system_prompt == KERNEL_AUDIT_SYSTEM
    assert "节奏要轻松搞笑" in user_prompt
    assert "轻松幽默" in user_prompt
    assert "番茄小说" in user_prompt
    # 审计必须关掉思考（网关据此下发 enable_thinking=false）
    assert captured["no_think"] is True


@pytest.mark.asyncio
async def test_audit_keeps_the_generic_prompt_for_other_documents():
    """Bible 不该吃 Kernel 的清单：它没有 story_premise / core_payoffs。"""
    captured: dict = {}

    async def fake_completion(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            content=json.dumps({"passed": True, "blocking_conflicts": [], "warnings": []}),
            parsed_json=None,
            provider="stub",
        )

    envelope = SimpleNamespace(
        data={"characters": []},
        field_sources={},
        audit_cache=None,
        version=1,
        lifecycle_status="draft",
    )
    project_row = {"seed_idea": "脑洞", "setup_state": {}}

    with (
        patch.object(doc_service, "get_working_envelope", AsyncMock(return_value=envelope)),
        patch.object(doc_service, "run_layer1_validation", lambda *a, **k: []),
        patch.object(doc_service, "fetch_one", AsyncMock(return_value=project_row)),
        patch.object(doc_service, "get_or_create_pointer", AsyncMock(return_value=SimpleNamespace(confirmed_version=None))),
        patch.object(doc_service, "save_envelope", AsyncMock(return_value=envelope)),
        # 阶段由内容判定，这里只关心提示词本身，直接给一个骨架期。
        patch.object(doc_service, "_bible_phase", AsyncMock(return_value="skeleton")),
        # Bible 审计会取一次已确认的 Genesis；本用例不关心它，给 None 即可。
        patch.object(
            doc_service.genesis_service,
            "get_genesis",
            AsyncMock(return_value=None),
        ),
        patch.object(doc_service.model_gateway, "chat_completion", fake_completion),
    ):
        await doc_service.audit_document(AsyncMock(), "proj_x", "bible")

    system_prompt = captured["messages"][0]["content"]
    # 阶段声明是追加在通用口径之后的，通用部分必须原样保留。
    assert system_prompt.startswith(BIBLE_AUDIT_SYSTEM)
    assert "本轮审计阶段：骨架" in system_prompt
    # Bible 吃的是「Kernel + 创作规格」，不是 Kernel 那份 story_premise/core_payoffs 清单。
    assert "story_premise" not in system_prompt
    assert "core_payoffs" not in system_prompt
    assert "Core Bible" in system_prompt
    # Bible 审计不该被塞一份它用不上的「受保护字段路径」表。
    user_prompt = captured["messages"][1]["content"]
    assert "受保护字段路径" not in user_prompt
    assert captured["no_think"] is True
