"""正文渲染（Director Prompt E）。

方案对渲染的要求可以概括成一句：**忠实表达已确认的行动与状态变化，允许调整
语言，不允许改变事实**。落地时这句话必须变成可检查的约束，所以渲染输入只有
一个来源——已批准的 Chapter Spec + 已批准的 Delta Draft；渲染器不再自己读
「相关设定」碰运气。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.model_config import model_config_manager
from app.core.errors import HardValidationFailed, NotFound
from app.db.session import fetch_one
from app.services.arch_v2 import context as context_service
from app.services.common import count_words, json_dumps
from app.services.model_gateway import model_gateway

SYSTEM_PROMPT = """你是一名专业商业网文作家。

任务：根据已确认的 Chapter Direction、Scene、Beat 和 Delta Draft 生成正文。

原则：
1. 正文必须忠实表达已确认的行动和结果。
2. 不得增加会改变 Canon 的重要事实。
3. 不得改变 Delta Draft 中确定的状态变化。
4. 不得让人物使用其尚未获得的信息。
5. 不得违反 Bible 与 Contract。
6. 不得提前揭示未允许揭露的真相。
7. Scene 与 Beat 是戏剧结构，不是正文模板，不得机械照抄。
8. 允许在不改变事实的前提下调整语言、对话、心理与动作。
9. 不得为了爽点改变因果，不得为了悬念虚构不受支持的信息。
10. 输出 JSON：{"chapter_text":"", "render_metadata":{"pov_character_id":""}}
输出只包含 JSON。"""


def _fallback_text(spec: dict[str, Any]) -> str:
    """没有模型时的骨架正文：只把 Beat 串成可读段落，不编事实。"""
    direction = spec.get("direction") or {}
    paragraphs = [f"第 {direction.get('chapter_no') or 1} 章"]
    if direction.get("goal"):
        paragraphs.append(str(direction["goal"]))
    for scene in spec.get("scenes") or []:
        for beat in scene.get("beats") or []:
            text = str(beat.get("description") or "").strip()
            if text:
                paragraphs.append(text)
    return "\n\n".join(paragraphs)


async def render_chapter(
    session: AsyncSession,
    project_id: str,
    *,
    chapter_id: str,
    spec: dict[str, Any],
    draft: dict[str, Any] | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    chapter = await fetch_one(
        session,
        "SELECT id, chapter_no, title FROM chapters WHERE project_id = :pid AND id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    if not chapter:
        raise NotFound("chapter not found", details={"chapter_id": chapter_id})

    assembled = await context_service.assemble(
        session, project_id, chapter_no=int(chapter["chapter_no"]), budget_tokens=10000
    )
    context = assembled["context"]
    # 真实模型失败就报错；模板文字只留给 fake provider 测试替身。
    is_fake = model_config_manager.get_config().provider == "fake"
    fallback = {"chapter_text": _fallback_text(spec), "render_metadata": {}}
    try:
        response = await model_gateway.chat_completion(
            node="render",
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"【Story Kernel】\n{json_dumps(context.get('kernel') or {})}\n"
                        f"【相关 Bible】\n{json_dumps(context.get('bible') or {})}\n"
                        f"【当前世界状态】\n{json_dumps(context.get('world_state') or {})}\n"
                        f"【人物认知】\n{json_dumps(context.get('knowledge') or {})}\n"
                        f"【Chapter Spec】\n{json_dumps(spec)}\n"
                        f"【Delta Draft】\n{json_dumps(draft or {})}\n"
                        f"【适用 Contract】\n{json_dumps(context.get('contract') or {})}"
                    ),
                },
            ],
            session=session,
            user_id=user_id,
            prompt_template="architecture_render",
            prompt_version="v1",
            temperature=0.8,
            max_tokens=16384,
            response_format={"type": "json_object"},
            fallback_fn=(lambda: fallback) if is_fake else None,
        )
        parsed = response.parsed_json if isinstance(response.parsed_json, dict) else (
            fallback if is_fake else {}
        )
    except Exception as exc:  # noqa: BLE001
        if not is_fake:
            raise HardValidationFailed(f"整章渲染失败：{exc}，请重试") from exc
        parsed = fallback

    text_value = str(parsed.get("chapter_text") or "").strip() or (
        fallback["chapter_text"] if is_fake else ""
    )
    if not text_value:
        raise HardValidationFailed("整章渲染未返回 chapter_text，请重试")
    metadata = parsed.get("render_metadata") if isinstance(parsed.get("render_metadata"), dict) else {}
    return {
        "chapter_id": chapter_id,
        "chapter_no": int(chapter["chapter_no"]),
        "chapter_text": text_value,
        "word_count": count_words(text_value),
        "render_metadata": {
            "direction_ref": (spec.get("direction") or {}).get("goal", ""),
            "scene_refs": [scene.get("scene_key") for scene in spec.get("scenes") or []],
            "beat_refs": [
                beat.get("beat_key")
                for scene in spec.get("scenes") or []
                for beat in scene.get("beats") or []
            ],
            "delta_refs": [item.get("id") for item in (draft or {}).get("items") or []],
            "pov_character_id": metadata.get("pov_character_id"),
            "budget": assembled["budget"],
        },
    }


async def persist_version(
    session: AsyncSession,
    project_id: str,
    *,
    chapter_id: str,
    text_value: str,
    state_version: int,
    spec: dict[str, Any],
    user_id: str | None = None,
) -> dict[str, Any]:
    """把正文写成新的 chapter_version，并把旧版本置为非当前。"""
    version = int(
        (
            await fetch_one(
                session,
                "SELECT COALESCE(MAX(version), 0) AS v FROM chapter_versions WHERE chapter_id = :cid",
                cid=chapter_id,
            )
            or {}
        ).get("v")
        or 0
    ) + 1
    await session.execute(
        text("UPDATE chapter_versions SET is_current = FALSE WHERE chapter_id = :cid"),
        {"cid": chapter_id},
    )
    row = await fetch_one(
        session,
        """
        INSERT INTO chapter_versions
            (chapter_id, project_id, version, content, word_count, state_version,
             context_versions, edit_kind, is_current, source)
        VALUES
            (:cid, :pid, :version, :content, :words, :state_version,
             CAST(:context AS JSONB), 'render', TRUE, 'render')
        RETURNING id, version, word_count
        """,
        cid=chapter_id,
        pid=project_id,
        version=version,
        content=text_value,
        words=count_words(text_value),
        state_version=state_version,
        context=json_dumps(
            {
                **(spec.get("compiled_from") or {}),
                "spec_version": spec.get("version"),
                "spec_id": spec.get("id"),
            }
        ),
    )
    await session.execute(
        text("UPDATE chapters SET status = 'rendered', word_count = :words WHERE id = :cid"),
        {"cid": chapter_id, "words": int(row["word_count"])},
    )
    return {
        "version_id": str(row["id"]),
        "version": int(row["version"]),
        "word_count": int(row["word_count"]),
    }


async def current_text(
    session: AsyncSession, project_id: str, chapter_id: str
) -> str | None:
    row = await fetch_one(
        session,
        """
        SELECT content FROM chapter_versions
        WHERE project_id = :pid AND chapter_id = :cid AND is_current = TRUE
        ORDER BY version DESC LIMIT 1
        """,
        pid=project_id,
        cid=chapter_id,
    )
    return (row or {}).get("content")
