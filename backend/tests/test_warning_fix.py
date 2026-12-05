from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.schemas.document_envelope import WarningFixRequest
from app.services import document_envelope as doc_service
from app.services import warning_fix as fix_service


# ---------------------------------------------------------------------------
# 样本：一份带「层级名与反派重名」警告的圣经
# ---------------------------------------------------------------------------

TIER_NAME = "回廊之主"
NEW_TIER_NAME = "归途者"


def _bible() -> dict:
    return {
        "bible_version": "2.0",
        "world": {
            "background": "异世界由一套隐藏的规则体系驱动。",
            "world_rules": [
                {
                    "rule_id": "rule_01",
                    "description": f"异世界的每个惊悚现象都由{TIER_NAME}驱动的体系产生。",
                }
            ],
        },
        "factions": [
            {
                "faction_id": "fac_01",
                "name": "规则体系",
                "nature": f"由{TIER_NAME}驱动，是主角对抗的对象。",
            }
        ],
        "characters": [
            {
                "character_id": "char_protagonist",
                "name": "沈一鸣",
                "appearance": "身材中等，面容清秀，右眼角有一道浅褐色细疤。",
                "speech_style": "语言风格幽默、逻辑清晰，语气轻松。",
            },
            {
                "character_id": "char_recurring_01",
                "name": "林晓",
                "appearance": "身材中等，面容清秀，右眼角有一道浅褐色细疤。",
                "speech_style": "语言风格朴实、逻辑清晰，语气轻松。",
            },
            {
                "character_id": "char_antagonist_01",
                "name": "墨渊",
                "public_identity": f"异世界的恐怖事件核心，{TIER_NAME}，是恐怖事件体系的驱动者。",
                "appearance": "身材高大，面容冷峻。",
                "speech_style": "语言风格朴实、逻辑清晰，语气轻松。",
            },
        ],
        "power_systems": [
            {
                "system_id": "sys_01",
                "name": "规则破解体系",
                "tier_system": [
                    {"tier_name": "初醒者", "description": "刚穿越。"},
                    {"tier_name": "破解者", "description": "掌握基础规则。"},
                    {"tier_name": "规则掌控者", "description": "掌握核心规则。"},
                    {"tier_name": TIER_NAME, "description": "掌握穿越真相。"},
                ],
                "tiers_or_stages": ["初醒者", "破解者", "规则掌控者", TIER_NAME],
            }
        ],
        "relationships": [],
        "mystery_registry": [],
        "key_items": [],
        "locations": [],
        "unresolved_items": [],
        "common_knowledge_baseline": [],
    }


WARNINGS = [
    {
        "field_path": "power_systems.sys_01.tier_system[3].tier_name",
        "issue": f"第四层级名称为「{TIER_NAME}」，与反派墨渊的身份重名，易造成混淆。",
        "suggested_fix": "保留反派墨渊的身份，把这一层级改名为「归途者」一类不撞名的称呼。",
    },
    {
        "field_path": "characters.char_recurring_01.appearance",
        "issue": "林晓的外貌描述与主角沈一鸣几乎完全相同。",
        "suggested_fix": "保留主角的圆框眼镜与手册，把林晓改成短发、左眉疤与工装裤。",
    },
]

NEW_APPEARANCE = "身材瘦小，齐耳短发，左眉尾有一颗小痣，常年穿洗得发白的灰蓝工装裤。"


def _entity(document: dict, list_key: str, entity_id: str) -> dict:
    """按业务 id 取实体。

    存储换成实体表之后，读回来的文档是**规范化投影**：列表按业务 id 排序
    （`char_antagonist_01` 排在最前），所以断言不能按下标，只能按 id。
    """
    for item in document.get(list_key) or []:
        if entity_id in item.values():
            return item
    raise AssertionError(f"{list_key} 里没有 {entity_id}：{[list(i.values())[0] for i in document.get(list_key) or []]}")


def _subset_equal(expected, actual) -> bool:
    """`expected` 里写到的每个字段，在 `actual` 里都必须一字不差。

    投影会补上 v3 字段（`tier_system` 多了 capabilities / cost_or_limits），
    所以只能按「输入里出现过的键」比，不能整块相等。
    """
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        return all(
            key in actual and _subset_equal(value, actual[key])
            for key, value in expected.items()
        )
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(expected) != len(actual):
            return False
        return all(_subset_equal(e, a) for e, a in zip(expected, actual))
    return expected == actual


