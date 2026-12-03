"""初始状态的「还有效吗」：上游版本、变更集与骨架投影。

为什么这些用例值得存在
----------------------
`projects.genesis` 有值只说明它**存在**。圣经重生成之后，旧初始状态描述的是
一个已经不存在的世界，但页面以前只看「有没有 genesis」，于是显示「已完成」，
作者直接跳到扩写，带着一份错位的开局往下走。

判定必须比三件事：记录的上游版本、当前工作版本、两版圣经的**骨架字段**有没有
实质差异。只比版本号会把「只改了外貌」也判成需要重做；只比内容则无法发现
「作者把圣经推回了旧版本」。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.schemas.bible_v3 import BibleCharacter
from app.services import bible_store
from app.services import genesis as genesis_service
from app.services.arch_v2 import onboarding
from app.services.bible_spec import module_status_of, skeleton_only


# ---------------------------------------------------------------------------
# 初始状态的四态
# ---------------------------------------------------------------------------
def _document(**overrides) -> dict:
    base = {
        "genesis_version": "2.0",
        "lifecycle_status": "confirmed",
        "state": {},
        "upstream": {"bible_version": 9, "kernel_version": 7},
    }
    base.update(overrides)
    return base


def _bible(version: int) -> dict:
    return {"version": version, "status": "draft", "document": {}}


async def _step(document, *, recorded: int, current: int, scope: set[str] | None = None):
    """跑 `_genesis_step`；`scope` 是两版圣经的变更集（None 表示版本缺失）。"""
    old = SimpleNamespace(to_legacy_dict=lambda: {"world": {"core_premise": "旧"}})
    new = SimpleNamespace(to_legacy_dict=lambda: {"world": {"core_premise": "新"}})

    async def fake_get_bible(_session, _pid, version):
        if scope is None:
            return None
        return old if version == recorded else new

    with (
        patch.object(bible_store, "get_bible", fake_get_bible),
        patch.object(onboarding.bible_spec, "change_scope", lambda *_: scope or set()),
    ):
        return await onboarding._genesis_step(
            AsyncMock(), "pid", document, _bible(current)
        )


@pytest.mark.asyncio
async def test_missing_when_no_document():
    result = await _step(None, recorded=0, current=11)
    assert result["status"] == "missing"
    assert result["done"] is False


@pytest.mark.asyncio
async def test_draft_when_never_confirmed():
    result = await _step(
        _document(lifecycle_status="draft"), recorded=11, current=11
    )
    assert result["status"] == "draft"
    assert result["done"] is False


@pytest.mark.asyncio
async def test_confirmed_when_the_recorded_version_is_still_current():
    result = await _step(_document(), recorded=9, current=9)
    assert result["status"] == "confirmed"
    assert result["done"] is True


@pytest.mark.asyncio
async def test_legacy_document_without_upstream_asks_for_one_revalidation():
    """没有记录来源就无从判断：要求重校一次，而不是默认它还有效。"""
    result = await _step(_document(upstream=None), recorded=0, current=11)
    assert result["status"] == "needs_revalidation"
    assert result["done"] is False
    assert "旧数据" in (result["stale_reason"] or "")


@pytest.mark.asyncio
async def test_skeleton_change_requires_revalidation():
    result = await _step(_document(), recorded=9, current=11, scope={"skeleton"})
    assert result["status"] == "needs_revalidation"
    assert "骨架" in (result["stale_reason"] or "")


@pytest.mark.asyncio
async def test_expansion_only_change_keeps_the_initial_state():
    """Genesis 读不到扩写字段，改扩写不该把作者退回第 4 步。"""
    result = await _step(_document(), recorded=9, current=11, scope={"expansion"})
    assert result["status"] == "confirmed"
    assert result["done"] is True


@pytest.mark.asyncio
async def test_missing_old_version_requires_revalidation():
    result = await _step(_document(), recorded=3, current=11, scope=None)
    assert result["status"] == "needs_revalidation"


# ---------------------------------------------------------------------------
# Genesis 只吃骨架
# ---------------------------------------------------------------------------
def _expanded_bible() -> dict:
    return {
        "bible_version": "2.0",
        "world": {
            "name": "旧世界",
            "world_type": "fictional",
            "core_premise": "黑雾之后只剩城邦",
            "summary": "扩写期才有的总述",
            "era": {"name": "黑雾纪元", "description": "科技倒退两百年"},
            "world_rules": [
                {
                    "rule_id": "rule_01",
                    "name": "严寒法则",
                    "description": "体温低于零度即冻结",
                    "conditions": ["暴露在室外"],
                }
            ],
        },
        "characters": [
            {
                "character_id": "char_01",
                "name": "陆沉",
                "public_identity": "拾荒者",
                "appearance": "短发",
                "personality": "冷静",
            }
        ],
        "locations": [
            {
                "location_id": "loc_01",
                "name": "配给站",
                "strategic_value": "每天放粮",
                "terrain_and_climate": "终年积雪",
            }
        ],
        "power_systems": [],
        "factions": [],
        "relationships": [],
        "key_items": [],
        "mystery_registry": [],
        "common_knowledge_baseline": ["黑雾不可吸入"],
        "unresolved_items": [],
    }


class _Stop(Exception):
    """用来在拼提示词处截断：只要看到传进去的 Bible 就够了。"""


@pytest.mark.asyncio
async def test_compile_genesis_only_feeds_the_skeleton():
    captured: dict = {}

    def fake_prompt(**kwargs):
        captured.update(kwargs)
        raise _Stop

    with (
        patch.object(genesis_service, "build_genesis_prompt", fake_prompt),
        pytest.raises(_Stop),
    ):
        await genesis_service.compile_genesis(
            kernel={},
            bible=_expanded_bible(),
            session=AsyncMock(),
            project_id="pid",
        )

    bible = captured["bible"]
    assert "appearance" not in bible["characters"][0]
    assert "personality" not in bible["characters"][0]
    assert "terrain_and_climate" not in bible["locations"][0]
    assert "era" not in bible["world"]
    assert "conditions" not in bible["world"]["world_rules"][0]
    assert bible["characters"][0]["public_identity"] == "拾荒者"
    assert bible["world"]["world_rules"][0]["rule_id"] == "rule_01"


@pytest.mark.asyncio
async def test_record_upstream_reads_the_working_pointers():
    row = {"bible_version": 11, "kernel_version": 7, "opening_anchor_version": 1}
    with patch.object(genesis_service, "fetch_one", AsyncMock(return_value=row)):
        recorded = await genesis_service.record_upstream(AsyncMock(), "pid")

    assert recorded == {
        "bible_version": 11,
        "kernel_version": 7,
        "opening_anchor_version": 1,
    }


@pytest.mark.asyncio
async def test_record_upstream_survives_an_empty_project():
    with patch.object(genesis_service, "fetch_one", AsyncMock(return_value=None)):
        recorded = await genesis_service.record_upstream(AsyncMock(), "pid")

    assert recorded == {
        "bible_version": 0,
        "kernel_version": 0,
        "opening_anchor_version": 0,
    }


# ---------------------------------------------------------------------------
# 模块状态必须跟着内容走
# ---------------------------------------------------------------------------
def _skeleton_module() -> list[BibleCharacter]:
    return [BibleCharacter(character_id="c1", name="陆沉", public_identity="拾荒者")]


def test_module_status_is_blueprint_when_only_skeleton_fields_are_filled():
    assert module_status_of("characters", _skeleton_module()) == "blueprint"


def test_module_status_is_expanded_once_details_are_filled():
    characters = _skeleton_module()
    characters[0].appearance = "短发"
    assert module_status_of("characters", characters) == "expanded"


def test_module_status_ignores_mirror_fields():
    """`doctrine` 只是 `purpose` 的副本，不能当成「扩写跑过」的证据。"""
    from app.schemas.bible_v3 import BibleFaction

    faction = BibleFaction(faction_id="f1", name="联盟", purpose="守住配给站")
    faction.doctrine = "守住配给站"
    assert module_status_of("factions", [faction]) == "blueprint"


def test_empty_optional_module_is_not_applicable():
    assert module_status_of("items", []) == "not_applicable"


def test_empty_required_module_is_still_blueprint():
    assert module_status_of("characters", []) == "blueprint"


def test_skeleton_projection_round_trips_through_the_models():
    """投影出来的形状必须还能被 `from_legacy_document` 吃下去。"""
    pruned = skeleton_only(_expanded_bible())
    groups = bible_store.from_legacy_document(pruned)
    assert groups["characters"][0].character_id == "char_01"
    assert groups["worlds"][0].core_premise == "黑雾之后只剩城邦"
    assert groups["rules"][0].rule_id == "rule_01"


def test_skeleton_projection_drops_common_knowledge_baseline():
    """常识基线是扩写字段，Genesis 不该看到它。"""
    pruned = skeleton_only(_expanded_bible())
    assert "common_knowledge_baseline" not in pruned
