"""旧形状文档 -> 实体表的字段映射。

2026-12-03 的实际故障：`POST /docs/bible/audit` 500，
`value too long for type character varying(64)`，参数里 `faction_type` 收到的是
整段 doctrine。原因是 `_LEGACY_FIELD_MAP["factions"]` 里

    "faction_type": "faction_type",
    "nature": "faction_type",      # ← 后来者覆盖前者

而 `nature` 在投影里是「势力性质的一句话」（`to_legacy_dict`：`f.doctrine`），
不是类型。审计写回时这句话被塞进 varchar(64)，整条请求就炸了。

同一个函数还有第二个 bug：`limitations` 一律 `[str(value)]`，数组会被包成
「一个装着数组 repr 的字符串」，落库后读出来是 `["['资源匮乏…', '规模小…']"]`。
"""

from __future__ import annotations

import pytest

from app.services import bible_store

_LONG_DOCTRINE = (
    "以最低限度的生存保障换取存活者的归属感：不追求统一的末世秩序，"
    "只求在资源匮乏的废墟中为成员提供食物、药品、信息与一张可落脚的位置。"
)


def _faction_doc(**overrides) -> dict:
    return {
        "faction_id": "fac_01",
        "name": "存活者联盟",
        "faction_type": "组织",
        "nature": _LONG_DOCTRINE,
        "doctrine": _LONG_DOCTRINE,
        "purpose": "为末世中的存活者提供生存资源与安全保障",
        "limitations": [
            "资源匮乏，无法提供大规模的生存保障",
            "规模小，无法与观测体系形成正面对抗",
        ],
        **overrides,
    }


def _patches(faction: dict) -> dict:
    return bible_store._patches_from_legacy({"factions": [faction]})["factions"][0]


def test_nature_maps_to_doctrine_not_faction_type():
    """`nature` 是一句话，属于 doctrine；类型字段不能被它覆盖。"""
    patch = _patches(_faction_doc())

    assert patch["faction_type"] == "组织"
    assert patch["doctrine"] == _LONG_DOCTRINE
    assert len(patch["faction_type"]) <= 64


def test_nature_still_fills_doctrine_when_doc_has_none():
    """老文档只有 `nature` 时，它仍要作为 doctrine 落库——不能丢。"""
    doc = _faction_doc()
    doc.pop("doctrine")

    patch = _patches(doc)

    assert patch["doctrine"] == _LONG_DOCTRINE
    assert patch["faction_type"] == "组织"


def test_limitations_list_is_not_double_encoded():
    """数组要保持数组，不能被 `str()` 成「一个装着 repr 的字符串」。"""
    patch = _patches(_faction_doc())

    assert patch["limitations"] == [
        "资源匮乏，无法提供大规模的生存保障",
        "规模小，无法与观测体系形成正面对抗",
    ]
    assert all(isinstance(item, str) for item in patch["limitations"])
    assert not any(item.startswith("[") for item in patch["limitations"])


def test_string_limitations_is_wrapped():
    """rules 的 `absolute_limits` 是「；」拼起来的字符串，要包成单元素数组。"""
    patches = bible_store._patches_from_legacy(
        {"rules": [{"rule_id": "rule_1", "name": "守恒", "absolute_limits": "不能凭空造物"}]}
    )["rules"]

    assert patches[0]["limitations"] == ["不能凭空造物"]


@pytest.mark.asyncio
async def test_overlong_short_field_is_clipped_instead_of_500(project, session_factory):
    """模型把一句话塞进类型字段时，只截断，不让整条写库失败。

    `faction_type` / `location_type` / `age` / `gender` 都没有枚举约束，
    没有这层兜底，一次审计就变成 500——作者看不出是哪个字段写长了。

    走 `apply_legacy_document`（审计写回、作者编辑保存都到这里）：它按字段打补丁，
    不像整份重建那样会先做枚举归一，所以超长值会原样到达 SQL。
    """
    project_id = project["project"]["id"]
    long_type = "组" * 300

    async with session_factory() as session:
        aggregate = await bible_store.write_legacy_document(
            session,
            project_id,
            {"factions": [{"faction_id": "fac_01", "name": "存活者联盟", "purpose": "活下去"}]},
            source="test",
        )
        await session.commit()

        await bible_store.apply_legacy_document(
            session,
            project_id,
            {"factions": [{"faction_id": "fac_01", "name": "存活者联盟", "faction_type": long_type}]},
            version=aggregate.version,
        )
        await session.commit()

        rows = await bible_store.get_bible(session, project_id, aggregate.version)
        faction = rows.module("factions")[0] if rows else None
        assert faction is not None
        assert len(faction.faction_type) == 64
        assert faction.faction_type == long_type[:64]


@pytest.mark.asyncio
async def test_audit_write_back_survives_legacy_faction_document(project, session_factory):
    """审计最后会把信封写回实体表（`save_envelope` -> `apply_legacy_document`）。

    这条复现原始故障：文档里 `nature` 是一整段话，写回时被当成 `faction_type`。
    """
    project_id = project["project"]["id"]
    async with session_factory() as session:
        aggregate = await bible_store.write_legacy_document(
            session,
            project_id,
            {"factions": [_faction_doc()]},
            source="test",
        )
        await session.commit()

        envelope = await bible_store.envelope_version(session, project_id, aggregate.version)
        assert envelope is not None
        envelope.data = {**envelope.data, "factions": [_faction_doc()]}

        saved = await bible_store.save_envelope(session, envelope)
        await session.commit()

        assert saved is not None
        factions = await bible_store.get_bible(session, project_id, aggregate.version)
        assert factions is not None
        faction = factions.module("factions")[0]
        # 类型字段是类型，长句落在 doctrine 上
        assert faction.faction_type == "组织"
        assert faction.doctrine == _LONG_DOCTRINE
        assert faction.limitations == [
            "资源匮乏，无法提供大规模的生存保障",
            "规模小，无法与观测体系形成正面对抗",
        ]
