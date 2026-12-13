"""重新生成章节规划（`chapter_plan`）的验收测试。

这一层要钉住四件事，每一条都对应一个"作者会踩到"的坑：

1. **只判这一章涉及的模块**。全书谜题线没开时 `mysteries` 停在 pending 是正常的，
   不能因为要重排一章就去跑 wave2c——那会白烧几分钟模型时间。
2. **扩写失败不挡重排**。作者点的是"重新规划这一章"，Bible 没补上是质量问题，
   不该让他连按钮都点不动；失败原因要带回去，界面上明说。
3. **写过正文的章不许重排**。局面卡换了正文还是按旧卡写的，两边对不上，
   而作者多半没意识到。
4. **执行上下文缓存必须扔掉**。不扔的话导演台还按旧卡推演，作者点了没反应，
   只会再点一次。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import bible_pipeline, chapter_plan


# --------------------------------------------------------------------------- #
# 波次判定
# --------------------------------------------------------------------------- #


class TestNeededWaves:
    """开章前的扩写判定：只认世界规则与常识基线。

    角色 / 地点 / 道具 / 势力 / 谜题的细节不在这里补——它们的演出字段与
    `cast_prep` 完全重合，而 `cast_prep` 是按本章上场名单补的（一遍按需，
    一遍盲目，跑两遍是浪费）。
    """

    def test_world_and_rules_still_pull_wave1(self):
        assert chapter_plan.needed_waves({}, {"worlds"}) == ["wave1"]
        assert chapter_plan.needed_waves({}, {"rules"}) == ["wave1"]

    def test_expanded_wave1_needs_nothing(self):
        status = {"worlds": "expanded", "rules": "expanded"}
        assert chapter_plan.needed_waves(status, {"worlds", "rules"}) == []

    def test_characters_no_longer_pull_wave2a(self):
        """演出卡由 cast_prep 按蓝图点名补，开章前不再跑 wave2a。"""
        assert chapter_plan.needed_waves({}, {"characters"}) == []

    def test_locations_and_items_no_longer_pull_wave2b(self):
        assert chapter_plan.needed_waves({}, {"locations", "items", "factions"}) == []

    def test_mysteries_no_longer_pull_wave2c(self):
        """谜题实体是按需模块；只有常识基线才拉 wave2c。"""
        assert chapter_plan.needed_waves({}, {"mysteries"}) == []

    def test_common_knowledge_baseline_still_pulls_wave2c(self):
        """常识基线是全书级表字段，不能永远空着。"""
        assert chapter_plan.needed_waves({}, {"common_knowledge_baseline"}) == ["wave2c"]

    def test_knowledge_baseline_done_skips_wave2c(self):
        status = {"common_knowledge_baseline": "expanded"}
        assert chapter_plan.needed_waves(status, {"common_knowledge_baseline"}) == []

    def test_wave_order_is_stable(self):
        """wave1 是前提，必须排在 wave2c 之前。"""
        waves = chapter_plan.needed_waves(
            {}, {"common_knowledge_baseline", "worlds"}
        )
        assert waves == ["wave1", "wave2c"]

    def test_unknown_module_is_ignored(self):
        assert chapter_plan.needed_waves({}, {"not_a_module"}) == []


# --------------------------------------------------------------------------- #
# 涉及模块
# --------------------------------------------------------------------------- #


def _document() -> dict:
    return {
        "characters": [
            {
                "character_id": "char_qinjiu",
                "name": "秦九",
                "role_tier": "protagonist",
                "status": "active",
            },
            {
                "character_id": "char_suli",
                "name": "苏黎",
                "role_tier": "key_partner",
                "status": "active",
            },
        ],
        "locations": [
            {"location_id": "loc_duanqiang", "name": "断墙带", "status": "active"},
        ],
        "key_items": [
            {"item_id": "item_lingpai", "name": "身份牌", "status": "active"},
        ],
    }


def _state(location: str = "loc_duanqiang", inventory: list | None = None) -> dict:
    return {
        "world_snapshot": {
            "active_location_id": location,
            "character_states": {},
            "inventory_states": inventory or [],
        }
    }


class TestInvolvedModules:
    async def test_two_characters_pull_relationships(self, monkeypatch):
        """有对手戏就要带关系档案——缺了它蓝图只能写"两人有矛盾"。"""
        monkeypatch.setattr(
            "app.services.chapter_execution._load_or_init_runtime_state",
            AsyncMock(return_value=(_state(), _document(), None, None)),
        )
        modules = await chapter_plan.involved_modules(
            None, "pid", chapter_no=1  # type: ignore[arg-type]
        )
        assert "characters" in modules
        assert "relationships" in modules
        assert "locations" in modules

    async def test_single_character_has_no_relationships(self, monkeypatch):
        doc = _document()
        doc["characters"] = doc["characters"][:1]
        monkeypatch.setattr(
            "app.services.chapter_execution._load_or_init_runtime_state",
            AsyncMock(return_value=(_state(), doc, None, None)),
        )
        modules = await chapter_plan.involved_modules(None, "pid", chapter_no=1)  # type: ignore[arg-type]
        assert "relationships" not in modules

    async def test_items_only_when_in_inventory(self, monkeypatch):
        """道具躺在 Bible 里但不在背包里，这一章用不上，不必为它扩写。"""
        monkeypatch.setattr(
            "app.services.chapter_execution._load_or_init_runtime_state",
            AsyncMock(return_value=(_state(inventory=[]), _document(), None, None)),
        )
        modules = await chapter_plan.involved_modules(None, "pid", chapter_no=1)  # type: ignore[arg-type]
        assert "items" not in modules

        monkeypatch.setattr(
            "app.services.chapter_execution._load_or_init_runtime_state",
            AsyncMock(
                return_value=(
                    _state(inventory=[{"item_id": "item_lingpai", "quantity": 1}]),
                    _document(),
                    None,
                    None,
                )
            ),
        )
        modules = await chapter_plan.involved_modules(None, "pid", chapter_no=1)  # type: ignore[arg-type]
        assert "items" in modules

    async def test_state_load_failure_falls_back_to_all_modules(self, monkeypatch):
        """读不出运行时状态时按全模块判——宁可多扩一次，不要漏扩。"""
        monkeypatch.setattr(
            "app.services.chapter_execution._load_or_init_runtime_state",
            AsyncMock(side_effect=RuntimeError("boom")),
        )
        modules = await chapter_plan.involved_modules(None, "pid", chapter_no=1)  # type: ignore[arg-type]
        assert modules == set(chapter_plan.MODULE_WAVE)

    async def test_world_and_rules_ride_along(self, monkeypatch):
        """世界与规则没有自己的入场判断：有人在台上就得能查。"""
        monkeypatch.setattr(
            "app.services.chapter_execution._load_or_init_runtime_state",
            AsyncMock(return_value=(_state(), _document(), None, None)),
        )
        modules = await chapter_plan.involved_modules(None, "pid", chapter_no=1)  # type: ignore[arg-type]
        assert {"worlds", "rules"} <= modules

    async def test_common_knowledge_baseline_rides_along(self, monkeypatch):
        """常识基线挂在 wave2c 上，但它是全书级表字段——多数书的谜题模块不跑，它也得补。"""
        monkeypatch.setattr(
            "app.services.chapter_execution._load_or_init_runtime_state",
            AsyncMock(return_value=(_state(), _document(), None, None)),
        )
        modules = await chapter_plan.involved_modules(None, "pid", chapter_no=1)  # type: ignore[arg-type]
        assert "common_knowledge_baseline" in modules

        doc = _document()
        doc["common_knowledge_baseline"] = ["进出废墟要登记编号"]
        monkeypatch.setattr(
            "app.services.chapter_execution._load_or_init_runtime_state",
            AsyncMock(return_value=(_state(), doc, None, None)),
        )
        modules = await chapter_plan.involved_modules(None, "pid", chapter_no=1)  # type: ignore[arg-type]
        assert "common_knowledge_baseline" not in modules


class TestFactionScope:
    async def test_active_faction_is_expanded(self, monkeypatch):
        """已登台的势力要补：没有它，压力包的对手只有一个名字，没有立场与底线。"""
        doc = _document()
        doc["factions"] = [
            {"faction_id": "fac_a", "name": "甲", "stage": "active"},
        ]
        monkeypatch.setattr(
            "app.services.chapter_execution._load_or_init_runtime_state",
            AsyncMock(return_value=(_state(), doc, None, None)),
        )
        modules = await chapter_plan.involved_modules(None, "pid", chapter_no=1)  # type: ignore[arg-type]
        assert "factions" in modules

    async def test_inactive_only_factions_do_not_pull_a_wave(self, monkeypatch):
        """只有未登台的储备势力时不跑 wave2b：还没上台，提前写死会限制后面的走向。"""
        doc = _document()
        doc["characters"] = []
        doc["locations"] = []
        doc["key_items"] = []
        doc["factions"] = [{"faction_id": "fac_b", "name": "乙", "stage": "inactive"}]
        assert "factions" not in chapter_plan._supporting_modules(doc, [])


class TestKnowledgeWave:
    def test_empty_knowledge_pulls_wave2c(self):
        """谜题可以是 pending，常识基线不能永远是空的。"""
        waves = chapter_plan.needed_waves({}, {"common_knowledge_baseline"})
        assert waves == ["wave2c"]

    def test_filled_knowledge_is_done(self):
        status = {"common_knowledge_baseline": "expanded"}
        assert chapter_plan.needed_waves(status, {"common_knowledge_baseline"}) == []

    def test_mystery_pending_alone_never_pulls_a_wave(self):
        """谜题待定不触发扩写——防线应该是「常识基线已补」，而不是顺手跑一遍 wave2c。"""
        assert (
            chapter_plan.needed_waves(
                {"mysteries": "pending", "common_knowledge_baseline": "expanded"}, set()
            )
            == []
        )

    def test_mysteries_and_knowledge_together_pull_one_wave(self):
        """谜题和常识基线都在同一波里：只要跑一次，不是两次。"""
        waves = chapter_plan.needed_waves({}, {"mysteries", "common_knowledge_baseline"})
        assert waves == ["wave2c"]



# --------------------------------------------------------------------------- #
# 扩写前置
# --------------------------------------------------------------------------- #


class TestKnowhow:
    """Faction / knowledge status prompts：钉住「已登台才扩、常识基线不写谜题」。"""

    def test_faction_rule_only_expands_active(self):
        prompt = bible_pipeline.wave_system_prompt("wave2b")
        assert "stage='active'" in prompt
        assert "inactive" in prompt

    def test_knowledge_baseline_is_not_a_mystery(self):
        prompt = bible_pipeline.wave_system_prompt("wave2c")
        assert "common_knowledge_baseline" in prompt


class TestEnsureBibleExpanded:
    async def test_no_bible_reports_error_without_calling_model(self, monkeypatch):
        monkeypatch.setattr(
            chapter_plan,
            "bible_store",
            SimpleNamespace(current_bible=AsyncMock(return_value=None)),
        )
        expand = AsyncMock()
        monkeypatch.setattr(chapter_plan, "expand_bible", expand)

        report = await chapter_plan._ensure_bible_expanded(
            None, "pid", modules={"characters"}, user_id=None  # type: ignore[arg-type]
        )
        assert report["waves"] == []
        assert "还没有故事圣经" in report["error"]
        expand.assert_not_awaited()

    async def test_fully_expanded_skips_model(self, monkeypatch):
        bible = SimpleNamespace(
            module_status={"worlds": "expanded", "rules": "expanded"}
        )
        monkeypatch.setattr(
            chapter_plan,
            "bible_store",
            SimpleNamespace(current_bible=AsyncMock(return_value=bible)),
        )
        expand = AsyncMock()
        monkeypatch.setattr(chapter_plan, "expand_bible", expand)

        report = await chapter_plan._ensure_bible_expanded(
            None, "pid", modules={"worlds", "rules"}, user_id=None  # type: ignore[arg-type]
        )
        assert report["waves"] == []
        assert report["error"] == ""
        expand.assert_not_awaited()

    async def test_pending_wave1_runs_the_wave(self, monkeypatch):
        bible = SimpleNamespace(module_status={"worlds": "pending"})
        monkeypatch.setattr(
            chapter_plan,
            "bible_store",
            SimpleNamespace(current_bible=AsyncMock(return_value=bible)),
        )
        monkeypatch.setattr(chapter_plan, "build_context", AsyncMock(return_value={}))
        expand = AsyncMock(
            return_value=(
                SimpleNamespace(module_status={"worlds": "expanded"}),
                {"problems": ["规则边界仍是空的"]},
            )
        )
        monkeypatch.setattr(chapter_plan, "expand_bible", expand)

        report = await chapter_plan._ensure_bible_expanded(
            None, "pid", modules={"worlds", "rules"}, user_id=None  # type: ignore[arg-type]
        )
        assert report["waves"] == ["wave1"]
        assert report["module_status"] == {"worlds": "expanded"}
        assert report["problems"] == ["规则边界仍是空的"]
        assert expand.await_args.kwargs["waves"] == ["wave1"]

    async def test_expansion_failure_does_not_raise(self, monkeypatch):
        """扩写炸了也要把 waves 带回去——界面要能说"补了但没补上"。"""
        bible = SimpleNamespace(module_status={"worlds": "pending"})
        monkeypatch.setattr(
            chapter_plan,
            "bible_store",
            SimpleNamespace(current_bible=AsyncMock(return_value=bible)),
        )
        monkeypatch.setattr(chapter_plan, "build_context", AsyncMock(return_value={}))
        monkeypatch.setattr(
            chapter_plan, "expand_bible", AsyncMock(side_effect=RuntimeError("模型超时"))
        )

        report = await chapter_plan._ensure_bible_expanded(
            None, "pid", modules={"worlds"}, user_id=None  # type: ignore[arg-type]
        )
        assert report["waves"] == ["wave1"]
        assert "模型超时" in report["error"]


# --------------------------------------------------------------------------- #
# 拦截判定
# --------------------------------------------------------------------------- #


def _fake_fetch_one(row: dict | None, versions: int = 0):
    async def _fetch(session, sql, **kwargs):  # noqa: ANN001, ANN202
        if "FROM chapters" in sql:
            return row
        if "FROM chapter_versions" in sql:
            return {"n": versions}
        raise AssertionError(f"没预期的查询：{sql}")

    return _fetch


class TestBlockedReason:
    async def test_missing_chapter(self, monkeypatch):
        monkeypatch.setattr(chapter_plan, "fetch_one", _fake_fetch_one(None))
        reason, row = await chapter_plan._blocked_reason(None, "pid", "cid")  # type: ignore[arg-type]
        assert reason == "章节不存在"
        assert row is None

    @pytest.mark.parametrize(
        ("status", "word"),
        [("finalized", "定稿"), ("published", "发布")],
    )
    async def test_locked_status(self, monkeypatch, status, word):
        row = {"id": "cid", "chapter_no": 3, "status": status, "word_count": 0}
        monkeypatch.setattr(chapter_plan, "fetch_one", _fake_fetch_one(row))
        reason, _ = await chapter_plan._blocked_reason(None, "pid", "cid")  # type: ignore[arg-type]
        assert word in reason

    async def test_written_versions_block(self, monkeypatch):
        row = {"id": "cid", "chapter_no": 3, "status": "directing", "word_count": 0}
        monkeypatch.setattr(chapter_plan, "fetch_one", _fake_fetch_one(row, versions=2))
        reason, _ = await chapter_plan._blocked_reason(None, "pid", "cid")  # type: ignore[arg-type]
        assert "渲染过正文" in reason

    async def test_word_count_blocks(self, monkeypatch):
        row = {"id": "cid", "chapter_no": 3, "status": "directing", "word_count": 900}
        monkeypatch.setattr(chapter_plan, "fetch_one", _fake_fetch_one(row))
        reason, _ = await chapter_plan._blocked_reason(None, "pid", "cid")  # type: ignore[arg-type]
        assert "字数非零" in reason

    async def test_clean_chapter_is_allowed(self, monkeypatch):
        row = {"id": "cid", "chapter_no": 1, "status": "directing", "word_count": 0}
        monkeypatch.setattr(chapter_plan, "fetch_one", _fake_fetch_one(row))
        reason, got = await chapter_plan._blocked_reason(None, "pid", "cid")  # type: ignore[arg-type]
        assert reason == ""
        assert got["chapter_no"] == 1


# --------------------------------------------------------------------------- #
# 编排
# --------------------------------------------------------------------------- #


class TestRegenerateChapterPlan:
    def _patch_ok(self, monkeypatch, *, result: dict | None = None, bible: dict | None = None):
        monkeypatch.setattr(
            chapter_plan,
            "_blocked_reason",
            AsyncMock(
                return_value=(
                    "",
                    {"id": "cid", "chapter_no": 2, "status": "directing", "word_count": 0},
                )
            ),
        )
        monkeypatch.setattr(
            chapter_plan, "involved_modules", AsyncMock(return_value={"characters"})
        )
        monkeypatch.setattr(
            chapter_plan,
            "_ensure_bible_expanded",
            AsyncMock(
                return_value=bible
                or {"waves": [], "error": "", "module_status": {}, "problems": []}
            ),
        )
        regenerate = AsyncMock(
            return_value=result
            or {"ok": True, "payload": {"title": "新的章名", "warnings": []}, "error": ""}
        )
        monkeypatch.setattr(
            "app.services.next_chapter.regenerate_chapter_card", regenerate
        )
        return regenerate

    async def test_blocked_chapter_skips_everything(self, monkeypatch):
        monkeypatch.setattr(
            chapter_plan,
            "_blocked_reason",
            AsyncMock(
                return_value=(
                    "本章已定稿，重排会让正文与局面卡对不上",
                    {"id": "cid", "chapter_no": 2, "status": "finalized"},
                )
            ),
        )
        involved = AsyncMock()
        monkeypatch.setattr(chapter_plan, "involved_modules", involved)
        regenerate = AsyncMock()
        monkeypatch.setattr(
            "app.services.next_chapter.regenerate_chapter_card", regenerate
        )

        report = await chapter_plan.regenerate_chapter_plan(None, "pid", "cid")  # type: ignore[arg-type]
        assert report["ok"] is False
        assert "定稿" in report["error"]
        assert report["chapter_no"] == 2
        involved.assert_not_awaited()
        regenerate.assert_not_awaited()

    async def test_happy_path_reports_waves_and_title(self, monkeypatch):
        regenerate = self._patch_ok(
            monkeypatch,
            bible={
                "waves": ["wave2a"],
                "error": "",
                "module_status": {"characters": "expanded"},
                "problems": [],
            },
        )
        report = await chapter_plan.regenerate_chapter_plan(None, "pid", "cid")  # type: ignore[arg-type]
        assert report["ok"] is True
        assert report["title"] == "新的章名"
        assert report["bible_waves"] == ["wave2a"]
        assert report["bible_error"] == ""
        assert regenerate.await_args.kwargs["chapter_no"] == 2

    async def test_bible_error_is_carried_through(self, monkeypatch):
        self._patch_ok(
            monkeypatch,
            bible={
                "waves": ["wave2a"],
                "error": "模型超时",
                "module_status": {},
                "problems": [],
            },
        )
        report = await chapter_plan.regenerate_chapter_plan(None, "pid", "cid")  # type: ignore[arg-type]
        assert report["ok"] is True
        assert report["bible_error"] == "模型超时"

    async def test_failed_plan_regeneration_is_reported(self, monkeypatch):
        self._patch_ok(
            monkeypatch,
            result={"ok": False, "payload": None, "error": "局面卡生成失败"},
        )
        report = await chapter_plan.regenerate_chapter_plan(None, "pid", "cid")  # type: ignore[arg-type]
        assert report["ok"] is False
        assert report["error"] == "局面卡生成失败"

    async def test_execution_cache_is_popped(self, monkeypatch):
        """不扔缓存的话，导演台还按旧卡推演，作者点了看不出变化。"""
        from app.services import chapter_execution

        key = "pid:cid"
        chapter_execution._EXECUTION_STATE_CACHE[key] = {"stale": True}
        self._patch_ok(monkeypatch)
        try:
            await chapter_plan.regenerate_chapter_plan(None, "pid", "cid")  # type: ignore[arg-type]
            assert key not in chapter_execution._EXECUTION_STATE_CACHE
        finally:
            chapter_execution._EXECUTION_STATE_CACHE.pop(key, None)

    async def test_warnings_are_surfaced(self, monkeypatch):
        self._patch_ok(
            monkeypatch,
            result={
                "ok": True,
                "payload": {"title": "章名", "warnings": ["靶心缺失，已降级"]},
                "error": "",
            },
        )
        report = await chapter_plan.regenerate_chapter_plan(None, "pid", "cid")  # type: ignore[arg-type]
        assert report["warnings"] == ["靶心缺失，已降级"]


class TestWaveLabels:
    def test_every_wave_has_a_label(self):
        """界面只读 labels。漏一个就会漏出 `wave2c` 这种内部编号。"""
        from app.services.bible_pipeline import WAVE_MODULES

        for wave in WAVE_MODULES:
            assert wave in chapter_plan.WAVE_LABELS
            assert not chapter_plan.WAVE_LABELS[wave].startswith("wave")

    async def test_report_carries_labels_not_ids(self, monkeypatch):
        monkeypatch.setattr(
            chapter_plan,
            "_blocked_reason",
            AsyncMock(
                return_value=(
                    "",
                    {"id": "cid", "chapter_no": 1, "status": "directing", "word_count": 0},
                )
            ),
        )
        monkeypatch.setattr(
            chapter_plan, "involved_modules", AsyncMock(return_value={"relationships"})
        )
        monkeypatch.setattr(
            chapter_plan,
            "_ensure_bible_expanded",
            AsyncMock(
                return_value={
                    "waves": ["wave2a"],
                    "error": "",
                    "module_status": {},
                    "problems": [],
                }
            ),
        )
        monkeypatch.setattr(
            "app.services.next_chapter.regenerate_chapter_card",
            AsyncMock(return_value={"ok": True, "payload": {"title": "章名"}, "error": ""}),
        )

        report = await chapter_plan.regenerate_chapter_plan(None, "pid", "cid")  # type: ignore[arg-type]
        assert report["bible_waves"] == ["wave2a"]
        assert report["bible_wave_labels"] == ["人物与关系"]
