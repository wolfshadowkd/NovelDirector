from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import SessionTransactionOrigin


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def count_words(text_value: str | None) -> int:
    """Character count of prose, ignoring whitespace.

    Every caller must use this: mixing `len(text)` with "strip whitespace then
    len" made the same chapter report two different word counts (and the length
    hard check in FR-ONB-08 reads this number).

    注意这是**平台口径**（含标点）。读者感知的"多少字"是汉字数，见 `count_hanzi`。
    """
    if not text_value:
        return 0
    return len("".join(text_value.split()))


_HANZI_RE = re.compile(r"[\u4e00-\u9fff]")


def count_hanzi(text_value: str | None) -> int:
    """汉字数——读者和作者说的"多少字"是这个数。

    两个口径都要留着，但必须说清用的是哪把尺子：日志里 Reviewer 说"2193 字"、
    作者看到 1791，两边都没错，只是没人交代过差异。面向用户的文案用汉字数，
    平台合规/计费校验继续用 `count_words`。
    """
    if not text_value:
        return 0
    return len(_HANZI_RE.findall(text_value))


def word_count_label(text_value: str | None) -> str:
    """给人看的字数标签：`1791 字（平台计 2193，含标点）`。"""
    hanzi = count_hanzi(text_value)
    platform = count_words(text_value)
    if platform == hanzi:
        return f"{hanzi} 字"
    return f"{hanzi} 字（平台计 {platform}，含标点）"


def payload_hash(value: Any) -> str:
    return hashlib.sha256(json_dumps(value).encode("utf-8")).hexdigest()


def uuid_or_none(value: Any) -> str | None:
    """把任意值收敛成合法的 UUID 文本；不合法返回 None。

    模型给的 id 绝不能直接进 SQL。asyncpg 在**绑定参数**时就校验 UUID：

        invalid input for query argument $3: '009c574a-9d43-716971cda1af'
        (invalid UUID '009c574a-9d43-716971cda1af': length must be between
         32..36 characters, got 26)

    SQLAlchemy 把它包成 `DBAPIError`，接口 500，作者只看到「服务内部错误」。
    可「这个 id 不存在」本来只是硬过滤里的一条违规——降级成违规，不要炸请求。

    实测模型会把两个 UUID 的前后半段拼起来（`69c78cbe-304e-402b-` 取自 A，
    `8bc5-e9572fa4521c` 取自 B），拼出来的东西有时连格式都不合法。
    """
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return str(UUID(raw))
    except (ValueError, AttributeError, TypeError):
        return None


def clip_text(value: Any, limit: int, *, ellipsis: str = "…") -> str:
    """压到 `VARCHAR(limit)` 以内。

    模型写出来的字符串长度不可控，而库里不少列很窄（`choice_options.title`
    是 60，`plot_threads.name` 是 100）。超一个字符，asyncpg 就抛
    `StringDataRightTruncationError: value too long for type character
    varying(60)`，SQLAlchemy 再包一层 `DBAPIError`，接口 500——作者只看到
    「服务内部错误」，而且整条写路径都作废（例如一条超长标题会让**整轮选项**
    全部丢掉）。

    降级可以，但不能把整轮炸掉：先归一空白，超长时留一个省略号而不是硬切。
    Postgres 的 VARCHAR(n) 按字符计数，`len()` 也按字符，两者口径一致。
    """
    cleaned = " ".join(str(value or "").split())
    if len(cleaned) <= limit:
        return cleaned
    keep = max(1, limit - len(ellipsis))
    return cleaned[:keep] + ellipsis


def checksum(value: Any) -> str:
    return hashlib.sha256(json_dumps(value).encode("utf-8")).hexdigest()


