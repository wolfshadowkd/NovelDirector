"""`docs/schema-v2.sql` 与真库结构的契约测试。

设计文档 v2.0 把 `schema-v2.sql` 声明为「数据结构的唯一事实源」，但这个文件曾经
既不能执行、也和真库双向漂移过（20 张表缺列、1 张表整表缺失、2 个枚举类型缺失；
v1.3.2 review 附录 A）。靠人工核对不可持续——漂移一次，所有基于该文档的判断就都失效。

这里的做法是硬比对：把文档 DDL 解析出来的结构，和迁移到 head 之后的
information_schema / pg_constraint 对齐。表、列、列类型、可空性、枚举取值、
唯一与外键约束，任何一侧多出或缺少都直接失败。

配套的离线验证（改完文档请手动跑一次）：
    createdb nd_doc_verify
    psql -v ON_ERROR_STOP=1 -d nd_doc_verify -f docs/schema-v2.sql
再和 head 库比一遍 information_schema —— 文档必须是一份能真正建出这套库的脚本，
而不只是一份「看起来像」的清单。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from app.db.session import fetch_all

DOC_PATH = Path(__file__).resolve().parents[2] / "docs" / "schema-v2.sql"

#: Alembic 自己的记账表，不属于业务模型，不要求在文档里出现。
IGNORED_TABLES = {"alembic_version"}

_COLUMN_CONSTRAINT = re.compile(
    r"\s+(?:NOT\s+NULL|NULL|DEFAULT|CHECK|REFERENCES|UNIQUE|PRIMARY|GENERATED|COLLATE)\b",
    re.IGNORECASE,
)
_NON_COLUMN = re.compile(r"(?:CONSTRAINT|PRIMARY|UNIQUE|FOREIGN|CHECK|EXCLUDE)\b", re.IGNORECASE)


def _strip_comments(sql: str) -> str:
    return re.sub(r"--[^\n]*", "", sql)


def _split_definitions(body: str) -> list[str]:
    """按「顶层逗号」切分 CREATE TABLE 的括号体。

    不能按行切：复合外键会换行写成
        CONSTRAINT fk_gate_results_chapter FOREIGN KEY (project_id, chapter_id)
            REFERENCES chapters (project_id, id) ON DELETE CASCADE
    第二行会被当成一个名为 `references` 的列，于是真库「少」了一列——这是实际发生过的
    假阳性（gate_results.references）。按括号深度切才认得出这是一个定义。
    """
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for char in body:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if char == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    tail = "".join(current)
    if tail.strip():
        parts.append(tail)
    return parts


def _table_blocks(sql: str) -> list[tuple[str, str]]:
    """[(表名, 括号体)]，按出现顺序。"""
    blocks: list[tuple[str, str]] = []
    for match in re.finditer(
        r"CREATE TABLE\s+(?:IF NOT EXISTS\s+)?(\w+)\s*\(", sql, re.IGNORECASE
    ):
        index, depth = match.end(), 1
        while depth:
            char = sql[index]
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            index += 1
        blocks.append((match.group(1).lower(), sql[match.end() : index - 1]))
    return blocks


def _parse_doc_tables(sql: str) -> dict[str, dict[str, str]]:
    """{table: {column: raw_type_clause}} from the documented CREATE TABLE blocks."""
    tables: dict[str, dict[str, str]] = {}
    for name, body in _table_blocks(sql):
        columns: dict[str, str] = {}
        for definition in _split_definitions(body):
            clause = re.sub(r"\s+", " ", definition).strip()
            if not clause or _NON_COLUMN.match(clause):
                continue
            parsed = re.match(r"(\w+)\s+(.+)", clause)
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


def _normalize_type(raw: str) -> str:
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


def _doc_nullable(raw: str) -> bool:
    """文档里的可空性：`NOT NULL`、`PRIMARY KEY`、`*SERIAL` 都是非空。"""
    return not re.search(
        r"\bNOT\s+NULL\b|\bPRIMARY\s+KEY\b|\b(?:BIG|SMALL)?SERIAL\b", raw, re.IGNORECASE
    )


def _normalize_definition(text: str) -> str:
    """把约束定义压成可比较的形状：去空白差异、统一大小写。

    真库来自 `pg_get_constraintdef`，文档来自手写 DDL，两者在空格和大小写上必然不同，
    只比语义。
    """
    text = re.sub(r"\s+", " ", text).strip().rstrip(";")
    text = re.sub(r"\s*\(\s*", "(", text)
    text = re.sub(r"\s*\)", ")", text)
    text = re.sub(r"\s*,\s*", ",", text)
    return text.upper()


def _doc_constraints(sql: str) -> set[tuple[str, str, str]]:
    """文档里的唯一 / 外键约束。主键不参与比对：文档用列级 `PRIMARY KEY` 写法。"""
    found: set[tuple[str, str, str]] = set()
    for table, body in _table_blocks(sql):
        for definition in _split_definitions(body):
            clause = re.sub(r"\s+", " ", definition).strip().rstrip(",")
            if not clause or _NON_COLUMN.match(clause):
                if re.match(r"UNIQUE\s*\(", clause, re.IGNORECASE):
                    found.add((table, "u", _normalize_definition(clause)))
                elif re.match(r"CONSTRAINT\s+\w+\s+FOREIGN KEY", clause, re.IGNORECASE):
                    body_only = re.sub(
                        r"^CONSTRAINT\s+\w+\s+", "", clause, flags=re.IGNORECASE
                    )
                    found.add((table, "f", _normalize_definition(body_only)))
                continue
            # 列级 UNIQUE（`email CITEXT NOT NULL UNIQUE`）也算一条唯一约束
            parsed = re.match(r"(\w+)\s+(.+)", clause)
            if not parsed:
                continue
            column, rest = parsed.group(1), parsed.group(2)
            if re.search(r"\bUNIQUE\b(?!\s*\()", rest, re.IGNORECASE):
                found.add((table, "u", f"UNIQUE({column.upper()})"))
            # 列级 REFERENCES（`project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE`）
            inline = re.search(
                r"REFERENCES\s+(\w+)\s*\(([^)]*)\)([^,]*)$", rest, re.IGNORECASE
            )
            if inline:
                found.add((
                    table,
                    "f",
                    _normalize_definition(
                        f"FOREIGN KEY ({column}) REFERENCES {inline.group(1)}"
                        f"({inline.group(2)}){inline.group(3)}"
                    ),
                ))
    # 后补的 ALTER TABLE ... ADD CONSTRAINT ... FOREIGN KEY
    for match in re.finditer(
        r"ALTER TABLE\s+(\w+)\s+ADD CONSTRAINT\s+\w+\s+(FOREIGN KEY[^;]*);",
        sql,
        re.IGNORECASE,
    ):
        found.add((match.group(1).lower(), "f", _normalize_definition(match.group(2))))
    return found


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


async def _live_columns(session_factory) -> dict[str, dict[str, tuple[str, bool]]]:
    async with session_factory() as session:
        rows = await fetch_all(
            session,
            """
            SELECT table_name, column_name, data_type, udt_name,
                   character_maximum_length, numeric_precision, numeric_scale,
                   is_nullable
            FROM information_schema.columns
            WHERE table_schema = 'public'
            """,
        )
    live: dict[str, dict[str, tuple[str, bool]]] = {}
    for row in rows:
        live.setdefault(str(row["table_name"]), {})[str(row["column_name"])] = (
            _live_type(row),
            str(row["is_nullable"]).upper() == "YES",
        )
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


async def _live_constraints(session_factory) -> set[tuple[str, str, str]]:
    async with session_factory() as session:
        rows = await fetch_all(
            session,
            """
            SELECT c.relname AS table_name,
                   con.contype::text AS kind,
                   pg_get_constraintdef(con.oid) AS definition
            FROM pg_constraint con
            JOIN pg_class c ON c.oid = con.conrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND con.contype IN ('f', 'u')
            """,
        )
    return {
        (str(row["table_name"]), str(row["kind"]), _normalize_definition(str(row["definition"])))
        for row in rows
        if str(row["table_name"]) not in IGNORED_TABLES
    }


@pytest.fixture(scope="module")
def doc_sql() -> str:
    assert DOC_PATH.exists(), f"契约基准缺失：{DOC_PATH}"
    return _strip_comments(DOC_PATH.read_text(encoding="utf-8"))


@pytest.mark.asyncio
async def test_documented_ddl_matches_live_schema(session_factory, doc_sql):
    doc_tables = _parse_doc_tables(doc_sql)
    # 解析器失效时必须响亮失败，否则下面的比对会「零差异」通过——正是 review
    # 指出的空断言陷阱。
    assert len(doc_tables) >= 50, f"schema-v2.sql 解析异常，只认出 {len(doc_tables)} 张表"

    live = await _live_columns(session_factory)
    doc_names = set(doc_tables)
    live_names = set(live) - IGNORED_TABLES

    assert doc_names - live_names == set(), (
        "文档里有、真库里没有的表（按文档建库会多出表）: "
        + ", ".join(sorted(doc_names - live_names))
    )
    assert live_names - doc_names == set(), (
        "真库里有、文档里没写的表（文档漏记）: " + ", ".join(sorted(live_names - doc_names))
    )

    problems: list[str] = []
    for table in sorted(doc_names & live_names):
        doc_columns, live_columns = doc_tables[table], live[table]
        for column in sorted(set(live_columns) - set(doc_columns)):
            problems.append(f"{table}.{column}: 真库有、文档没写")
        for column in sorted(set(doc_columns) - set(live_columns)):
            problems.append(f"{table}.{column}: 文档有、真库没有")
        for column in sorted(set(doc_columns) & set(live_columns)):
            live_type, live_nullable = live_columns[column]
            documented = _normalize_type(doc_columns[column])
            if documented != live_type:
                problems.append(
                    f"{table}.{column}: 类型不一致 文档={documented} 真库={live_type}"
                )
            if _doc_nullable(doc_columns[column]) != live_nullable:
                problems.append(
                    f"{table}.{column}: 可空性不一致 "
                    f"文档={'NULL' if _doc_nullable(doc_columns[column]) else 'NOT NULL'} "
                    f"真库={'NULL' if live_nullable else 'NOT NULL'}"
                )
    assert problems == [], "docs/schema-v2.sql 与真库结构漂移:\n" + "\n".join(problems)


@pytest.mark.asyncio
async def test_documented_enums_match_live_enums(session_factory, doc_sql):
    doc_enums = _parse_doc_enums(doc_sql)
    assert len(doc_enums) >= 20, f"schema-v2.sql 枚举解析异常，只认出 {len(doc_enums)} 个类型"

    live = await _live_enums(session_factory)

    assert set(doc_enums) - set(live) == set(), (
        "文档里有、真库里没有的枚举类型: " + ", ".join(sorted(set(doc_enums) - set(live)))
    )
    assert set(live) - set(doc_enums) == set(), (
        "真库里有、文档里没写的枚举类型: " + ", ".join(sorted(set(live) - set(doc_enums)))
    )

    problems = [
        f"{name}: 文档={sorted(doc_enums[name])} 真库={sorted(live[name])}"
        for name in sorted(set(doc_enums) & set(live))
        if doc_enums[name] != live[name]
    ]
    assert problems == [], "枚举取值漂移:\n" + "\n".join(problems)


@pytest.mark.asyncio
async def test_documented_constraints_match_live_constraints(session_factory, doc_sql):
    doc_constraints = _doc_constraints(doc_sql)
    assert len(doc_constraints) >= 100, (
        f"schema-v2.sql 约束解析异常，只认出 {len(doc_constraints)} 条"
    )

    live = await _live_constraints(session_factory)

    missing = sorted(doc_constraints - live)
    extra = sorted(live - doc_constraints)
    assert missing == [], "文档声明、真库没有的约束:\n" + "\n".join(
        f"  {t} [{k}] {d}" for t, k, d in missing
    )
    assert extra == [], "真库有、文档没写的约束:\n" + "\n".join(
        f"  {t} [{k}] {d}" for t, k, d in extra
    )
