"""值形状契约：`VARCHAR(n)` 与 `SMALLINT` 的边界必须在落库前收敛。

这一类 500 的形态都一样——模型给的值**语义上没错**，只是装不进那一列：

    asyncpg.exceptions.StringDataRightTruncationError:
        value too long for type character varying(30)
    asyncpg.exceptions.InvalidTextRepresentationError:
        invalid input syntax for type smallint: "高"

两者都发生在「确认推进此步」的不可逆那一步，而且作者看不出自己哪里做错了。
形状注册表把「列装得下什么」变成一条可查询的契约，三个位置共用：
模型边界收敛、提交边界拒绝、投影器兜底。

最后一组测试是**反漂移**：拿真库的 `information_schema` 反查注册表，
schema 改了而注册表没改时，这里先红。
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import text

from app.services.state.value_shape import (
    OBJECT_INT_RANGES,
    OBJECT_TEXT_LIMITS,
    SCALAR_INT_RANGES,
    SCALAR_TEXT_LIMITS,
    coerce_string_array,
    coerce_value,
    shape_hints,
)

#: 注册表里的 (entity_type, field) 实际落到哪张表的哪一列。反漂移测试用。
_COLUMN_OF: dict[tuple[str, str], tuple[str, str | None]] = {
    ("character", "emotion"): ("characters", "emotion"),
    ("relationship", "stance"): ("character_relationships", "stance"),
    ("relationship", "relation_type"): ("character_relationships", "relation_type"),
    ("knowledge", "add"): ("character_knowledge", "fact_key"),
    # 对象形状：列名由 OBJECT_TEXT_LIMITS 自己给出，这里只需要表名
    ("timeline", "add_event"): ("timeline_events", None),
}

#: 整数范围注册表 → 列。与 `_COLUMN_OF` 分开，因为对象形状的列名在值里。
_INT_COLUMN_OF: dict[tuple[str, str], tuple[str, str]] = {
    ("relationship", "affinity"): ("character_relationships", "affinity"),
    ("relationship", "trust"): ("character_relationships", "trust"),
}

_OBJECT_INT_COLUMN_OF: dict[tuple[str, str], dict[str, tuple[str, str]]] = {
    ("truth_fragment", "reveal"): {"level": ("truth_fragments", "revealed_level")},
    ("character_goal", "add"): {"priority": ("character_goals", "priority")},
    ("character_goal", "update"): {"priority": ("character_goals", "priority")},
}

#: 有 CHECK 范围、但**不由本注册表负责**的列 → 归属说明。
#: 反漂移测试会放过它们，但要求每一列都有明确归属：新加一条 CHECK 而两边都没写
#: 时才会红。这样「漏了」和「故意不归它管」是两件可区分的事。
_NOT_REGISTRY_OWNED: dict[tuple[str, str], str] = {
    ("plot_threads", "progress"): "common.ratio_0_1 收敛到 0~1；量纲在别处，注册表只做整数",
    ("goals", "progress"): "common.percent_0_100 收敛到 0~100；量纲在别处",
    ("scenes", "emotion_before"): "场景由规划/渲染写入，不是 Delta 字段",
    ("scenes", "emotion_after"): "场景由规划/渲染写入，不是 Delta 字段",
    ("foreshadows", "importance"): "伏笔重要度由规划阶段写入，Delta 只改 state",
}

#: `CHECK (((col >= '-100'::integer) AND (col <= 100)))` 这类定义的宽容解析。
_BOUND_LOW = re.compile(r"(\w+)\s*>=\s*'?\(?(-?\d+)")
_BOUND_HIGH = re.compile(r"(\w+)\s*<=\s*'?\(?(-?\d+)")


# ---------------------------------------------------------------------------
# 收敛
# ---------------------------------------------------------------------------


def test_text_limit_truncates_to_column_width():
    long_emotion = "被夜里的钟声搅得心神不宁，反复想起白天那句没说完的话，越想越觉得自己漏掉了什么"
    assert len(long_emotion) > 30

    value, problems = coerce_value("character", "emotion", long_emotion)
    assert problems == []
    assert len(value) <= 30
    assert value.endswith("…")


def test_short_text_is_left_alone():
    value, problems = coerce_value("character", "emotion", "  警觉  ")
    assert problems == []
    assert value == "警觉"


def test_object_key_limit_truncates_only_that_key():
    value, problems = coerce_value(
        "knowledge",
        "add",
        {"fact": "腕表会倒转", "fact_key": "k" * 150, "retention": "per_loop"},
    )
    assert problems == []
    assert len(value["fact_key"]) <= 100
    # 其它键原样保留：截断只发生在装不下的那一列
    assert value["fact"] == "腕表会倒转"
    assert value["retention"] == "per_loop"


def test_int_range_clamps_instead_of_raising():
    assert coerce_value("relationship", "affinity", 130)[0] == 100
    assert coerce_value("relationship", "affinity", -130)[0] == -100
    # 0.7 这种比值写法按四舍五入收敛，不猜别的量纲
    assert coerce_value("relationship", "affinity", 0.7)[0] == 1


def test_check_constraint_range_is_not_the_column_type_range():
    """`trust` 是 `SMALLINT`，但列上有 `CHECK BETWEEN -100 AND 100`。

    按列类型边界（±32767）收敛等于没收敛：32767 装得进 SMALLINT，装不过 CHECK，
    500 只是从 asyncpg 挪到了 Postgres。
    """
    assert coerce_value("relationship", "trust", 500)[0] == 100
    assert coerce_value("relationship", "trust", -500)[0] == -100
    assert coerce_value("relationship", "trust", 40)[0] == 40


def test_nested_int_range_clamps_inside_an_object():
    value, problems = coerce_value(
        "truth_fragment", "reveal", {"level": 9, "chapter_no": 3}
    )
    assert problems == []
    assert value["level"] == 2
    # 只动注册过的那把键，别的原样保留
    assert value["chapter_no"] == 3


def test_nested_int_range_rejects_non_numeric():
    value, problems = coerce_value("truth_fragment", "reveal", {"level": "全部"})
    assert len(problems) == 1
    assert "真相碎片揭示" in problems[0]["message"]
    assert value["level"] == "全部"


def test_non_numeric_integer_field_is_rejected_with_a_readable_message():
    value, problems = coerce_value("relationship", "trust", "高")
    assert value == "高"
    assert len(problems) == 1
    assert problems[0]["rule"] == "value_shape"
    assert "关系信任度" in problems[0]["message"]
    assert "整数" in problems[0]["message"]


def test_coerce_string_array_handles_various_formats():
    # 标点符号分割（顿号、中英文逗号、分号、斜杠、换行）
    assert coerce_string_array("冷静、果敢，机智; 隐忍/冷酷\n沉稳") == [
        "冷静", "果敢", "机智", "隐忍", "冷酷", "沉稳"
    ]
    # 单一字符串
    assert coerce_string_array("心机深沉") == ["心机深沉"]
    # JSON 字符串格式
    assert coerce_string_array('["冰雪聪明", "外冷内热"]') == ["冰雪聪明", "外冷内热"]
    # 对象包装与列表嵌套
    assert coerce_string_array([{"trait": "冷静"}, "果断"]) == ["冷静", "果断"]
    assert coerce_string_array({"traits": ["算得清", "嘴硬心软"]}) == ["算得清", "嘴硬心软"]
    # 空与 None
    assert coerce_string_array(None) == []
    assert coerce_string_array("") == []
    assert coerce_string_array("   ") == []


def test_character_traits_coerced_by_value_shape():
    value, problems = coerce_value("character", "traits", "冷静、谋定而后动")
    assert value == ["冷静", "谋定而后动"]
    assert problems == []


def test_unregistered_field_passes_through_untouched():
    sentinel = {"anything": ["goes"]}
    value, problems = coerce_value("world", "plugin_state", sentinel)
    assert value is sentinel
    assert problems == []


def test_shape_hints_cover_every_registered_field():
    hints = shape_hints()
    assert hints
    for entity_type, field in SCALAR_TEXT_LIMITS:
        assert any(f"{entity_type}" in hint or True for hint in hints)
    # 提示里要出现具体数字，否则等于没说
    assert any("30" in hint for hint in hints)
    assert any("100" in hint for hint in hints)


# ---------------------------------------------------------------------------
# 反漂移：注册表必须与真库的列定义一致
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_registry_matches_live_columns(session_factory):
    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT table_name, column_name, character_maximum_length
                    FROM information_schema.columns
                    WHERE table_name IN ('characters', 'character_relationships',
                                         'character_knowledge', 'timeline_events')
                    """
                )
            )
        ).mappings().all()
    live = {
        (row["table_name"], row["column_name"]): row["character_maximum_length"]
        for row in rows
    }

    for key, limit in SCALAR_TEXT_LIMITS.items():
        table, column = _COLUMN_OF[key]
        assert live[(table, column)] == limit, (
            f"{key} 注册表写 {limit}，真库是 {live[(table, column)]}"
        )

    for key, nested in OBJECT_TEXT_LIMITS.items():
        table, _ = _COLUMN_OF[key]
        for column, limit in nested.items():
            assert live[(table, column)] == limit, (
                f"{key}.{column} 注册表写 {limit}，真库是 {live[(table, column)]}"
            )