def derived_fact_key(fact: str) -> str:
    """给「只给了事实文本」的 `knowledge.add` 补一个稳定 key。

    用事实文本的短哈希而不是 `growth_chN` 这类章节号：同一条事实重复出现时能
    命中 `ON CONFLICT (project_id, character_id, fact_key, known_at_loop)` 去重，
    两条不同的事实也不会被合并成一条。
    """
    digest = hashlib.sha1(" ".join(fact.split()).encode("utf-8")).hexdigest()[:10]
    return f"fact_{digest}"


def number_or_none(value: Any) -> float | None:
    """把模型写的数字收敛成 `float`；认不出来返回 None。

    模型输出里的数字形态很杂：`25`、`"25"`、`"25%"`、`"高"`、`null`。
    直接把原值绑进 SQL 的后果不是「值不对」，而是 **500**：

        asyncpg 对 NUMERIC(4,3) 收到 25 → numeric field overflow
        asyncpg 对 NUMERIC 收到 "高" → invalid input syntax for type numeric

    两者都被 SQLAlchemy 包成 `DBAPIError`，作者只看到「服务内部错误」。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        cleaned = value.strip().rstrip("%").strip()
        if not cleaned:
            return None
        value = cleaned
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def ratio_0_1(value: Any) -> float | None:
    """把「进度」收敛成 0~1 的比例（`plot_threads.progress` 的量纲）。

    `plot_threads.progress` 是 `NUMERIC(4,3)` + `CHECK BETWEEN 0 AND 1`，模型却
    习惯写百分数：

        {"entity_type":"thread","field":"progress","to_value":25}

    `NUMERIC(4,3)` 的上限是 9.999，25 连精度都放不下，asyncpg 直接抛
    `numeric field overflow` → DBAPIError → 500（2026-11-01 线上）。注意
    `goals.progress` 是 `NUMERIC(5,2)`、语义就是 0~100——同名字段两套量纲，
    所以提示词里写清楚量纲，代码里也必须兜得住。

    大于 1 且不超过 100 的按百分数理解（25 → 0.25）；超过 100 视为写错了量纲，
    截到 1.0；负数截到 0。
    """
    number = number_or_none(value)
    if number is None:
        return None
    if number <= 0:
        return 0.0
    if number <= 1:
        return number
    if number <= 100:
        return round(number / 100, 4)
    return 1.0


def percent_0_100(value: Any) -> float | None:
    """把「目标进度」收敛成 0~100（`goals.progress` 的量纲）。"""
    number = number_or_none(value)
    if number is None:
        return None
    return max(0.0, min(100.0, number))


def int_or_none(value: Any) -> int | None:
    """同 `number_or_none`，但要求能落进 INTEGER 列。

    模型给 `"9000"` 没问题，给 `9000.5` 或 `"第9000位"` 时 asyncpg 报的是
    `invalid input syntax for type integer`，一样被包成 DBAPIError。
    """
    number = number_or_none(value)
    if number is None:
        return None
    try:
        return int(number)
    except (ValueError, OverflowError):
        return None


def coerce_progress(entity_type: str, value: Any) -> Any:
    """按实体把 `progress` 收敛到该字段的量纲。

    认不出来的原样返回：那是「模型没给数字」，该由硬规则用中文说明，
    而不是在这里悄悄编一个 0。
    """
    if entity_type == "thread":
        ratio = ratio_0_1(value)
        return ratio if ratio is not None else value
    if entity_type == "goal":
        percent = percent_0_100(value)
        return percent if percent is not None else value
    return value


def normalize_knowledge_value(value: Any) -> Any:
    """`knowledge.add` 的 `to_value` 必须是 `{fact, fact_key, ...}` 对象。

    模板路径（`director._option_specs`）给的是完整对象，模型路径经常只给一句人话：

        "to_value": "腕表倒转与沈夜死亡时间点精确对应，腕表是观察工具"

    这时 `projector._payload()` 把标量当成「没有可选参数」，`fact_key` 于是缺失，
    作者点「确认推进此步」才拿到 422「knowledge/add requires to_value.fact_key」
    （2026-11-01 线上）。

    字符串的语义是明确的——它就是那条事实——所以在两个边界上都补成对象：模型
    产出时（`director._normalize_items`）和提交时（`state.service._validate_draft`）。
    后者是兼容补丁：修复之前已经生成、正摆在作者眼前的那条选项，不该因为服务端
    升级而变得不可提交。

    真正不可用的形态（空值、既不是对象也不是字符串、对象里连 `fact` 都没有）原样
    返回，交给硬规则判违规——不能把「模型给了 42」也悄悄编成一条事实。
    """
    if isinstance(value, dict):
        if not value.get("fact_key"):
            fact = value.get("fact")
            if isinstance(fact, str) and fact.strip():
                return {**value, "fact_key": derived_fact_key(fact)}
        return value
    if isinstance(value, str) and value.strip():
        fact = value.strip()
        return {"fact": fact, "fact_key": derived_fact_key(fact)}
    return value


#: 由 `ambient_transaction()` 置位：此时 `transaction()` 不再开新事务/提前提交。
_AMBIENT_TX: ContextVar[bool] = ContextVar("egc_ambient_tx", default=False)


def _transaction_origin(session: AsyncSession) -> SessionTransactionOrigin | None:
    """这条事务是谁开的：`AUTOBEGIN` 是读操作留下的，`BEGIN` 是调用方显式开的。"""
    current = session.sync_session.get_transaction()
    if current is None:
        return None
    return getattr(current, "origin", SessionTransactionOrigin.BEGIN)


@asynccontextmanager
async def transaction(session: AsyncSession) -> AsyncIterator[None]:
    """Run a write workflow in one transaction.

    Request-scoped sessions may already hold an implicit read transaction
    (auth lookup, ownership check). Commit that read before opening the
    write transaction so PostgreSQL advisory xact locks behave predictably.
    """
    if _AMBIENT_TX.get():
        # 外层已经在管理事务：这里再 begin 一次会提前 COMMIT 出半截状态
        # （典型场景：建书流程里先写 Bible 再写章节，中间不能提交）。
        yield
        return
    origin = _transaction_origin(session)
    if origin is None:
        async with session.begin():
            yield
        return
    if origin is SessionTransactionOrigin.AUTOBEGIN:
        # 会话里只有一条「读」留下的隐式事务（validate_taxonomy、归属校验之类）。
        # 它不属于任何调用方，但也不能就这么并进去：并进去以后没人负责 commit，
        # 接口返回 201 而库里一行没有。提交掉这条读事务，再开一条真正的写事务。
        await session.commit()
        async with session.begin():
            yield
        return
    # 调用方显式 `session.begin()` 开的：并进去，由调用方提交。早先这里无条件
    # commit() 会把调用方的事务提前提交掉，紧接着 `async with session.begin()`
    # 撞上 "Can't operate on closed transaction inside context manager"。
    yield


@asynccontextmanager
async def ambient_transaction(session: AsyncSession) -> AsyncIterator[None]:
    """把若干服务调用并进外层事务。

    进入后所有 `transaction()` 变成空操作，由本上下文统一提交/回滚。调用方
    负责在成功路径自己 `commit()`——这样即使中间某步需要先读后写也不会被
    子调用的提交打断。
    """
    token = _AMBIENT_TX.set(True)
    try:
        yield
    finally:
        _AMBIENT_TX.reset(token)


async def touch_project(session: AsyncSession, project_id: str) -> None:
    """Recompute `projects.total_words` and bump `updated_at`.

    `total_words` was never maintained (the bookshelf would have shown 0 for
    every book); deriving it from chapters keeps the column honest without a
    second source of truth. `updated_at` drives the shelf's "last edited" sort.
    """
    await session.execute(
        text(
            """
            UPDATE projects p
            SET total_words = COALESCE(
                    (SELECT SUM(c.word_count) FROM chapters c WHERE c.project_id = p.id), 0
                ),
                updated_at = now()
            WHERE p.id = :pid
            """
        ),
        {"pid": project_id},
    )