def _assert_only_fields_unchanged(after: dict, before: dict, *, ignore: set[str] = frozenset()) -> None:
    """`before` 里出现过的每个字段，在 `after` 里必须一字不差。

    整份文档逐字相等已经不成立（投影会补上 v3 字段、并按 id 排序），但
    「没被清单点到的字段一个都没变」仍然必须可验——比较范围收在**输入里
    出现过的字段**上，多出来的 v3 字段不参与。
    """
    list_keys = (
        "characters",
        "factions",
        "power_systems",
        "locations",
        "key_items",
        "mystery_registry",
        "relationships",
    )
    for key in list_keys:
        expected_items = before.get(key) or []
        if not expected_items:
            continue
        for expected in expected_items:
            entity_id = next(
                (value for k, value in expected.items() if k.endswith("_id") or k == "id"),
                None,
            )
            actual = _entity(after, key, str(entity_id))
            for field, value in expected.items():
                if f"{key}.{entity_id}.{field}" in ignore:
                    continue
                assert _subset_equal(value, actual.get(field)), (
                    f"{key}/{entity_id}/{field} 被改动了：{actual.get(field)!r}"
                )

    for field, value in (before.get("world") or {}).items():
        if f"world.{field}" in ignore:
            continue
        assert _subset_equal(value, (after.get("world") or {}).get(field)), (
            f"world.{field} 被改动了"
        )

    for key, value in before.items():
        if key in list_keys or key == "world":
            continue
        assert _subset_equal(value, after.get(key)), f"{key} 被改动了"



def _audit_reply(prompt: str) -> str:
    """只在文档里还留着病灶时报告警告——用来模拟「修好之后复审通过」。"""
    warnings = []
    if f'"tier_name": "{TIER_NAME}"' in prompt:
        warnings.append(WARNINGS[0])
    if "身材中等，面容清秀，右眼角有一道浅褐色细疤。" in prompt and "林晓" in prompt:
        # 主角与林晓外貌相同就报；改完之后林晓那句不再出现
        if prompt.count("身材中等，面容清秀，右眼角有一道浅褐色细疤。") > 1:
            warnings.append(WARNINGS[1])
    return json.dumps(
        {"passed": not warnings, "blocking_conflicts": [], "warnings": warnings},
        ensure_ascii=False,
    )


def _install_gateway(monkeypatch, fix_payload):
    """审计与修复共用同一个 model_gateway 单例，按 node 分流。"""
    calls: list[str] = []

    async def fake_chat_completion(*, node=None, messages=None, **kwargs):
        calls.append(node)
        if node == "document_audit":
            return SimpleNamespace(content=_audit_reply(messages[-1]["content"]))
        if node == "document_warning_fix":
            payload = fix_payload(messages) if callable(fix_payload) else fix_payload
            return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False))
        raise AssertionError(f"意外的 node: {node}")

    monkeypatch.setattr(fix_service.model_gateway, "chat_completion", fake_chat_completion)
    return calls


@pytest.fixture
async def bible_project(session_factory, project):
    project_id = str(project["project"]["id"])
    async with session_factory() as session:
        await doc_service.initialize_document_envelope(
            session, project_id, "bible", _bible()
        )
        await session.commit()
    return project_id


# ---------------------------------------------------------------------------
# 1. 路径下标
# ---------------------------------------------------------------------------


def test_path_supports_index_syntax():
    data = _bible()
    assert (
        doc_service.get_field_by_path(
            data, "power_systems.sys_01.tier_system[3].tier_name"
        )
        == TIER_NAME
    )
    assert (
        doc_service.get_field_by_path(data, "power_systems.sys_01.tiers_or_stages[3]")
        == TIER_NAME
    )
    assert doc_service.get_field_by_path(data, "power_systems.sys_01.tier_system[9]") is None


def test_set_path_supports_index_syntax():
    data = _bible()
    updated, ok = doc_service.set_field_by_path(
        data, "power_systems.sys_01.tier_system[3].tier_name", "归途者"
    )
    assert ok
    assert updated["power_systems"][0]["tier_system"][3]["tier_name"] == "归途者"

    updated, ok = doc_service.set_field_by_path(
        updated, "power_systems.sys_01.tiers_or_stages[3]", "归途者"
    )
    assert ok
    assert updated["power_systems"][0]["tiers_or_stages"][3] == "归途者"

    _, ok = doc_service.set_field_by_path(data, "power_systems.sys_01.tier_system[9].tier_name", "X")
    assert ok is False


