"""真模型探针：软警告一键修复。

在**临时项目**里跑完整链路（真审计 → 真修复 → 再审计），不动用户自己的草稿。
用法：
    .venv/bin/python scripts/probe_warning_fix.py <source_project_id>
"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.schemas.document_envelope import WarningFixRequest
from app.services import document_envelope as de
from app.services import warning_fix as wf

USER_ID = "00000000-0000-0000-0000-000000000001"


async def main(source_project_id: str) -> int:
    engine = create_async_engine(settings.database_url, echo=False)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT data FROM project_document_versions "
                    "WHERE project_id = :p AND doc_type = 'bible' "
                    "ORDER BY version DESC LIMIT 1"
                ),
                {"p": source_project_id},
            )
        ).mappings().first()
        if not row:
            print("找不到该项目的圣经版本")
            await engine.dispose()
            return 64
        data = row["data"]
        if isinstance(data, str):
            data = json.loads(data)

        tmp_id = str(uuid.uuid4())
        await session.execute(
            text(
                "INSERT INTO projects (id, user_id, title, seed_idea) "
                "VALUES (:id, :uid, :title, :seed)"
            ),
            {
                "id": tmp_id,
                "uid": USER_ID,
                "title": "探针临时项目（可删）",
                "seed": "软警告一键修复探针",
            },
        )
        await de.initialize_document_envelope(session, tmp_id, "bible", data)
        await session.commit()

        print(f"临时项目: {tmp_id}")
        try:
            report = await de.audit_document(session, tmp_id, "bible")
            print(f"\n审计: {len(report.warnings)} 处软警告 / {len(report.blocking_conflicts)} 处硬冲突")
            for w in report.warnings:
                print(f"  [{w.field_path}] {w.issue[:60]}")
                print(f"      当前值: {json.dumps(de.get_field_by_path(data, w.field_path), ensure_ascii=False)[:80]}")

            envelope, result = await wf.fix_audit_warnings(
                session, tmp_id, "bible", WarningFixRequest(expected_working_version=1)
            )
            await session.commit()

            print(f"\n=== 采纳 {len(result.applied)} 条 ===")
            for e in result.applied:
                flag = "（引擎自动同步镜像）" if e.auto else ""
                print(f"  {e.kind:7} {e.field_path} {flag}")
                print(f"      {json.dumps(e.old_value, ensure_ascii=False)[:90]}")
                print(f"   -> {json.dumps(e.new_value, ensure_ascii=False)[:90]}")

            if result.skipped:
                print(f"\n=== 拒绝/跳过 {len(result.skipped)} 条 ===")
                for s in result.skipped:
                    print(f"  {s.field_path}: {s.reason}")

            if result.remaining_references:
                print(f"\n=== 旧名仍出现在 {len(result.remaining_references)} 处（未自动改）===")
                for r in result.remaining_references:
                    print(f"  {r.field_path} | {r.snippet}")

            print("\n=== 复审 ===")
            print(f"  软警告 {len(result.warnings_before)} -> {len(result.warnings_after)}")
            for w in result.warnings_after:
                print(f"    仍有: [{w.field_path}] {w.issue[:60]}")
            print(f"  硬冲突: {len(result.blocking_after)}")
            print(f"  结论: {result.note}")
            print(f"  版本: v{envelope.version} ({envelope.lifecycle_status})")

            # 未被点到的字段必须逐字不变（被改容器包住的叶子算「点到了」）
            drift = [
                path
                for path, before in _leaves(data)
                if not _covered(envelope.data, path, result.applied)
                and de.get_field_by_path(envelope.data, path) != before
            ]
            print(f"  警告外被改动的字段: {drift or '无'}")
        finally:
            for table in ("project_document_versions", "project_doc_pointers"):
                await session.execute(
                    text(f"DELETE FROM {table} WHERE project_id = :p"), {"p": tmp_id}
                )
            await session.execute(text("DELETE FROM projects WHERE id = :p"), {"p": tmp_id})
            await session.commit()
            print("\n（临时项目已清理）")

    await engine.dispose()
    return 0


def _covered(doc, path: str, edits) -> bool:
    """这个叶子是不是被某条采纳的修改覆盖了（含被改的整条容器）。"""
    canon = (de.expand_field_paths(doc, path) or [path])[0]
    for edit in edits:
        root = (de.expand_field_paths(doc, edit.field_path) or [edit.field_path])[0]
        if canon == root or canon.startswith(root + ".") or canon.startswith(root + "["):
            return True
    return False


def _leaves(node, path=""):
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _leaves(v, f"{path}.{k}" if path else str(k))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _leaves(v, f"{path}[{i}]")
    else:
        yield path, node


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        raise SystemExit(64)
    raise SystemExit(asyncio.run(main(sys.argv[1])))
