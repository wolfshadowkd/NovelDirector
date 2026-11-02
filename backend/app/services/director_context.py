"""Director 上下文组装（FR-DIR-09 / 验收 #4）。

评审 `docs/review/DIRECTOR_DESK_REVIEW.md` §2.2 的证据：同一章连续 5 次 Director
调用，`messages` 的 md5 完全相同（`96af8988`），中间还夹了一次状态提交。原因是
prompt 里只有「角色名(role)」和「线名」，没有任何状态值——模型看不到上一轮改了
什么，只能重新抽卡，于是「下一轮选项由新状态驱动」在结构上不可能成立。

这个模块把上下文一次性组装成两样东西：

* `block`：给模型看的可读文本（状态值、未回收伏笔、must_happen 完成情况、
  近几轮提交摘要、上一批选项标题）；
* `whitelist`：实体 ID 白名单，让模型引用真实实体而不是自己编名字。

自定义推进（DeltaExtractor）与系统选项（Director）共用同一份上下文，两条链路的
世界认知不会分叉。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import fetch_all
from app.services import craft
from app.services.common import uuid_or_none
from app.services.state.enums import enum_value_hint
from app.services.state.field_dictionary import FIELD_DICTIONARY

#: 未回收/未彻底废弃的伏笔状态。与 drift.py 的口径保持一致。
OPEN_FORESHADOW_STATES = {"planted", "reinforced", "misdirected"}
CLOSED_THREAD_STATES = {"closed", "abandoned"}

#: 每个实体类型用来做「人话标签」的字段。relationship 没有单一标签，单独拼。
_LABEL_FIELD: dict[str, str] = {
    "character": "name",
    "thread": "name",
    "foreshadow": "content",
    "truth_fragment": "content",
    "item_holding": "item_name",
    "goal": "title",
}

#: prompt 里每种实体的短代号前缀。
#:
#: 之前白名单直接给模型 `林越=69c78cbe-304e-402b-946f-539561e0c81c`，并要求
#: 「逐字取自这里，不得编造」。模型做不到——UUID 是高熵字符串，逐字复制不可靠。
#: 线上实测（2026-11-01）它交回了
#: `69c78cbe-304e-402b-8bc5-e9572fa4521c`（前半段取自林越、后半段取自陈默，
#: 格式合法但指向不存在的人）和 `009c574a-9d43-716971cda1af`（26 字符，连格式
#: 都不合法，直接让 asyncpg 在绑定参数时抛 invalid UUID → 500）。
#:
#: 改成 `c1` / `t1` 这种短代号：模型只需要复制 2-3 个字符，落库前再换回真 id。
_HANDLE_PREFIX: dict[str, str] = {
    "character": "c",
    "relationship": "r",
    "thread": "t",
    "foreshadow": "f",
    "truth_fragment": "x",
    "item_holding": "i",
    "goal": "g",
}

#: prompt 里最多列多少个实体，避免上下文无限膨胀。
_MAX_ROWS = 12


def _clip(value: Any, limit: int = 48) -> str:
    text = "" if value is None else str(value)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _num(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "?"
    return f"{number:g}"


def entity_label(
    entity_type: str, row: dict[str, Any], names: dict[str, str] | None = None
) -> str:
    """给实体取一个「人话标签」，绝不回落到 UUID。

    `relationship` 的 `from_character` / `to_character` 是 UUID，直接拼进 prompt
    既不可读，又给了模型一串它复制不对的高熵字符——模型把两段 UUID 拼错就是
    2026-11-01 那次 500 的来源。这里换成角色名。
    """
    if entity_type == "relationship":
        names = names or {}
        source = names.get(str(row.get("from_character"))) or "?"
        target = names.get(str(row.get("to_character"))) or "?"
        return f"{source}→{target}"
    key = _LABEL_FIELD.get(entity_type)
    if not key:
        return "?"
    return _clip(row.get(key) or "?", 32)


@dataclass
class DirectorContext:
    """一次选项/抽取调用所需的全部上下文。"""

    state_version: int = 0
    #: 逐行文本，最后拼成 prompt 的「当前状态」段。
    lines: list[str] = field(default_factory=list)
    #: entity_type -> [{id, handle, label}]，模型只能从这里挑 entity_id。
    whitelist: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    #: must_happen 完成情况，供 D2 判断「还差什么」。
    must_happen: list[dict[str, Any]] = field(default_factory=list)
    recent_summaries: list[str] = field(default_factory=list)
    previous_titles: list[str] = field(default_factory=list)
    #: 短代号 -> 真 UUID（"c1" -> "69c78cbe-..."）。
    handles: dict[str, str] = field(default_factory=dict)
    #: (entity_type, 标签) -> UUID，只登记标签在该类型内唯一的那些。
    labels: dict[tuple[str, str], str] = field(default_factory=dict)

    def block(self) -> str:
        if not self.lines:
            return ""
        return "\n".join(self.lines) + "\n"

    def resolve(self, value: Any, entity_type: str | None = None) -> str | None:
        """把模型给的引用收敛成真 UUID；认不出来返回 None。

        三种写法都接受，按可靠性排序：

        1. 短代号（`c1`）——prompt 现在只给这个，模型复制 2-3 个字符是可靠的；
        2. 完整 UUID——模型偶尔会照抄成功，或来自 fake provider / 旧 prompt；
        3. 标签（`林越`）——模型很擅长抄名字，但名字可能重名，所以只认唯一的。

        认不出来就返回 None，交给调用方保持原值：硬过滤会把它判成「实体不存在」，
        而不是让整轮 500。
        """
        raw = str(value or "").strip()
        if not raw:
            return None
        if raw in self.handles:
            return self.handles[raw]
        exact = uuid_or_none(raw)
        if exact:
            return exact
        if entity_type and (entity_type, raw) in self.labels:
            return self.labels[(entity_type, raw)]
        return None


def _index_handles(ctx: DirectorContext) -> None:
    """从 `whitelist` 生成短代号与标签索引。"""
    label_counts: dict[tuple[str, str], int] = {}
    for entity_type, rows in ctx.whitelist.items():
        prefix = _HANDLE_PREFIX.get(entity_type, "e")
        for index, row in enumerate(rows, start=1):
            handle = f"{prefix}{index}"
            row["handle"] = handle
            ctx.handles[handle] = row["id"]
            key = (entity_type, row["label"])
            label_counts[key] = label_counts.get(key, 0) + 1
            ctx.labels[key] = row["id"]
    # 重名的标签不能用来定位——「林越」有两个就不该猜是哪一个。
    for key, count in label_counts.items():
        if count > 1:
            ctx.labels.pop(key, None)


def _open_threads(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        t
        for t in state.get("threads", [])
        if t.get("state") not in CLOSED_THREAD_STATES
    ]


def _open_foreshadows(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [f for f in state.get("foreshadows", []) if f.get("state") in OPEN_FORESHADOW_STATES]


def _protagonist(state: dict[str, Any]) -> dict[str, Any] | None:
    characters = state.get("characters", [])
    alive = [c for c in characters if c.get("status") == "alive"]
    return next((c for c in alive if c.get("role") == "protagonist"), None) or (
        alive[0] if alive else None
    )


def _name_map(state: dict[str, Any]) -> dict[str, str]:
    """character_id -> 角色名。关系行要靠它把 UUID 换成名字。"""
    return {
        str(c["id"]): str(c.get("name") or "?")
        for c in (state.get("characters") or [])
        if c.get("id")
    }


def _whitelist(state: dict[str, Any]) -> dict[str, list[dict[str, str]]]:
    names = _name_map(state)
    rows: dict[str, list[dict[str, str]]] = {}
    for entity_type, key in (
        ("character", "characters"),
        ("relationship", "relationships"),
        ("thread", "threads"),
        ("foreshadow", "foreshadows"),
        ("truth_fragment", "truth_fragments"),
        ("item_holding", "holdings"),
        ("goal", "goal_progress"),
    ):
        items = []
        for row in (state.get(key) or [])[:_MAX_ROWS]:
            if not row.get("id"):
                continue
            items.append(
                {"id": str(row["id"]), "label": entity_label(entity_type, row, names)}
            )
        if items:
            rows[entity_type] = items
    return rows


async def _recent_summaries(
    session: AsyncSession, project_id: str, chapter_id: str, limit: int
) -> list[str]:
    rows = await fetch_all(
        session,
        """
        SELECT changes FROM state_deltas
        WHERE project_id = :pid AND chapter_id = :cid AND status = 'committed'
        ORDER BY seq DESC LIMIT :limit
        """,
        pid=project_id,
        cid=chapter_id,
        limit=limit,
    )
    summaries = [
        _clip((row.get("changes") or {}).get("summary"), 80)
        for row in rows
        if (row.get("changes") or {}).get("summary")
    ]
    return list(reversed(summaries))


async def _previous_titles(
    session: AsyncSession, session_id: str, limit: int
) -> list[str]:
    rows = await fetch_all(
        session,
        """
        SELECT title FROM choice_options
        WHERE session_id = :sid
        ORDER BY created_at DESC LIMIT :limit
        """,
        sid=session_id,
        limit=limit,
    )
    seen: list[str] = []
    for row in rows:
        title = str(row.get("title") or "")
        if title and title not in seen:
            seen.append(title)
    return seen


def _must_happen_rows(chapter: dict[str, Any]) -> list[dict[str, Any]]:
    detail = chapter.get("completion_detail")
    if isinstance(detail, dict) and detail.get("must_happen"):
        return [
            {"item": row.get("item"), "covered": bool(row.get("covered"))}
            for row in detail["must_happen"]
            if row.get("item")
        ]
    raw = chapter.get("must_happen")
    if isinstance(raw, str):
        try:
            import json

            raw = json.loads(raw)
        except ValueError:
            raw = [raw]
    if isinstance(raw, list):
        return [{"item": str(item), "covered": False} for item in raw if item]
    return []


def _field_hint() -> str:
    parts = [
        f"{entity_type}: {'|'.join(sorted(fields))}"
        for entity_type, fields in sorted(FIELD_DICTIONARY.items())
    ]
    return "；".join(parts)


async def build(
    session: AsyncSession,
    project_id: str,
    session_id: str,
    state: dict[str, Any],
    chapter: dict[str, Any],
    *,
    recent_limit: int = 3,
    previous_limit: int = 6,
) -> DirectorContext:
    """组装一次调用所需的上下文。只读，不写库。"""
    ctx = DirectorContext(state_version=int(state.get("state_version") or 0))
    ctx.whitelist = _whitelist(state)
    _index_handles(ctx)
    ctx.must_happen = _must_happen_rows(chapter)
    ctx.recent_summaries = await _recent_summaries(
        session, project_id, str(chapter.get("id")), recent_limit
    )
    ctx.previous_titles = await _previous_titles(session, session_id, previous_limit)

    protagonist = _protagonist(state)
    if protagonist:
        ctx.lines.append(
            "【主角】"
            f"{protagonist.get('name')}"
            f"（{protagonist.get('status')}）"
            f" 当前目标={_clip(protagonist.get('current_goal') or '未设定', 60)}"
            f" 情绪={_clip(protagonist.get('emotion') or '未设定', 16)}"
        )
        power = protagonist.get("power_state")
        if isinstance(power, dict) and power:
            ctx.lines.append(f"【主角状态量】{_clip(power, 90)}")

    others = [
        c
        for c in state.get("characters", [])
        if protagonist is None or str(c.get("id")) != str(protagonist.get("id"))
    ]
    if others:
        ctx.lines.append(
            "【其他角色】"
            + "；".join(
                f"{c.get('name')}（{c.get('role')}/{c.get('status')}）"
                f" 目标={_clip(c.get('current_goal') or '未设定', 28)}"
                for c in others[:6]
            )
        )

    relationships = state.get("relationships") or []
    if relationships:
        names = _name_map(state)
        ctx.lines.append(
            "【关系】"
            + "；".join(
                f"{entity_label('relationship', r, names)}"
                f" 信任={_num(r.get('trust'))} 亲近={_num(r.get('affinity'))}"
                for r in relationships[:6]
            )
        )

    threads = _open_threads(state)
    if threads:
        ctx.lines.append(
            "【进行中剧情线】"
            + "；".join(
                f"{t.get('name')}（{t.get('type')}，进度 {_num(t.get('progress'))}"
                + (
                    f"，承诺第 {t['promised_payoff_chapter']} 章回收"
                    if t.get("promised_payoff_chapter")
                    else ""
                )
                + "）"
                for t in threads[:6]
            )
        )

    foreshadows = _open_foreshadows(state)
    if foreshadows:
        ctx.lines.append(
            "【未回收伏笔】"
            + "；".join(
                f"{_clip(f.get('content'), 24)}（重要度 {f.get('importance') or 1}"
                + (
                    f"，窗口 {f.get('reveal_window_start')}-{f.get('reveal_window_end')}"
                    if f.get("reveal_window_start")
                    else ""
                )
                + "）"
                for f in foreshadows[:6]
            )
        )

    holdings = state.get("holdings") or []
    if holdings:
        ctx.lines.append(
            "【持有物】"
            + "；".join(
                f"{h.get('item_name')}×{h.get('quantity')}"
                for h in holdings[:8]
            )
        )

    if ctx.must_happen:
        ctx.lines.append(
            "【本章 must_happen（硬要求）】"
            + "；".join(
                f"{'✅' if row['covered'] else '⏳'} {row['item']}" for row in ctx.must_happen
            )
        )
        pending = [row["item"] for row in ctx.must_happen if not row["covered"]]
        if pending:
            # 覆盖判定是确定性的：delta item 的 reason/to_value 必须包含该条目的原文
            # （或足够多字符二元组）。不写清这一点，模型会一直「推进剧情」却永远
            # 不落账，作者就会看到「走了 5 轮还是 0%」（2026-10-31）。
            ctx.lines.append(
                "【收敛要求】结构完成度 = must_happen 覆盖×0.7 + 场景结构×0.2 + 钩子×0.1，"
                "必须 100% 覆盖才能进入正文渲染。未覆盖："
                + "；".join(pending)
                + "。至少有一个选项要正面兑现其中一条，并让该选项某条 item 的 reason "
                "或 to_value 原样包含这条要求的文字，系统才会记为已覆盖。"
            )

    hook_type = craft.normalize_hook_type(chapter.get("hook_type"))
    if hook_type:
        hook = craft.HOOK_TYPES[hook_type]
        planned = (chapter.get("promised_payoff") or "").strip()
        ctx.lines.append(
            f"【本章章末钩子】{hook['label']}（{hook_type}）：{hook['guidance']}"
            + (f" 规划爽点：{planned}" if planned else "")
        )

    if ctx.recent_summaries:
        ctx.lines.append(
            "【最近几轮已提交】" + "；".join(ctx.recent_summaries)
        )

    if ctx.previous_titles:
        ctx.lines.append(
            "【上一批选项（不要重复给出同样的方案）】" + "；".join(ctx.previous_titles)
        )

    return ctx


def whitelist_block(ctx: DirectorContext) -> str:
    """实体白名单。没有它模型只能编名字，落库时才失败。

    只给短代号，不给 UUID——见 `_HANDLE_PREFIX` 的说明。模型复制 `c1` 是可靠的，
    复制 36 位 UUID 不是。
    """
    if not ctx.whitelist:
        return ""
    lines = [
        (
            "【实体白名单】（entity_id / actors / referenced_threads 必须逐字取自"
            "这里的短代号，不得编造，也不要写完整 UUID）"
        )
    ]
    for entity_type, rows in ctx.whitelist.items():
        lines.append(
            f"- {entity_type}: "
            + ", ".join(
                # 没有 handle 说明 `_index_handles` 没跑（构造顺序被改过）。这时
                # 退回真 id 也不要抛 KeyError——一次 prompt 组装失败会把整轮
                # 生成打进规则模板降级，作者拿到的是通用句。
                f"{row['label']}={row.get('handle') or row['id']}"
                for row in rows
            )
        )
    return "\n".join(lines) + "\n"


def field_block() -> str:
    return (
        "【允许的 entity_type.field 组合】"
        + _field_hint()
        + "\n【枚举字段只能取这些值】"
        + enum_value_hint()
        +         "\n【只能新增、不需要 entity_id 的】timeline.add_event（新事件）、"
        "knowledge.add（entity_id 填角色代号，如 c1）\n"
        # 模型很容易把 knowledge.add 的 to_value 写成一句人话；提交时才要求
        # fact_key，作者就会在「确认推进此步」拿到 422。形状写在这里。
        "knowledge.add 的 to_value 必须是对象："
        '{"fact":"这条事实","fact_key":"稳定的短标识","retention":"persistent_across_loops"}'
        "，不能只写一句话。\n"
        # 两个同名字段两套量纲，提示词不说清模型必错：thread.progress 按百分数
        # 写 25 会直接 numeric field overflow（NUMERIC(4,3) 上限 9.999）。
        "【to_value 的量纲】thread.progress 是 0~1 的小数（25% 写 0.25）；"
        "goal.progress 是 0~100 的数（25% 写 25）。两者不要混用。\n"
    )