# ---------------------------------------------------------------------------
# 2. 主路径：只改警告字段 + 镜像同步 + 复审通过
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fix_applies_warning_and_syncs_the_tier_mirror(
    session_factory, bible_project, monkeypatch
):
    _install_gateway(
        monkeypatch,
        {
            "edits": [
                {
                    "field_path": "power_systems.sys_01.tier_system[3].tier_name",
                    "kind": "fix",
                    "new_value": NEW_TIER_NAME,
                    "reason": "层级改名，避开反派身份",
                },
                {
                    "field_path": "characters.char_recurring_01.appearance",
                    "kind": "fix",
                    "new_value": NEW_APPEARANCE,
                    "reason": "与主角外貌区分开",
                },
            ]
        },
    )

    async with session_factory() as session:
        envelope, result = await fix_service.fix_audit_warnings(
            session, bible_project, "bible", WarningFixRequest(expected_working_version=1)
        )
        await session.commit()

        assert envelope.data["power_systems"][0]["tier_system"][3]["tier_name"] == NEW_TIER_NAME
        # 镜像字段由引擎自动同步，不是靠模型记得
        assert envelope.data["power_systems"][0]["tiers_or_stages"][3] == NEW_TIER_NAME
        assert (
            _entity(envelope.data, "characters", "char_recurring_01")["appearance"]
            == NEW_APPEARANCE
        )

        assert len(result.applied) == 3
        kinds = {(e.field_path, e.kind, e.auto) for e in result.applied}
        assert (
            "power_systems.sys_01.tiers_or_stages[3]",
            "cascade",
            True,
        ) in kinds
        assert result.warnings_after == [], "改完复审应当不再报同样的警告"
        assert result.unresolved == []


@pytest.mark.asyncio
async def test_fix_leaves_everything_else_byte_identical(
    session_factory, bible_project, monkeypatch
):
    """没被清单点到的字段必须逐字不变——这是代码保证，不是提示词保证。"""
    _install_gateway(
        monkeypatch,
        {
            "edits": [
                {
                    "field_path": "characters.char_recurring_01.appearance",
                    "kind": "fix",
                    "new_value": NEW_APPEARANCE,
                    "reason": "区分外貌",
                }
            ]
        },
    )

    async with session_factory() as session:
        envelope, _result = await fix_service.fix_audit_warnings(
            session, bible_project, "bible", WarningFixRequest(expected_working_version=1)
        )
        await session.commit()

    before = _bible()
    after = envelope.data
    _assert_only_fields_unchanged(
        after, before, ignore={"characters.char_recurring_01.appearance"}
    )
    assert _entity(after, "characters", "char_recurring_01")["appearance"] == NEW_APPEARANCE


# ---------------------------------------------------------------------------
# 3. 越界修改一律拒绝
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fix_rejects_edits_outside_the_warning_list(
    session_factory, bible_project, monkeypatch
):
    _install_gateway(
        monkeypatch,
        {
            "edits": [
                {
                    "field_path": "world.world_rules[0].description",
                    "kind": "fix",
                    "new_value": "重写过的世界规则。",
                    "reason": "顺手润色",
                }
            ]
        },
    )

    async with session_factory() as session:
        envelope, result = await fix_service.fix_audit_warnings(
            session, bible_project, "bible", WarningFixRequest(expected_working_version=1)
        )
        await session.commit()

    assert result.applied == []
    assert envelope.data["world"]["world_rules"][0]["description"] == _bible()["world"][
        "world_rules"
    ][0]["description"]
    assert any("不在本次问题清单里" in s.reason for s in result.skipped)


@pytest.mark.asyncio
async def test_fix_refuses_user_input_fields(session_factory, bible_project, monkeypatch):
    async with session_factory() as session:
        env = await doc_service.get_working_envelope(session, bible_project, "bible")
        env.field_sources["power_systems.sys_01.tier_system[3].tier_name"] = "user_input"
        await doc_service.save_envelope(session, env)
        await session.commit()

    _install_gateway(
        monkeypatch,
        {
            "edits": [
                {
                    "field_path": "power_systems.sys_01.tier_system[3].tier_name",
                    "kind": "fix",
                    "new_value": NEW_TIER_NAME,
                    "reason": "改名",
                }
            ]
        },
    )

    async with session_factory() as session:
        envelope, result = await fix_service.fix_audit_warnings(
            session, bible_project, "bible", WarningFixRequest(expected_working_version=1)
        )
        await session.commit()

    assert result.applied == []
    assert envelope.data["power_systems"][0]["tier_system"][3]["tier_name"] == TIER_NAME
    # 文案里不再出现 `user_input` 这个内部术语：作者看到的是「属于作者原文事实」。
    assert any("作者原文事实" in s.reason for s in result.skipped)


# ---------------------------------------------------------------------------
# 4. 级联：同实体才改，跨实体只报告
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cross_entity_cascade_is_reported_not_applied(
    session_factory, bible_project, monkeypatch
):
    """反派墨渊的身份也叫「回廊之主」——层级改名不能顺手把反派也改了。"""
    _install_gateway(
        monkeypatch,
        {
            "edits": [
                {
                    "field_path": "power_systems.sys_01.tier_system[3].tier_name",
                    "kind": "fix",
                    "new_value": NEW_TIER_NAME,
                    "reason": "改名",
                },
                {
                    "field_path": "characters.char_antagonist_01.public_identity",
                    "kind": "cascade",
                    "because": "power_systems.sys_01.tier_system[3].tier_name",
                    "new_value": f"异世界的恐怖事件核心，{NEW_TIER_NAME}，是恐怖事件体系的驱动者。",
                    "reason": "同步旧名",
                },
            ]
        },
    )

    async with session_factory() as session:
        envelope, result = await fix_service.fix_audit_warnings(
            session, bible_project, "bible", WarningFixRequest(expected_working_version=1)
        )
        await session.commit()

    # 反派身份原样保留
    assert (
        _entity(envelope.data, "characters", "char_antagonist_01")["public_identity"]
        == _entity(_bible(), "characters", "char_antagonist_01")["public_identity"]
    )
    assert any("跨实体" in s.reason for s in result.skipped)
    # 但旧名仍在别处出现这件事必须被说出来
    reported = {r.field_path for r in result.remaining_references}
    assert "characters.char_antagonist_01.public_identity" in reported


