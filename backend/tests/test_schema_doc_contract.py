"""`docs/schema.sql` 与真库结构的契约测试。

文档把 `docs/schema.sql` 声明为「唯一事实源」，但它此前已经和真库双向漂移过：
20 张表缺列、1 张表整表缺失、2 个枚举类型缺失（v1.3.2 review 附录 A）。靠人工
核对不可持续——漂移一次，所有基于该文档的判断就都失效。

这里把「文档 DDL 的解析结果」和「迁移到 head 之后的 information_schema」做一次
硬比对：表、列、列类型、枚举类型与枚举值，任何一侧多出/缺少都直接失败。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from app.db.session import fetch_all

DOC_PATH = Path(__file__).resolve().parents[2] / "docs" / "schema.sql"

#: Alembic 自己的记账表，不属于业务模型，不要求在文档里出现。
IGNORED_TABLES = {"alembic_version"}

_COLUMN_CONSTRAINT = re.compile(
    r"\s+(?:NOT\s+NULL|NULL|DEFAULT|CHECK|REFERENCES|UNIQUE|PRIMARY|GENERATED|COLLATE)\b",
    re.IGNORECASE,
)
_NON_COLUMN = re.compile(r"(?:CONSTRAINT|PRIMARY|UNIQUE|FOREIGN|CHECK|EXCLUDE)\b", re.IGNORECASE)


def _strip_comments(sql: str) -> str:
    return re.sub(r"--[^\n]*", "", sql)


def _parse_doc_tables(sql: str) -> dict[str, dict[str, str]]:
    """{table: {column: raw_type_clause}} from the documented CREATE TABLE blocks."""
    tables: dict[str, dict[str, str]] = {}
    for match in re.finditer(
        r"CREATE TABLE\s+(?:IF NOT EXISTS\s+)?(\w+)\s*\(", sql, re.IGNORECASE
    ):
        name = match.group(1).lower()
        index, depth = match.end(), 1
        while depth:
            char = sql[index]
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            index += 1
        columns: dict[str, str] = {}
        for raw in sql[match.end() : index - 1].split("\n"):
            line = raw.strip().rstrip(",")
            if not line or _NON_COLUMN.match(line):
                continue
            parsed = re.match(r"(\w+)\s+(.+)", line)
            if parsed:
                columns[parsed.group(1).lower()] = parsed.group(2).strip()
        tables[name] = columns
    return tables


def _parse_doc_enums(sql: str) -> dict[str, set[str]]:
    enums: dict[str, set[str]] = {}
    for match in re.finditer(
        r"CREATE TYPE\s+(\w+)\s+AS\s+ENUM\s*\(([^)]*)\)", sql, re.IGNORECASE
    ):
        labels = {label.strip().strip("'") for label in match.group(2).split(",")}
        enums[match.group(1).lower()] = {label for label in labels if label}
    return enums


def _normalize_doc_type(raw: str) -> str:
    """`VARCHAR(200) NOT NULL DEFAULT 'x'` -> `varchar(200)`."""
    head = _COLUMN_CONSTRAINT.split(raw.strip())[0]
    head = re.sub(r"\s+", " ", head.strip().rstrip(",").lower())
    aliases = {
        "bigserial": "bigint",
        "serial": "integer",
        "timestamp with time zone": "timestamptz",
    }
    head = aliases.get(head, head)
    head = head.replace("varchar (", "varchar(").replace("numeric (", "numeric(")
    # pgvector 的维度存在 atttypmod 里，information_schema 只报 `vector`
    if head.startswith("vector("):
        return "vector"
    return head


def _live_type(row: dict[str, Any]) -> str:
    data_type = row["data_type"]
    if data_type == "ARRAY":
        return f"{row['udt_name'].lstrip('_')}[]"
    if data_type == "USER-DEFINED":
        return str(row["udt_name"])
    if data_type == "character varying":
        length = row["character_maximum_length"]
        return f"varchar({length})" if length else "varchar"
    if data_type == "timestamp with time zone":
        return "timestamptz"
    if data_type == "numeric":
        precision, scale = row["numeric_precision"], row["numeric_scale"]
        return f"numeric({precision},{scale})" if precision is not None else "numeric"
    return str(data_type)


async def _live_columns(session_factory) -> dict[str, dict[str, str]]:
    async with session_factory() as session:
        rows = await fetch_all(
            session,
            """
            SELECT table_name, column_name, data_type, udt_name,
                   character_maximum_length, numeric_precision, numeric_scale
            FROM information_schema.columns
            WHERE table_schema = 'public'
            """,
        )
    live: dict[str, dict[str, str]] = {}
    for row in rows:
        live.setdefault(str(row["table_name"]), {})[str(row["column_name"])] = _live_type(row)
    return live


async def _live_enums(session_factory) -> dict[str, set[str]]:
    async with session_factory() as session:
        rows = await fetch_all(
            session,
            """
            SELECT t.typname AS name, e.enumlabel AS label
            FROM pg_type t
            JOIN pg_enum e ON e.enumtypid = t.oid
            JOIN pg_namespace n ON n.oid = t.typnamespace
            WHERE n.nspname = 'public'
            """,
        )
    enums: dict[str, set[str]] = {}
    for row in rows:
        enums.setdefault(str(row["name"]), set()).add(str(row["label"]))
    return enums


@pytest.mark.asyncio
async def test_documented_ddl_matches_live_schema(session_factory):
    sql = _strip_comments(DOC_PATH.read_text(encoding="utf-8"))
    doc_tables = _parse_doc_tables(sql)
    # 解析器失效时必须响亮失败，否则下面的比对会「零差异」通过——正是 review
    # 指出的空断言陷阱。
    assert len(doc_tables) >= 40, f"schema.sql 解析异常，只认出 {len(doc_tables)} 张表"

    live = await _live_columns(session_factory)
    doc_names = set(doc_tables)
    live_names = set(live) - IGNORED_TABLES

    assert doc_names - live_names == set(), (
        "文档里有、真库里没有的表（文档过期）: " + ", ".join(sorted(doc_names - live_names))
    )
    assert live_names - doc_names == set(), (
        "真库里有、文档里没写的表（文档漏记）: " + ", ".join(sorted(live_names - doc_names))
    )

    problems: list[str] = []
    for table in sorted(doc_names & live_names):
        doc_columns, live_columns = doc_tables[table], live[table]
        for column in sorted(set(live_columns) - set(doc_columns)):
            problems.append(f"{table}.{column}: 真库有、文档没写（{live_columns[column]}）")
        for column in sorted(set(doc_columns) - set(live_columns)):
            problems.append(f"{table}.{column}: 文档有、真库没有")
        for column in sorted(set(doc_columns) & set(live_columns)):
            documented = _normalize_doc_type(doc_columns[column])
            if documented != live_columns[column]:
                problems.append(
                    f"{table}.{column}: 类型不一致 文档={documented} 真库={live_columns[column]}"
                )
    assert problems == [], "docs/schema.sql 与真库结构漂移:\n" + "\n".join(problems)


@pytest.mark.asyncio
async def test_documented_enums_match_live_enums(session_factory):
    sql = _strip_comments(DOC_PATH.read_text(encoding="utf-8"))
    doc_enums = _parse_doc_enums(sql)
    assert len(doc_enums) >= 20, f"schema.sql 枚举解析异常，只认出 {len(doc_enums)} 个类型"

    live = await _live_enums(session_factory)

    assert set(doc_enums) - set(live) == set(), (
        "文档里有、真库里没有的枚举类型: "
        + ", ".join(sorted(set(doc_enums) - set(live)))
    )
    assert set(live) - set(doc_enums) == set(), (
        "真库里有、文档里没写的枚举类型: "
        + ", ".join(sorted(set(live) - set(doc_enums)))
    )

    problems = [
        f"{name}: 文档={sorted(doc_enums[name])} 真库={sorted(live[name])}"
        for name in sorted(set(doc_enums) & set(live))
        if doc_enums[name] != live[name]
    ]
    assert problems == [], "枚举取值漂移:\n" + "\n".join(problems)
