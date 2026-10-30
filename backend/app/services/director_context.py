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


def entity_label(entity_type: str, row: dict[str, Any]) -> str:
    if entity_type == "relationship":
        return f"{row.get('from_character')}→{row.get('to_character')}"
    key = _LABEL_FIELD.get(entity_type)
    if not key:
        return str(row.get("id"))
    return _clip(row.get(key) or row.get("id"), 32)


@dataclass
class DirectorContext:
    """一次选项/抽取调用所需的全部上下文。"""

    state_version: int = 0
    #: 逐行文本，最后拼成 prompt 的「当前状态」段。
    lines: list[str] = field(default_factory=list)
    #: entity_type -> [{id, label}]，模型只能从这里挑 entity_id。
    whitelist: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    #: must_happen 完成情况，供 D2 判断「还差什么」。
    must_happen: list[dict[str, Any]] = field(default_factory=list)
    recent_summaries: list[str] = field(default_factory=list)
    previous_titles: list[str] = field(default_factory=list)

    def block(self) -> str:
        if not self.lines:
            return ""
        return "\n".join(self.lines) + "\n"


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


def _whitelist(state: dict[str, Any]) -> dict[str, list[dict[str, str]]]:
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
            items.append({"id": str(row["id"]), "label": entity_label(entity_type, row)})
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
        ctx.lines.append(
            "【关系】"
            + "；".join(
                f"{entity_label('relationship', r)}"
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
    """实体 ID 白名单。没有它模型只能编名字，落库时才失败。"""
    if not ctx.whitelist:
        return ""
    lines = ["【实体 ID 白名单】（entity_id 必须逐字取自这里，不得编造）"]
    for entity_type, rows in ctx.whitelist.items():
        lines.append(
            f"- {entity_type}: "
            + ", ".join(f"{row['label']}={row['id']}" for row in rows)
        )
    return "\n".join(lines) + "\n"


def field_block() -> str:
    return (
        "【允许的 entity_type.field 组合】"
        + _field_hint()
        + "\n【只能新增、不需要 entity_id 的】timeline.add_event（新事件）、"
        "knowledge.add（entity_id 填角色 id）\n"
    )