def test_cascade_cannot_rewrite_other_text():
    """级联只允许替换旧名，不许借机改写别处的文字。"""
    data = _bible()
    data["power_systems"][0]["tier_system"][3]["description"] = f"成为{TIER_NAME}，掌握穿越真相。"
    warning = fix_service.AuditIssue(
        field_paths=["power_systems.sys_01.tier_system[3].tier_name"], issue="重名"
    )
    _new_data, applied, skipped, _ = fix_service._apply_edits(        data,
        "bible",
        [
            {
                "field_path": "power_systems.sys_01.tier_system[3].tier_name",
                "kind": "fix",
                "new_value": NEW_TIER_NAME,
                "reason": "改名",
            },
            {
                "field_path": "power_systems.sys_01.tier_system[3].description",
                "kind": "cascade",
                "because": "power_systems.sys_01.tier_system[3].tier_name",
                "new_value": "顺便把这层境界的设定也重写了。",
                "reason": "润色",
            },
        ],
        [],
        [warning],
        [],
    )
    assert _new_data["power_systems"][0]["tier_system"][3]["description"] == (
        f"成为{TIER_NAME}，掌握穿越真相。"
    ), "级联改写被拒绝了，描述必须原样"
    assert any("只允许替换旧名" in s.reason for s in skipped), skipped


def test_cascade_token_substitution_is_accepted():
    """真的只是把旧名换掉时，级联应当被采纳。"""
    data = _bible()
    data["power_systems"][0]["tier_system"][3]["description"] = f"成为{TIER_NAME}，掌握穿越真相。"
    warning = fix_service.AuditIssue(
        field_paths=["power_systems.sys_01.tier_system[3].tier_name"], issue="重名"
    )
    new_data, applied, skipped, _ = fix_service._apply_edits(
        data,
        "bible",
        [
            {
                "field_path": "power_systems.sys_01.tier_system[3].tier_name",
                "kind": "fix",
                "new_value": NEW_TIER_NAME,
                "reason": "改名",
            },
            {
                "field_path": "power_systems.sys_01.tier_system[3].description",
                "kind": "cascade",
                "because": "power_systems.sys_01.tier_system[3].tier_name",
                "new_value": f"成为{NEW_TIER_NAME}，掌握穿越真相。",
                "reason": "同步旧名",
            },
        ],
        [],
        [warning],
        [],
    )
    assert new_data["power_systems"][0]["tier_system"][3]["description"] == (
        f"成为{NEW_TIER_NAME}，掌握穿越真相。"
    )
    assert skipped == []


# ---------------------------------------------------------------------------
# 5. 改不动 / 没警告
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fix_keeps_document_when_nothing_can_be_applied(
    session_factory, bible_project, monkeypatch
):
    _install_gateway(monkeypatch, {"edits": [], "skipped": []})

    async with session_factory() as session:
        envelope, result = await fix_service.fix_audit_warnings(
            session, bible_project, "bible", WarningFixRequest(expected_working_version=1)
        )
        await session.commit()

    assert result.applied == []
    _assert_only_fields_unchanged(envelope.data, _bible())
    assert envelope.version == 1, "没有任何改动就不该 fork 新版本"
    assert "保持原样" in result.note


@pytest.mark.asyncio
async def test_no_warnings_means_no_fix_call(session_factory, project, monkeypatch):
    project_id = str(project["project"]["id"])
    clean = _bible()
    clean["power_systems"][0]["tier_system"][3]["tier_name"] = NEW_TIER_NAME
    clean["power_systems"][0]["tiers_or_stages"][3] = NEW_TIER_NAME
    clean["characters"][1]["appearance"] = NEW_APPEARANCE
    async with session_factory() as session:
        await doc_service.initialize_document_envelope(session, project_id, "bible", clean)
        await session.commit()

    calls = _install_gateway(monkeypatch, {"edits": []})
    async with session_factory() as session:
        _envelope, result = await fix_service.fix_audit_warnings(
            session, project_id, "bible", WarningFixRequest(expected_working_version=1)
        )
        await session.commit()

    assert result.applied == []
    assert "document_warning_fix" not in calls, "没有警告时不该白花一次模型调用"
    assert "无需修复" in result.note


