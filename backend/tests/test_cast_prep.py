"""演出卡补全（`cast_prep`）的验收测试。

这一层解决的是"提示挂了但没人补"的死信问题：导演台上那条「演出卡还缺」原来
只让作者去故事圣经手填，于是它一直挂着，正文一直在现编外貌与口吻。
现在排完局面卡自动按蓝图名单补，同时给已开着的章一个就地按钮。

几条必须钉住的边界：
- 只补**这一章要上台**的人，不是全书所有人；
- 只填**空着的**字段（作者写过的字不能被模型覆盖）；
- 模型返回 id、空话、清单外的字段，一律丢掉；
- 调用失败**不写任何数据**，也不能挡住开章。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import cast_prep


def _doc() -> dict:
    return {
        "characters": [
            {
                "character_id": "char_qinjiu",
                "name": "秦九",
                "role_tier": "protagonist",
                "public_identity": "拾荒客",
                "appearance": "",
                "voice_profile": None,
                "stable_traits": [],
            },
            {
                "character_id": "char_suli",
                "name": "苏黎",
                "role_tier": "key_partner",
                "public_identity": "被反绑的货",
                "appearance": "灰扑扑的短发",
                "voice_profile": {"speech_style": "短句，气声", "catchphrase": ""},
                "stable_traits": ["咬嘴唇"],
            },
            {
                "character_id": "char_longtao",
                "name": "路人",
                "role_tier": "minor",
                "public_identity": "排队的人",
                "appearance": "",
                "voice_profile": None,
                "stable_traits": [],
            },
            {
                "character_id": "char_dead",
                "name": "已死的人",
                "role_tier": "antagonist",
                "appearance": "",
                "voice_profile": None,
                "stable_traits": [],
            },
        ],
        "locations": [
            {
                "location_id": "loc_duanqiang",
                "name": "断墙带",
                "strategic_value": "货仓",
                "connected_location_ids": ["loc_handong"],
                "sensory_detail": None,
                "stable_features": [],
                "access_conditions": [],
            },
            {
                "location_id": "loc_handong",
                "name": "涵洞棚屋区",
                "sensory_detail": "霉味",
                "stable_features": ["矮棚"],
                "access_conditions": ["侧身过"],
            },
        ],
        "key_items": [
            {
                "item_id": "item_tiepian",
                "name": "坐标铁皮片",
                "physical_appearance": "",
                "abnormal_detail": "",
            }
        ],
    }


def _state(*, location: str = "loc_duanqiang") -> dict:
    return {
        "world_snapshot": {
            "active_location_id": location,
            "character_states": {
                "char_qinjiu": {"existence": "alive", "current_location_id": location},
                "char_suli": {"existence": "alive", "current_location_id": location},
                "char_longtao": {"existence": "alive", "current_location_id": "loc_yancang"},
                "char_dead": {"existence": "dead"},
            },
            "inventory_states": [{"owner_character_id": "char_qinjiu", "item_id": "item_tiepian"}],
        }
    }


class TestCastSelection:
    def test_core_and_on_stage_characters_only(self):
        cast = cast_prep.cast_for_chapter(_doc(), _state())
        ids = [c["entity_id"] for c in cast]
        assert "char_qinjiu" in ids, "主角必补"
        assert "char_suli" in ids, "核心档位必补"
        assert "char_longtao" not in ids, "次要档位且不在场：不补，龙套写死口吻是浪费"
        assert "char_dead" not in ids, "死人不补外貌，否则下一章的尸体描写串味"

    def test_minor_character_on_stage_is_included(self):
        state = _state()
        state["world_snapshot"]["character_states"]["char_longtao"]["current_location_id"] = (
            "loc_duanqiang"
        )
        ids = [c["entity_id"] for c in cast_prep.cast_for_chapter(_doc(), state)]
        assert "char_longtao" in ids

    def test_opening_location_and_its_neighbour_are_included(self):
        ids = [c["entity_id"] for c in cast_prep.cast_for_chapter(_doc(), _state())]
        assert "loc_duanqiang" in ids, "开局地点必补"
        assert "loc_handong" in ids, "相连地点一起补：这一章很可能就挪过去"

    def test_inventory_item_is_included(self):
        ids = [c["entity_id"] for c in cast_prep.cast_for_chapter(_doc(), _state())]
        assert "item_tiepian" in ids

    def test_blueprint_named_characters_come_first(self):
        """点名模式：名单里的人先补，超集里其余的人这一轮不碰。

        2026-12-13 起 `extra_character_ids`（并集）换成了 `only_ids`（只认名单）：
        并集模式下"点了路人"仍然会把核心档位全员一起补，而那正是要省掉的那部分。
        """
        cast = cast_prep.cast_for_chapter(
            _doc(), _state(), only_ids=["char_longtao"]
        )
        assert [c["entity_id"] for c in cast] == ["char_longtao"]

    def test_limit_caps_the_batch(self):
        cast = cast_prep.cast_for_chapter(_doc(), _state(), limit=2)
        assert len(cast) == 2


class TestOnlyIds:
    """排卡之后按蓝图名单补：只补点名的，不补"核心档位全员"。

    这一组钉的是"补得太多"这个新问题：排卡前谁上场还不知道，只能按超集猜；
    实测一个三章的书，猜出来的名单里有一半这一章根本没戏。
    """

    def test_only_named_entities_are_picked(self):
        cast = cast_prep.cast_for_chapter(
            _doc(), _state(), only_ids=["char_longtao", "loc_handong"]
        )
        assert [c["entity_id"] for c in cast] == ["char_longtao", "loc_handong"], (
            "只补点名的两个，顺序照名单"
        )

    def test_named_entity_ignores_tier_and_presence(self):
        # 蓝图点名了一个死人（闪回 / 尸体被发现），照样补：名单比在场状态更硬。
        cast = cast_prep.cast_for_chapter(_doc(), _state(), only_ids=["char_dead"])
        assert [c["entity_id"] for c in cast] == ["char_dead"]

    def test_unknown_ids_are_dropped(self):
        # 幽灵 id（Bible 里没有）不能凭空造一条补全任务出来。
        assert cast_prep.cast_for_chapter(
            _doc(), _state(), only_ids=["char_ghost", "loc_ghost"]
        ) == []

    def test_empty_list_falls_back_to_superset(self):
        """旧快照没有 `involved_*_ids`：空表要退回核心档位，不能一章都不补。"""
        ids = [c["entity_id"] for c in cast_prep.cast_for_chapter(_doc(), _state(), only_ids=[])]
        assert "char_qinjiu" in ids
        assert "char_suli" in ids
        assert "loc_duanqiang" in ids

    def test_only_ids_of_merges_four_fields_in_order(self):
        bp = SimpleNamespace(
            involved_character_ids=["char_qinjiu", "char_suli", "char_qinjiu"],
            involved_location_ids=["loc_duanqiang"],
            involved_item_ids=["item_tiepian"],
            involved_faction_ids=["fac_huidong"],
        )
        assert cast_prep.only_ids_of(bp) == [
            "char_qinjiu",
            "char_suli",
            "loc_duanqiang",
            "item_tiepian",
            "fac_huidong",
        ], "四路合并、去重保序"

    def test_only_ids_of_tolerates_old_blueprint(self):
        assert cast_prep.only_ids_of(SimpleNamespace()) == []
        assert cast_prep.only_ids_of(None) == []


class TestGapCollection:
    def test_only_missing_fields_are_asked(self):
        gaps = cast_prep.collect_gaps(_doc(), cast_prep.cast_for_chapter(_doc(), _state()))
        suli = next(g for g in gaps if g["entity_id"] == "char_suli")
        # 已有 appearance 与 speech_style、stable_traits，只剩口头禅
        assert suli["ask"] == ["catchphrase"]

    def test_voice_profile_paths_become_flat_keys(self):
        gaps = cast_prep.collect_gaps(_doc(), cast_prep.cast_for_chapter(_doc(), _state()))
        qinjiu = next(g for g in gaps if g["entity_id"] == "char_qinjiu")
        assert qinjiu["missing"] == [
            "appearance",
            "voice_profile.speech_style",
            "voice_profile.catchphrase",
            "stable_traits",
        ]
        assert qinjiu["ask"] == ["appearance", "speech_style", "catchphrase", "stable_traits"]

    def test_complete_entities_are_not_reported(self):
        gaps = cast_prep.collect_gaps(_doc(), cast_prep.cast_for_chapter(_doc(), _state()))
        assert "loc_handong" not in {g["entity_id"] for g in gaps}

    def test_prompt_lists_context_and_only_asked_keys(self):
        doc = _doc()
        gaps = cast_prep.collect_gaps(doc, cast_prep.cast_for_chapter(doc, _state()))
        prompt = cast_prep.build_fill_prompt(doc, gaps)
        assert "拾荒客" in prompt, "已有档案要作为硬约束给模型"
        assert "需要补：appearance、speech_style、catchphrase、stable_traits" in prompt
        assert "stable_traits" in prompt


class TestFillParsing:
    def _gaps(self):
        doc = _doc()
        return cast_prep.collect_gaps(doc, cast_prep.cast_for_chapter(doc, _state()))

    def test_valid_payload_is_cleaned_and_kept(self):
        gaps = self._gaps()
        fills = cast_prep.parse_fills(
            {
                "characters": {
                    "char_qinjiu": {
                        "appearance": " 左眉骨一道旧疤，外衣肩头磨得发亮 ",
                        "speech_style": "句子短，先算账再说人话",
                        "catchphrase": "先过秤",
                        "stable_traits": ["说话前先摸腰后", "数东西用指节", "不接别人的话头"],
                    }
                }
            },
            gaps,
        )
        assert fills["char_qinjiu"]["appearance"] == "左眉骨一道旧疤，外衣肩头磨得发亮"
        assert len(fills["char_qinjiu"]["stable_traits"]) == 3

    def test_id_as_description_is_rejected(self):
        fills = cast_prep.parse_fills(
            {"characters": {"char_qinjiu": {"appearance": "char_qinjiu"}}}, self._gaps()
        )
        assert fills == {}

    def test_empty_placeholder_words_are_rejected(self):
        fills = cast_prep.parse_fills(
            {"characters": {"char_qinjiu": {"appearance": "待定", "catchphrase": "未知"}}},
            self._gaps(),
        )
        assert fills == {}

    def test_entities_and_fields_outside_the_list_are_ignored(self):
        fills = cast_prep.parse_fills(
            {
                "characters": {
                    "char_longtao": {"appearance": "随便一个人"},
                    "char_qinjiu": {
                        "appearance": "左眉骨一道旧疤",
                        # 清单里没要求补 personality：模型很爱顺手"优化"性格
                        "personality": "阴沉",
                    },
                }
            },
            self._gaps(),
        )
        assert "char_longtao" not in fills
        assert "personality" not in fills["char_qinjiu"]

    def test_long_text_is_clipped_not_dropped(self):
        fills = cast_prep.parse_fills(
            {"characters": {"char_qinjiu": {"appearance": "疤" * 400}}}, self._gaps()
        )
        assert len(fills["char_qinjiu"]["appearance"]) == 160

    def test_speech_fields_are_nested_back_into_voice_profile(self):
        patch = cast_prep._to_entity_patch(
            "characters",
            "char_qinjiu",
            "秦九",
            {"appearance": "旧疤", "speech_style": "短句", "catchphrase": "先过秤"},
        )
        assert patch["appearance"] == "旧疤"
        assert patch["voice_profile"] == {"speech_style": "短句", "catchphrase": "先过秤"}
        assert "speech_style" not in patch


class TestEnsureCastReady:
    @pytest.mark.asyncio
    async def test_no_gap_means_no_model_call(self, monkeypatch):
        doc = _doc()
        for char in doc["characters"]:
            char.update(
                {
                    "appearance": "有",
                    "voice_profile": {"speech_style": "有", "catchphrase": "有"},
                    "stable_traits": ["有"],
                }
            )
        for loc in doc["locations"]:
            loc.update(
                {"sensory_detail": "有", "stable_features": ["有"], "access_conditions": ["有"]}
            )
        for item in doc["key_items"]:
            item.update({"physical_appearance": "有", "abnormal_detail": "有"})
        called = AsyncMock()
        monkeypatch.setattr(
            "app.services.model_gateway.model_gateway.chat_completion", called
        )
        report = await cast_prep.ensure_cast_ready(
            AsyncMock(), "p1", document=doc, starting_state=_state(), chapter_no=2
        )
        assert report["written"] == 0
        assert report["error"] == ""
        called.assert_not_called()

    @pytest.mark.asyncio
    async def test_model_failure_writes_nothing(self, monkeypatch):
        monkeypatch.setattr(
            "app.services.model_gateway.model_gateway.chat_completion",
            AsyncMock(side_effect=RuntimeError("model down")),
        )
        upsert = AsyncMock()
        monkeypatch.setattr("app.services.bible_store.upsert_entities", upsert)
        report = await cast_prep.ensure_cast_ready(
            AsyncMock(), "p1", document=_doc(), starting_state=_state(), chapter_no=1
        )
        assert "model down" in report["error"]
        assert report["written"] == 0
        upsert.assert_not_called()

    @pytest.mark.asyncio
    async def test_successful_fill_writes_only_asked_fields(self, monkeypatch):
        monkeypatch.setattr(
            "app.services.model_gateway.model_gateway.chat_completion",
            AsyncMock(
                return_value=SimpleNamespace(
                    parsed={
                        "characters": {
                            "char_qinjiu": {
                                "appearance": "左眉骨一道旧疤",
                                "speech_style": "句子短，先算账",
                                "catchphrase": "先过秤",
                                "stable_traits": ["说话前先摸腰后"],
                            }
                        },
                        "locations": {
                            "loc_duanqiang": {
                                "sensory_detail": "碎石灰混着汗味",
                                "stable_features": ["半截楼板斜插着"],
                                "access_conditions": ["得侧身"],
                            }
                        },
                    },
                    content="",
                )
            ),
        )
        monkeypatch.setattr(
            "app.services.bible_store.current_bible",
            AsyncMock(return_value=SimpleNamespace(id="bible-1")),
        )
        upsert = AsyncMock(return_value=1)
        monkeypatch.setattr("app.services.bible_store.upsert_entities", upsert)

        report = await cast_prep.ensure_cast_ready(
            AsyncMock(), "p1", document=_doc(), starting_state=_state(), chapter_no=1
        )

        assert report["written"] == 2
        assert {f["entity_id"] for f in report["filled"]} == {"char_qinjiu", "loc_duanqiang"}
        modules = [call.args[2] for call in upsert.await_args_list]
        assert set(modules) == {"characters", "locations"}
        char_patch = upsert.await_args_list[0].args[3][0]
        assert char_patch["voice_profile"] == {
            "speech_style": "句子短，先算账",
            "catchphrase": "先过秤",
        }

    @pytest.mark.asyncio
    async def test_garbage_output_is_reported_not_written(self, monkeypatch):
        monkeypatch.setattr(
            "app.services.model_gateway.model_gateway.chat_completion",
            AsyncMock(return_value=SimpleNamespace(parsed=None, content="不是 JSON")),
        )
        upsert = AsyncMock()
        monkeypatch.setattr("app.services.bible_store.upsert_entities", upsert)
        report = await cast_prep.ensure_cast_ready(
            AsyncMock(), "p1", document=_doc(), starting_state=_state(), chapter_no=1
        )
        assert report["error"]
        assert report["written"] == 0
        upsert.assert_not_called()

    @pytest.mark.asyncio
    async def test_only_ids_narrows_the_model_prompt(self, monkeypatch):
        """名单收窄要一路传导到提示词：模型不该看到名单外的人。"""
        seen: dict = {}

        async def _chat(**kwargs):  # noqa: ANN003
            seen["prompt"] = kwargs["messages"][1]["content"]
            return SimpleNamespace(parsed={}, content="")

        monkeypatch.setattr("app.services.model_gateway.model_gateway.chat_completion", _chat)
        report = await cast_prep.ensure_cast_ready(
            AsyncMock(),
            "p1",
            document=_doc(),
            starting_state=_state(),
            chapter_no=1,
            only_ids=["char_suli"],
        )
        assert report["cast"] == ["characters/char_suli"]
        assert "char_suli" in seen["prompt"]
        assert "char_qinjiu" not in seen["prompt"], "名单外的主角这一轮不补"

    @pytest.mark.asyncio
    async def test_overflowing_cast_is_deferred(self, monkeypatch):
        doc = _doc()
        doc["characters"] = [
            {
                "character_id": f"char_{i}",
                "name": f"角色{i}",
                "role_tier": "key_partner",
                "appearance": "",
                "voice_profile": None,
                "stable_traits": [],
            }
            for i in range(12)
        ]
        monkeypatch.setattr(
            "app.services.model_gateway.model_gateway.chat_completion",
            AsyncMock(return_value=SimpleNamespace(parsed={}, content="")),
        )
        report = await cast_prep.ensure_cast_ready(
            AsyncMock(), "p1", document=doc, starting_state=_state(), chapter_no=1
        )
        # `cast` 是"这一章要补的全部"，`deferred` 是"这次没轮上的"
        assert len(report["cast"]) == 14
        assert len(report["deferred"]) == 14 - cast_prep.MAX_ENTITIES


class TestPayloadExtraction:
    """网关响应的取数顺序（2026-12-12 线上实录）。

    那一次模型输出了 3095 字符的完整档案，接口却回"模型没有给出可用的档案内容"，
    一个字都没写进 Bible——因为 `_payload` 先读 `content`，而这条链路上
    `content` 是空串、可用 JSON 在 `parsed_json` 里。
    """

    def test_parsed_json_wins_even_when_content_is_empty(self):
        resp = SimpleNamespace(
            content="",
            parsed_json={"characters": {"c1": {"appearance": "旧疤"}}},
        )
        assert cast_prep._payload(resp) == {"characters": {"c1": {"appearance": "旧疤"}}}

    def test_content_is_the_fallback(self):
        resp = SimpleNamespace(content='{"characters": {"c1": {"appearance": "旧疤"}}}')
        assert cast_prep._payload(resp)["characters"]["c1"]["appearance"] == "旧疤"

    def test_raw_content_wrapper_is_unwrapped(self):
        inner = '{"characters": {"c1": {"appearance": "旧疤"}}}'
        resp = SimpleNamespace(content="", parsed_json={"raw_content": inner})
        assert cast_prep._payload(resp)["characters"]["c1"]["appearance"] == "旧疤"

    def test_garbage_still_returns_none(self):
        assert cast_prep._payload(SimpleNamespace(content="不是 JSON", parsed_json=None)) is None


def test_prompt_states_the_expected_entity_count():
    """清单里有几个实体要写在最后。

    2026-12-12 实测：2 个地点 + 3 件道具，模型只回地点，道具整段消失——不报错，
    只是安静地少写一半，下次开章又重问一遍。数量必须是硬要求。
    """
    doc = _doc()
    gaps = cast_prep.collect_gaps(doc, cast_prep.cast_for_chapter(doc, _state()))
    prompt = cast_prep.build_fill_prompt(doc, gaps)
    assert f"清单共 {len(gaps)} 个实体" in prompt
    assert "一个都不能少" in prompt
    assert "items/item_tiepian" in prompt


@pytest.mark.asyncio
async def test_writing_one_voice_field_does_not_erase_the_other(monkeypatch):
    """补口吻不能抹掉口头禅。

    真实事故（2026-12-12）：冯坡的 `voice_profile` 只剩 catchphrase，点一次
    「补齐演出卡」补上 speech_style、catchphrase 又空了，再点又反过来——
    缺口提示永远挂着，作者以为按钮没生效。

    根因不在模型：`voice_profile` 是 JSON 列，`upsert_entities` 把子对象整块覆盖。
    现在合并写，patch 只改自己那几个键。
    """
    from contextlib import asynccontextmanager

    from app.services import bible_store

    captured: dict = {}

    class _Session:
        async def execute(self, stmt, params=None):  # noqa: ANN001
            if params and "voice_profile" in params:
                captured.update(params)

    @asynccontextmanager
    async def _tx(_session):  # noqa: ANN001
        yield

    async def _fetch_one(_session, _sql, **_kw):  # noqa: ANN001
        return {
            "character_id": "char_fengpo",
            "name": "冯坡",
            "voice_profile": {"catchphrase": "急啥，进了灰坳的门，就没有饿死的人。"},
            "field_sources": {},
        }

    async def _limits(_session, _module):  # noqa: ANN001
        return {}

    monkeypatch.setattr(bible_store, "transaction", _tx)
    monkeypatch.setattr(bible_store, "fetch_one", _fetch_one)
    monkeypatch.setattr(bible_store, "_text_limits", _limits)

    await bible_store.upsert_entities(
        _Session(), "b1", "characters",
        [
            {
                "character_id": "char_fengpo",
                "name": "冯坡",
                "voice_profile": {"speech_style": "短句，先算账"},
            }
        ],
    )

    import json as _json

    written = captured.get("voice_profile")
    merged = written if isinstance(written, dict) else _json.loads(written or "{}")
    assert merged["speech_style"] == "短句，先算账"
    assert merged["catchphrase"] == "急啥，进了灰坳的门，就没有饿死的人。", "口头禅不能被覆盖掉"
