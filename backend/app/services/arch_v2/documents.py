"""Story Bible 的读写门面（v3）。

历史上 Bible 是三套存储：`world_bible_versions`（建书快照）、`story_bibles`
（一级文档）与 `project_document_versions[bible]`（信封草稿）。v3 之后只剩
`bibles` 主表 + 9 张 `bible_*` 实体表，本模块退化成一层**形状适配**：

- 对外仍然返回 `{id, version, status, document}`，下游不必改；
- `document` 是 `bible_store` 聚合投影出来的旧形状，Contract 的 `bible.*`
  引用路径继续有效；
- 版本与确认语义由 `bibles.version` / `lifecycle_status` 承担。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.services import bible_spec, bible_store
from app.services.arch_v2.authority import STORY_BIBLE


def _shape(bible: bible_store.BibleAggregate, status: str | None = None) -> dict[str, Any]:
    lifecycle = bible.lifecycle_status
    document = bible.to_legacy_dict()
    # 阶段跟文档一起带出去：调用方（开书状态、审计、界面）不必各自再读一遍
    # 九张实体表去判「骨架还是已扩写」。
    document["phase"] = bible_spec.phase_of_aggregate(bible)
    return {
        "id": bible.id,
        "version": int(bible.version),
        "status": status or ("confirmed" if lifecycle == "confirmed" else "draft"),
        "source": bible.source,
        "confirmed_at": bible.confirmed_at,
        "phase": document["phase"],
        "document": document,
    }


async def write_bible_document(
    session: AsyncSession,
    project_id: str,
    document: dict[str, Any],
    *,
    status: str = "draft",
    source: str = "ai_inferred",
    change_reason: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """写入一版 Bible（新版本，绝不原地覆盖）。

    旧版本是 Contract `source_refs` 的落点，覆盖它等于让历史约束失去依据。
    """
    if status not in {"draft", "confirmed"}:
        raise ValueError(f"非法的 Bible 状态：{status}")

    if isinstance(document, dict) and document.get("bible_version") == "2.0":
        from app.services.bible import standardize_bible_document

        document = standardize_bible_document(document)

    bible = await bible_store.write_legacy_document(
        session,
        project_id,
        document,
        source=source,
        change_reason=change_reason,
        user_id=user_id,
    )
    if status == "confirmed":
        confirmed = await bible_store.confirm_bible(session, project_id, user_id=user_id)
        bible = await bible_store.get_bible(session, project_id, confirmed["version"]) or bible
        await _mark_downstream_stale(session, project_id, bible)
    return _shape(bible, status=status)


async def confirm_bible_document(
    session: AsyncSession,
    project_id: str,
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    """确认当前工作版本；旧确认版转 superseded，并触发下游 stale。"""
    working = await bible_store.get_working_bible(session, project_id)
    if working is None:
        raise NotFound("Bible 尚未生成，无法确认", details={"project_id": project_id})
    if working.lifecycle_status == "confirmed":
        return _shape(working, status="confirmed")

    confirmed = await bible_store.confirm_bible(session, project_id, user_id=user_id)
    bible = await bible_store.get_bible(session, project_id, confirmed["version"]) or working
    await _mark_downstream_stale(session, project_id, bible)
    return _shape(bible, status="confirmed")


async def _mark_downstream_stale(
    session: AsyncSession, project_id: str, bible: bible_store.BibleAggregate
) -> None:
    """确认新版本 = 上游变了：把依赖它的下游标 stale。失败不拖垮确认。"""
    from app.services.arch_v2 import provenance

    await provenance.mark_downstream_stale(
        session,
        project_id,
        source_object_type=STORY_BIBLE,
        source_object_id=bible.id,
        source_version=int(bible.version),
        reason=f"Bible 升级到 v{bible.version}",
    )


async def current_bible(
    session: AsyncSession,
    project_id: str,
    *,
    confirmed_only: bool = False,
) -> dict[str, Any] | None:
    """取当前 Bible 文档；`confirmed_only` 时只认已确认版本。"""
    bible = await bible_store.current_bible(session, project_id, confirmed_only=confirmed_only)
    if bible is None:
        return None
    return _shape(bible)


async def bible_for_compile(session: AsyncSession, project_id: str) -> dict[str, Any]:
    """给 Contract 编译器用的 Bible（旧形状，确认版优先）。"""
    return await bible_store.load_document(session, project_id, confirmed_only=True)


# ---------------------------------------------------------------------------
# 字段路径：Contract 的 source_refs 必须落得到真实字段
# ---------------------------------------------------------------------------


def flatten_paths(document: Any, prefix: str = "") -> list[str]:
    """把文档摊平成 `bible.characters.0.baseline_goal` 这类路径。"""
    paths: list[str] = []

    def walk(value: Any, path: str) -> None:
        if path:
            paths.append(path)
        if isinstance(value, dict):
            for key, child in value.items():
                walk(child, f"{path}.{key}" if path else str(key))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, f"{path}.{index}" if path else str(index))

    walk(document, prefix)
    return sorted(set(paths))


def compact(document: Any, *, limit: int = 6000) -> Any:
    """按体积裁剪（超长时优先丢细节数组，保留骨架）。"""
    import json

    raw = json.dumps(document, ensure_ascii=False)
    if len(raw) <= limit:
        return document
    if not isinstance(document, dict):
        return document
    trimmed: dict[str, Any] = {}
    for key, value in document.items():
        if isinstance(value, list):
            trimmed[key] = value[:3]
        elif isinstance(value, str) and len(value) > 400:
            trimmed[key] = value[:400]
        else:
            trimmed[key] = value
    return trimmed