@pytest.mark.asyncio
async def test_version_conflict_is_rejected(session_factory, bible_project, monkeypatch):
    from app.core.errors import Conflict

    _install_gateway(monkeypatch, {"edits": []})
    async with session_factory() as session:
        with pytest.raises(Conflict):
            await fix_service.fix_audit_warnings(
                session,
                bible_project,
                "bible",
                WarningFixRequest(expected_working_version=99),
            )


# ---------------------------------------------------------------------------
# 6. HTTP 端点
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_endpoint_returns_pointer_envelope_and_fix(
    session_factory, bible_project, monkeypatch
):
    _install_gateway(
        monkeypatch,
        {
            "edits": [
                {
                    "field_path": "power_systems.sys_01.tier_system[3].tier_name",
                    "kind": "fix",
                    "new_value": NEW_TIER_NAME,
                    "reason": "改名",
                }
            ]
        },
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            f"/api/projects/{bible_project}/docs/bible/warnings/fix",
            json={"expected_working_version": 1},
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["pointer"]["working_version"] == 1
    assert body["envelope"]["data"]["power_systems"][0]["tier_system"][3]["tier_name"] == NEW_TIER_NAME
    assert len(body["fix"]["applied"]) == 2
    # 这一轮只改了层级名，外貌那条警告本来就还在：复审应当「少一条」而不是「全清」。
    assert [
        warning["field_paths"][0] for warning in body["fix"]["audit"]["warnings"]
    ] == ["characters.char_recurring_01.appearance"]


# ---------------------------------------------------------------------------
# 7. 审计给的路径写法不止一种
# ---------------------------------------------------------------------------


def test_path_supports_bracket_id_index_and_wildcard():
    data = _bible()
    assert doc_service.expand_field_paths(
        data, "characters[char_recurring_01].appearance"
    ) == ["characters.char_recurring_01.appearance"]
    assert doc_service.expand_field_paths(data, "characters[1].appearance") == [
        "characters.char_recurring_01.appearance"
    ]
    assert doc_service.expand_field_paths(data, "characters.*.appearance") == [
        "characters.char_protagonist.appearance",
        "characters.char_recurring_01.appearance",
        "characters.char_antagonist_01.appearance",
    ]
    assert doc_service.expand_field_paths(data, "characters.nope.appearance") == []


def test_two_paths_joined_by_slash_become_two_targets():
    """审计偶尔把两处问题拼成一条路径，整条定位不到，拆开后两处都有效。"""
    data = _bible()
    warning = fix_service.AuditIssue(
        field_paths=[
            "characters.char_protagonist.appearance",
            "characters.char_recurring_01.appearance",
        ],
        issue="两人外貌完全相同",
    )
    assert fix_service._target_paths(data, warning) == [
        "characters.char_protagonist.appearance",
        "characters.char_recurring_01.appearance",
    ]


def test_coarse_array_warning_is_narrowed_to_the_named_element():
    """警告写在整条 tier_system 上、问题却是「第四层叫回廊之主」。

    不收窄的话模型会把四层全部重写一遍——实测里它连 tier_level 都丢了。
    """
    data = _bible()
    warning = fix_service.AuditIssue(
        field_paths=["power_systems.sys_01.tier_system"],
        issue=f"第四层级命名为「{TIER_NAME}」，与反派墨渊的身份重名",
    )
    assert fix_service._target_paths(data, warning) == [
        "power_systems.sys_01.tier_system[3].tier_name"
    ]


def test_shape_guard_blocks_key_removal():
    data = _bible()
    warning = fix_service.AuditIssue(
        field_paths=["power_systems.sys_01.tier_system"],
        issue="四层写得有点乱",
    )
    rewritten = [
        {"tier_name": "初醒者"},
        {"tier_name": "破解者"},
        {"tier_name": "规则掌控者"},
        {"tier_name": "归途者"},
    ]
    new_data, applied, skipped, _ = fix_service._apply_edits(
        data,
        "bible",
        [
            {
                "field_path": "power_systems.sys_01.tier_system",
                "kind": "fix",
                "new_value": rewritten,
                "reason": "整体重写",
            }
        ],
        [],
        [warning],
        [],
    )
    assert applied == []
    assert new_data["power_systems"][0]["tier_system"][0]["tier_name"] == "初醒者"
    assert any("增删了键" in s.reason for s in skipped)


def test_tier_system_array_fix_rebuilds_the_stage_mirror():
    """改整条 tier_system 时，tiers_or_stages 必须跟着重建，否则两处对不上。"""
    data = _bible()
    warning = fix_service.AuditIssue(
        field_paths=["power_systems.sys_01.tier_system"],
        issue="四层名字需要统一",
    )
    new_tiers = [
        {"tier_name": "初醒者", "description": "刚穿越。"},
        {"tier_name": "破解者", "description": "掌握基础规则。"},
        {"tier_name": "规则掌控者", "description": "掌握核心规则。"},
        {"tier_name": "归途者", "description": "掌握穿越真相。"},
    ]
    new_data, applied, skipped, _ = fix_service._apply_edits(
        data,
        "bible",
        [
            {
                "field_path": "power_systems.sys_01.tier_system",
                "kind": "fix",
                "new_value": new_tiers,
                "reason": "统一命名",
            }
        ],
        [],
        [warning],
        [],
    )
    assert new_data["power_systems"][0]["tiers_or_stages"][3] == "归途者"
    assert any(e.auto and e.field_path.endswith("tiers_or_stages") for e in applied)


# ---------------------------------------------------------------------------
# 5. 硬冲突也能一键修（原来是「只报告、不修」）
# ---------------------------------------------------------------------------

BLOCKING = {
    "field_paths": ["power_systems.sys_01.tier_system[3].tier_name"],
    "issue": f"第四层级名为「{TIER_NAME}」，与反派墨渊的公开身份完全一致，主配失去区分度。",
    "suggested_fix": f"保留反派墨渊的公开身份，把这一层级改名为「{NEW_TIER_NAME}」一类不撞名的称呼。",
}


def _install_gateway_with_blocking(monkeypatch, fix_payload):
    """审计只在文档仍带病灶时报硬冲突，修好之后复审自动通过。"""

    async def fake_chat_completion(*, node=None, messages=None, **kwargs):
        if node == "document_audit":
            prompt = messages[-1]["content"]
            blocking = [BLOCKING] if f'"tier_name": "{TIER_NAME}"' in prompt else []
            return SimpleNamespace(
                content=json.dumps(
                    {"passed": not blocking, "blocking_conflicts": blocking, "warnings": []},
                    ensure_ascii=False,
                )
            )
        if node == "document_warning_fix":
            payload = fix_payload(messages) if callable(fix_payload) else fix_payload
            return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False))
        raise AssertionError(f"意外的 node: {node}")

    monkeypatch.setattr(fix_service.model_gateway, "chat_completion", fake_chat_completion)