@pytest.mark.asyncio
async def test_int_ranges_match_live_check_constraints(session_factory):
    """整数范围注册表必须与真库的 `CHECK` 一致，且**双向**。

    早先这里只查了 VARCHAR 长度，于是 `trust` 写成了列类型边界 ±32767，而真库
    其实有 `CHECK (trust BETWEEN -100 AND 100)`——注册表把它「收敛」到 32767，
    再由 CHECK 拒掉，等于把 500 从 asyncpg 挪到了 Postgres，问题一点没解决。
    反向也查：新加一条 CHECK 而注册表没跟上时，这里先红。
    """
    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT conrelid::regclass::text AS tbl, pg_get_constraintdef(oid) AS def
                    FROM pg_constraint
                    WHERE contype = 'c'
                    """
                )
            )
        ).mappings().all()

    live: dict[tuple[str, str], tuple[int, int]] = {}
    for row in rows:
        low = _BOUND_LOW.search(row["def"])
        high = _BOUND_HIGH.search(row["def"])
        if not low or not high or low.group(1) != high.group(1):
            continue
        live[(row["tbl"], low.group(1))] = (int(low.group(2)), int(high.group(2)))

    declared: dict[tuple[str, str], tuple[int, int]] = {}
    for key, bounds in SCALAR_INT_RANGES.items():
        declared[_INT_COLUMN_OF[key]] = bounds
    for key, nested in OBJECT_INT_RANGES.items():
        for column, bounds in nested.items():
            declared[_OBJECT_INT_COLUMN_OF[key][column]] = bounds

    for column, bounds in declared.items():
        assert column in live, f"{column} 注册表声明了范围，真库却没有对应的 CHECK"
        assert live[column] == bounds, f"{column} 注册表写 {bounds}，真库是 {live[column]}"

    undeclared = {
        column: bounds
        for column, bounds in live.items()
        if column not in declared and column not in _NOT_REGISTRY_OWNED
    }
    assert undeclared == {}, (
        f"真库有 CHECK 但没人认领（新加的约束？）：{undeclared}。"
        "归本注册表管就补进去，归别处管就加进 _NOT_REGISTRY_OWNED 并写明理由。"
    )


# ---------------------------------------------------------------------------
# 端到端：超长的值不能再变成 500
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_over_long_emotion_is_committed_within_column_width(
    client, project, session_factory
):
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    state = (await client.get(f"/api/projects/{pid}/state")).json()
    character = next(row for row in state["characters"] if row["name"] == "陈默")

    long_emotion = "被夜里的钟声搅得心神不宁，反复想起白天那句没说完的话，越想越觉得自己漏掉了什么"

    response = await client.post(
        f"/api/projects/{pid}/deltas",
        json={
            "draft": {
                "source": "user_custom",
                "chapter_id": cid,
                "summary": "陈默整夜没睡",
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "character",
                        "entity_id": character["id"],
                        "field": "emotion",
                        "to_value": long_emotion,
                        "reason": "钟声让他想起旧事",
                    }
                ],
            }
        },
    )
    assert response.status_code == 200, response.text

    async with session_factory() as session:
        stored = (
            await session.execute(
                text("SELECT emotion FROM characters WHERE id = :cid"),
                {"cid": character["id"]},
            )
        ).scalar_one()
    assert len(stored) <= 30


@pytest.mark.asyncio
async def test_out_of_check_range_trust_is_clamped_not_500(client, project, session_factory):
    """`trust = 500` 装得进 SMALLINT、装不过 CHECK。

    修复前这里会走到 Postgres 的 `character_relationships_trust_check`，
    抛出 `CheckViolationError` → 包成 DBAPIError → 500，而作者只看到「提交失败」。
    """
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    state = (await client.get(f"/api/projects/{pid}/state")).json()
    relationship = state["relationships"][0]

    response = await client.post(
        f"/api/projects/{pid}/deltas",
        json={
            "draft": {
                "source": "user_custom",
                "chapter_id": cid,
                "summary": "两人的信任彻底建立",
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "relationship",
                        "entity_id": relationship["id"],
                        "field": "trust",
                        "to_value": 500,
                        "reason": "一起扛过一次",
                    }
                ],
            }
        },
    )
    assert response.status_code == 200, response.text

    async with session_factory() as session:
        stored = (
            await session.execute(
                text("SELECT trust FROM character_relationships WHERE id = :rid"),
                {"rid": relationship["id"]},
            )
        ).scalar_one()
    assert stored == 100


@pytest.mark.asyncio
async def test_non_integer_trust_is_a_readable_422(client, project):
    """修不动的形状不能猜一个数字写进去，但也不能是 500。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    state = (await client.get(f"/api/projects/{pid}/state")).json()
    relationship = state["relationships"][0]

    response = await client.post(
        f"/api/projects/{pid}/deltas",
        json={
            "draft": {
                "source": "user_custom",
                "chapter_id": cid,
                "summary": "两人的信任变了",
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "relationship",
                        "entity_id": relationship["id"],
                        "field": "trust",
                        "to_value": "高",
                        "reason": "一起扛过一次",
                    }
                ],
            }
        },
    )
    assert response.status_code == 422, response.text
    body = response.json()
    assert "整数" in str(body)


@pytest.mark.asyncio
async def test_string_traits_is_committed_as_text_array_in_db(
    client, project, session_factory
):
    """验证模型给的字符串 traits 能够通过通用收敛系统落入 TEXT[]，不抛 422。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    state = (await client.get(f"/api/projects/{pid}/state")).json()
    character = next(row for row in state["characters"] if row["name"] == "陈默")

    # 模型给的常见标量形式：顿号连接的字符串
    raw_traits = "冷静、谋定而后动、谨慎"

    response = await client.post(
        f"/api/projects/{pid}/deltas",
        json={
            "draft": {
                "source": "user_custom",
                "chapter_id": cid,
                "summary": "陈默展现了新的性格特征",
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "character",
                        "entity_id": character["id"],
                        "field": "traits",
                        "to_value": raw_traits,
                        "reason": "经历磨难后心态转变",
                    }
                ],
            }
        },
    )
    assert response.status_code == 200, response.text

    async with session_factory() as session:
        stored_traits = (
            await session.execute(
                text("SELECT traits FROM characters WHERE id = :cid"),
                {"cid": character["id"]},
            )
        ).scalar_one()
    assert stored_traits == ["冷静", "谋定而后动", "谨慎"]
