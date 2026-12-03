from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.db.session import fetch_all, fetch_one
from app.schemas.contracts import ExportPreviewOut


async def get_project_export_data(session: AsyncSession, project_id: str) -> dict[str, Any]:
    project = await fetch_one(
        session,
        """
        SELECT p.*, u.nickname AS author_name
        FROM projects p
        JOIN users u ON u.id = p.user_id
        WHERE p.id = :pid AND p.archived_at IS NULL
        """,
        pid=project_id,
    )
    if not project:
        raise NotFound("project not found", details={"project_id": project_id})

    # Bible 内容来自 v3 实体表；`hidden_truth` 是运行时状态，在 world_runtime_state。
    from app.services import bible_store

    document = await bible_store.load_document(session, project_id)
    systems = [s for s in (document.get("power_systems") or []) if isinstance(s, dict)]
    power_system: dict[str, Any] = {}
    if systems:
        first = systems[0]
        power_system = {
            "name": first.get("name") or "力量体系",
            "description": first.get("core_mechanic") or "",
            "levels": [
                {
                    "level": tier.get("tier_level"),
                    "name": tier.get("tier_name") or "",
                    "feature": "、".join(tier.get("capabilities") or []),
                }
                for tier in (first.get("tier_system") or [])
                if isinstance(tier, dict)
            ],
        }
    runtime = await fetch_one(
        session,
        "SELECT hidden_truth FROM world_runtime_state WHERE project_id = :pid",
        pid=project_id,
    )
    bible = {
        "power_system": power_system,
        "hidden_truth": (runtime or {}).get("hidden_truth"),
        "document": document,
    }

    characters = await fetch_all(
        session,
        """
        SELECT name, role, core_desire, traits
        FROM characters
        WHERE project_id = :pid
        ORDER BY CASE role WHEN 'protagonist' THEN 1 WHEN 'deuteragonist' THEN 2 WHEN 'antagonist' THEN 3 ELSE 4 END, created_at
        """,
        pid=project_id,
    )

    chapters = await fetch_all(
        session,
        """
        SELECT c.id, c.chapter_no, c.title, c.status, c.recap,
               COALESCE(cv.content, '') AS content,
               COALESCE(cv.word_count, 0) AS word_count
        FROM chapters c
        LEFT JOIN chapter_versions cv ON cv.chapter_id = c.id AND cv.is_current
        WHERE c.project_id = :pid
        ORDER BY c.chapter_no
        """,
        pid=project_id,
    )

    goals = await fetch_all(
        session,
        "SELECT ref_no, title, promised_payoff FROM goals WHERE project_id = :pid AND level = 'volume' ORDER BY ref_no",
        pid=project_id,
    )

    return {
        "project": project,
        "bible": bible or {},
        "characters": characters,
        "chapters": chapters,
        "volume_goals": goals,
    }


def format_novel_text(data: dict[str, Any], fmt: str = "txt") -> str:
    project = data["project"]
    bible = data["bible"]
    characters = data["characters"]
    chapters = data["chapters"]

    title = project["title"]
    author = project.get("author_name") or "创作者"
    seed_idea = project.get("seed_idea") or ""
    total_words = sum(int(c.get("word_count") or 0) for c in chapters)

    lines: list[str] = []

    if fmt == "markdown":
        lines.append(f"# 《{title}》\n")
        lines.append(f"**作者**：{author}  ")
        lines.append(f"**总字数**：约 {total_words} 字  ")
        lines.append(f"**主分类**：{project.get('genre_primary', '未分类')} | **首发平台**：{project.get('platform_id', '通用')}\n")
        lines.append("## 【作品简介】\n")
        lines.append(f"{seed_idea.strip()}\n")

        power_sys = (bible.get("power_system") or {}) if isinstance(bible.get("power_system"), dict) else {}
        if power_sys:
            lines.append("## 【战力设定】\n")
            lines.append(f"**力量体系**：{power_sys.get('name', '等级体系')}  ")
            lines.append(f"_{power_sys.get('description', '')}_\n")
            levels = power_sys.get("levels", [])
            if levels:
                lines.append("| 阶位 | 名称 | 标志能力 |")
                lines.append("| :--- | :--- | :--- |")
                for lvl in levels:
                    lines.append(f"| {lvl.get('level')} | {lvl.get('name')} | {lvl.get('feature')} |")
                lines.append("")

        if characters:
            lines.append("## 【主要人物】\n")
            for c in characters:
                role_label = {"protagonist": "主角", "deuteragonist": "重要配角", "antagonist": "主要对立面"}.get(c.get("role"), "角色")
                traits_str = "、".join(c.get("traits") or [])
                lines.append(f"- **{c.get('name')}**（{role_label}）：{c.get('core_desire', '')}。性格：{traits_str}")
            lines.append("")

        lines.append("---\n")

        # Chapters
        for ch in chapters:
            ch_no = ch.get("chapter_no", 1)
            ch_title = ch.get("title", f"第{ch_no}章")
            words = ch.get("word_count", 0)
            content = ch.get("content", "").strip()

            lines.append(f"## {ch_title}\n")
            lines.append(f"*本章字数：{words} 字*\n")
            if content:
                for para in content.split("\n"):
                    p = para.strip()
                    if p:
                        lines.append(f"　　{p}\n")
            else:
                lines.append("　　（本章正文尚未完成渲染）\n")
            lines.append("")

    else:
        # Standard Plain Text (.txt)
        lines.append("=" * 60)
        lines.append(f"《{title}》")
        lines.append(f"作者：{author}")
        lines.append(f"全书总字数：约 {total_words} 字")
        lines.append("=" * 60)
        lines.append("\n【作品简介】")
        for para in seed_idea.split("\n"):
            p = para.strip()
            if p:
                lines.append(f"　　{p}")
        lines.append("\n" + "-" * 60)

        # Characters
        if characters:
            lines.append("【主要人物表】")
            for c in characters:
                role_label = {"protagonist": "【主角】", "deuteragonist": "【重要配角】", "antagonist": "【宿敌反派】"}.get(c.get("role"), "【角色】")
                lines.append(f"　　{role_label} {c.get('name')}：{c.get('core_desire', '')}")
            lines.append("-" * 60 + "\n")

        # Chapters
        for ch in chapters:
            ch_no = ch.get("chapter_no", 1)
            ch_title = ch.get("title", f"第{ch_no}章")
            words = ch.get("word_count", 0)
            content = ch.get("content", "").strip()

            lines.append(f"\n{ch_title}")
            lines.append(f"（字数：{words}）\n")

            if content:
                for para in content.split("\n"):
                    p = para.strip()
                    if p:
                        lines.append(f"　　{p}")
                        lines.append("")
            else:
                lines.append("　　（本章正文尚未完成渲染）\n")

    return "\n".join(lines)


async def preview_export(session: AsyncSession, project_id: str) -> ExportPreviewOut:
    data = await get_project_export_data(session, project_id)
    text_content = format_novel_text(data, fmt="txt")
    total_words = sum(int(c.get("word_count") or 0) for c in data["chapters"])
    char_summaries = [
        {"name": c.get("name", ""), "role": c.get("role", "")}
        for c in data["characters"]
    ]
    return ExportPreviewOut(
        project_id=UUID(project_id),
        title=data["project"]["title"],
        total_words=total_words,
        chapter_count=len(data["chapters"]),
        characters_summary=char_summaries,
        content=text_content[:8000],  # preview slice
    )