@pytest.mark.asyncio
async def test_fix_blocking_scope_repairs_hard_conflicts(
    session_factory, bible_project, monkeypatch
):
    _install_gateway_with_blocking(
        monkeypatch,
        {
            "edits": [
                {
                    "field_path": "power_systems.sys_01.tier_system[3].tier_name",
                    "kind": "fix",
                    "new_value": NEW_TIER_NAME,
                    "reason": "层级改名，避开反派身份",
                }
            ]
        },
    )

    async with session_factory() as session:
        envelope, result = await fix_service.fix_audit_warnings(
            session,
            bible_project,
            "bible",
            WarningFixRequest(expected_working_version=1, scope="blocking"),
        )
        await session.commit()

    assert result.scope == "blocking"
    assert envelope.data["power_systems"][0]["tier_system"][3]["tier_name"] == NEW_TIER_NAME
    assert envelope.data["power_systems"][0]["tiers_or_stages"][3] == NEW_TIER_NAME
    assert result.warnings_before and result.warnings_before[0].issue == BLOCKING["issue"]
    # 复审已经不再报硬冲突
    assert result.blocking_after == []
    assert result.note.startswith("已修正 1 个硬冲突字段")


@pytest.mark.asyncio
async def test_fix_blocking_scope_is_a_noop_when_nothing_blocks(
    session_factory, bible_project, monkeypatch
):
    """没有硬冲突时不该白调一次模型。"""
    _install_gateway_with_blocking(monkeypatch, {"edits": []})
    async with session_factory() as session:
        env = await doc_service.get_working_envelope(session, bible_project, "bible")
        env.data["power_systems"][0]["tier_system"][3]["tier_name"] = NEW_TIER_NAME
        env.data["power_systems"][0]["tiers_or_stages"][3] = NEW_TIER_NAME
        await doc_service.save_envelope(session, env)
        await session.commit()

    async with session_factory() as session:
        _envelope, result = await fix_service.fix_audit_warnings(
            session,
            bible_project,
            "bible",
            WarningFixRequest(expected_working_version=1, scope="blocking"),
        )

    assert result.applied == []
    assert "没有硬冲突" in result.note


# ---------------------------------------------------------------------------
# 6. 建议文本不能被当成值写进字段
# ---------------------------------------------------------------------------

