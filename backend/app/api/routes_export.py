from __future__ import annotations

from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Query
from fastapi.responses import Response

from app.api.deps import SessionDep, UserDep
from app.schemas.contracts import ExportPreviewOut
from app.services import export as export_service
from app.services import projects as project_service

router = APIRouter(prefix="/api/projects/{project_id}/export", tags=["export"])


@router.get("/preview", response_model=ExportPreviewOut)
async def preview_export(
    project_id: str,
    session: SessionDep,
    user: UserDep,
) -> ExportPreviewOut:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await export_service.preview_export(session, project_id)


@router.get("/download")
async def download_novel(
    project_id: str,
    session: SessionDep,
    user: UserDep,
    format: Literal["txt", "markdown"] = Query(default="txt"),
) -> Response:
    await project_service.get_project(session, project_id, str(user["id"]))
    data = await export_service.get_project_export_data(session, project_id)
    content = export_service.format_novel_text(data, fmt=format)

    title = data["project"]["title"] or "novel"
    ext = "md" if format == "markdown" else "txt"
    media_type = "text/markdown; charset=utf-8" if format == "markdown" else "text/plain; charset=utf-8"
    filename = f"{title}.{ext}"

    # UTF-8 encoded filename in header
    encoded_filename = quote(filename)
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_filename}",
    }

    return Response(content=content, media_type=media_type, headers=headers)