def test_instruction_like_value_is_rejected():
    """审计把「怎么改」当「改成什么」返回时，一键修复必须拒收。"""
    data = _bible()
    warning = fix_service.AuditIssue(
        field_paths=["characters.char_recurring_01.appearance"],
        issue="林晓的外貌描述与主角沈一鸣几乎完全相同。",
        suggested_fix="保留主角的圆框眼镜与手册，把林晓改成短发、左眉疤与工装裤。",
    )
    _data, applied, skipped, _ = fix_service._apply_edits(
        data,
        "bible",
        [
            {
                "field_path": "characters.char_recurring_01.appearance",
                "kind": "fix",
                "new_value": "建议将林晓的外貌改为身材瘦小，与主角区分开",
                "reason": "照抄审计建议",
            }
        ],
        [],
        [warning],
        [],
    )
    assert applied == []
    assert any("修改说明" in s.reason for s in skipped)


@pytest.mark.asyncio
async def test_conflicts_fix_endpoint_returns_blocking_scope(
    session_factory, bible_project, monkeypatch
):
    """硬冲突有自己的入口，结果里的 scope 要如实标成 blocking——
    前端靠它把明细放进红块，而不是当成「警告修复」塞进黄块。"""
    _install_gateway_with_blocking(
        monkeypatch,
        {
            "edits": [
                {
                    "field_path": "power_systems.sys_01.tier_system[3].tier_name",
                    "kind": "fix",
                    "new_value": NEW_TIER_NAME,
                    "reason": "改名",
                }
            ]
        },
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            f"/api/projects/{bible_project}/docs/bible/conflicts/fix",
            json={"expected_working_version": 1},
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["fix"]["scope"] == "blocking"
    assert body["fix"]["blocking_after"] == []
    assert body["envelope"]["data"]["power_systems"][0]["tiers_or_stages"][3] == NEW_TIER_NAME


# ---------------------------------------------------------------------------
# 7. 「换汤不换药」的修改必须被拒（修了但等于没修）
# ---------------------------------------------------------------------------

#: 实测里模型交回来的原文（顾衡的外貌）。审计说它和反派雷同。
REAL_APPEARANCE = (
    "55岁，身材中等偏胖，穿着局内正式的灰色制服，领带总是打得端端正正。"
    "戴一副厚镜片的圆框眼镜，镜片上常有雾气模糊。"
    "手里总拿着一本厚厚的考核手册，翻页时会先看标题再看内容，袖口有明显的旧痕迹。"
)

#: 只把「袖口」那句挪到前面、删掉半句——字节变了，共享细节一个没动。
REORDERED_APPEARANCE = (
    "55岁，身材中等偏胖，穿着局内正式的灰色制服，领带总是打得端端正正，袖口有明显的旧痕迹。"
    "戴一副厚镜片的圆框眼镜，镜片上常有雾气模糊。"
    "手里总拿着一本厚厚的考核手册，翻页时会先看标题再看内容。"
)

#: 近义词替换：眼镜、手册、袖口、先看标题再看内容全在。
SYNONYM_APPEARANCE = (
    "55岁，身材中等偏胖，穿着局内正式的灰色制服，领带总是系得端端正正。"
    "架着一副厚镜片的圆框眼镜，镜片常被雾气蒙住。"
    "手里总拿着一本厚厚的考核手册，翻页时会先看标题再看内容，袖口有明显的旧痕迹。"
)

#: 真改写：把共享的眼镜/手册/袖口换成独有细节。
DIFFERENTIATED_APPEARANCE = (
    "55岁，身材中等偏胖，头顶已经全秃，只剩两鬓一圈灰白短发，走路时右肩比左肩低。"
    "不戴眼镜，左眼下方有一道旧烫伤。随身带着一只磨掉漆的搪瓷缸，说话前先敲两下缸沿。"
)


def _appearance_data(value: str) -> dict:
    return {
        "world": {"background": "异世界由一套隐藏的规则体系驱动。"},
        "characters": [
            {"character_id": "char_a", "name": "顾衡", "appearance": value},
        ],
    }


def _appearance_issue():
    return fix_service.AuditIssue(
        field_paths=["characters.char_a.appearance"],
        issue="主要配角与反派的外貌描述高度雷同（眼镜、雾气、手册、袖口旧痕迹）。",
    )


def test_cosmetic_reorder_is_rejected():
    """调换语序后字节不同，旧守卫（old == new）拦不住——但它什么都没修。"""
    _data, applied, skipped, feedback = fix_service._apply_edits(
        _appearance_data(REAL_APPEARANCE),
        "bible",
        [
            {
                "field_path": "characters.char_a.appearance",
                "kind": "fix",
                "new_value": REORDERED_APPEARANCE,
                "reason": "保留原貌，作为基准，后续修改反派以区分",
            }
        ],
        [],
        [_appearance_issue()],
        [],
    )
    assert applied == []
    assert any("调换了语序" in s.reason for s in skipped)
    # 拒绝理由要回灌给模型，否则重试还是照着原样再来一遍
    assert any("调换了语序" in f for f in feedback)


def test_cosmetic_synonym_swap_is_rejected():
    _data, applied, skipped, _feedback = fix_service._apply_edits(
        _appearance_data(REAL_APPEARANCE),
        "bible",
        [
            {
                "field_path": "characters.char_a.appearance",
                "kind": "fix",
                "new_value": SYNONYM_APPEARANCE,
                "reason": "优化表述",
            }
        ],
        [],
        [_appearance_issue()],
        [],
    )
    assert applied == []
    assert any("换了说法" in s.reason for s in skipped)


def test_real_rewrite_is_accepted():
    """守卫不能把真正的改写也拦掉——那是这个功能的全部意义。"""
    data, applied, skipped, _feedback = fix_service._apply_edits(
        _appearance_data(REAL_APPEARANCE),
        "bible",
        [
            {
                "field_path": "characters.char_a.appearance",
                "kind": "fix",
                "new_value": DIFFERENTIATED_APPEARANCE,
                "reason": "去掉眼镜与手册，改为秃顶与烫伤疤",
            }
        ],
        [],
        [_appearance_issue()],
        [],
    )
    assert len(applied) == 1
    assert skipped == []
    assert data["characters"][0]["appearance"] == DIFFERENTIATED_APPEARANCE


def test_short_field_rename_is_not_treated_as_cosmetic():
    """`tier_name` 这类短字段本来就是一词对换，不能按「换汤不换药」拦。"""
    from app.services.audit_heuristics import cosmetic_edit_reason

    assert cosmetic_edit_reason("回廊之主", "归途者") is None
    assert cosmetic_edit_reason("初醒者", "初醒者·残") is None


@pytest.mark.asyncio
async def test_model_echoing_the_current_value_changes_nothing(
    session_factory, bible_project, monkeypatch
):
    """复刻线上那次「硬冲突修完基本没变」。

    审计说顾衡与反派外貌雷同，模型把「当前值」原样交回来（理由写「保留原貌，
    作为基准，后续修改反派以区分」）。引擎必须一条都不写，并且如实告诉作者
    「文档保持原样」——而不是假装修好了。
    """
    import re

    path = "characters.char_recurring_01.appearance"
    async with session_factory() as session:
        env = await doc_service.get_working_envelope(session, bible_project, "bible")
        env.data, ok = doc_service.set_field_by_path(env.data, path, REAL_APPEARANCE)
        assert ok
        await doc_service.save_envelope(session, env)
        await session.commit()

    blocking = {
        "field_paths": [path],
        "issue": "林晓的外貌与反派高度雷同（眼镜、雾气、手册、袖口旧痕迹全同）。",
        "suggested_fix": None,
    }

    async def fake_chat_completion(*, node=None, messages=None, **kwargs):
        if node == "document_audit":
            found = [blocking] if "厚镜片的圆框眼镜" in messages[-1]["content"] else []
            return SimpleNamespace(
                content=json.dumps(
                    {"passed": not found, "blocking_conflicts": found, "warnings": []},
                    ensure_ascii=False,
                )
            )
        if node == "document_warning_fix":
            # 完全照抄「当前值」，复刻线上模型的行为。
            # 单字段问题是「要改的字段：X」+「当前值：…」两行，
            # 多字段问题是「- X 当前值：…」一行，两种都要认。
            prompt = messages[1]["content"]
            edits = []
            pending = None
            for line in prompt.splitlines():
                text = line.strip()
                multi = re.match(r'^-\s+(\S+) 当前值：(".*")$', text)
                if multi:
                    pending, raw = multi.group(1), multi.group(2)
                else:
                    single = re.match(r'^要改的字段：(\S+)$', text)
                    if single:
                        pending = single.group(1)
                        continue
                    value_line = re.match(r'^当前值：(".*")$', text)
                    if not (value_line and pending):
                        continue
                    raw = value_line.group(1)
                try:
                    value = json.loads(raw)
                except Exception:
                    pending = None
                    continue
                edits.append(
                    {
                        "field_path": pending,
                        "kind": "fix",
                        "new_value": value,
                        "reason": "保留原貌，作为基准，后续修改反派以区分",
                    }
                )
                pending = None
            return SimpleNamespace(
                content=json.dumps({"edits": edits, "skipped": []}, ensure_ascii=False)
            )
        raise AssertionError(f"意外的 node: {node}")

    monkeypatch.setattr(fix_service.model_gateway, "chat_completion", fake_chat_completion)

    async with session_factory() as session:
        envelope, result = await fix_service.fix_audit_warnings(
            session,
            bible_project,
            "bible",
            WarningFixRequest(expected_working_version=1, scope="blocking"),
        )
        await session.commit()

    # 一条都没写
    assert result.applied == []
    assert (
        doc_service.get_field_by_path(envelope.data, path) == REAL_APPEARANCE
    )
    # 提示必须如实：不能让作者以为修好了
    assert "文档保持原样" in result.note
    # 而且要说清楚为什么——「与当前值相同」是作者唯一能看到的线索
    assert any("与当前值相同" in s.reason for s in result.skipped)
