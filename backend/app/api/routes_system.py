from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.core.logging import get_recent_llm_logs, get_recent_system_logs
from app.core.model_config import ModelConfigSchema, model_config_manager

router = APIRouter(prefix="/api", tags=["system"])


class TestConnectionRequest(BaseModel):
    base_url: str | None = None
    api_key: str | None = None


class UpdateModelConfigRequest(BaseModel):
    provider: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    director_model: str | None = None
    actor_model: str | None = None
    narrator_model: str | None = None
    reviewer_model: str | None = None
    timeout: float | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    fallback_to_fake: bool | None = None


@router.get("/model-config", response_model=ModelConfigSchema)
async def get_model_config() -> ModelConfigSchema:
    """Returns current active model configuration."""
    return model_config_manager.get_config()


@router.put("/model-config", response_model=ModelConfigSchema)
async def update_model_config(payload: UpdateModelConfigRequest) -> ModelConfigSchema:
    """Updates active model configuration in-memory."""
    updates = payload.model_dump(exclude_unset=True)
    return model_config_manager.update_config(updates)


@router.post("/model-config/test")
async def test_model_connection(payload: TestConnectionRequest | None = None) -> dict[str, Any]:
    """Tests connectivity to the specified or configured local model endpoint."""
    base_url = payload.base_url if payload else None
    api_key = payload.api_key if payload else None
    return await model_config_manager.test_connection(base_url=base_url, api_key=api_key)


@router.get("/logs/llm")
async def list_llm_logs(
    limit: int = Query(default=50, ge=1, le=200),
    node: str | None = Query(default=None),
    project_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> list[dict[str, Any]]:
    """Returns recent LLM interaction logs (including input prompts and model outputs)."""
    return get_recent_llm_logs(limit=limit, node=node, project_id=project_id, status=status)


@router.get("/logs/system")
async def list_system_logs(
    limit: int = Query(default=100, ge=1, le=500),
    level: str | None = Query(default=None),
    search: str | None = Query(default=None),
) -> list[dict[str, Any]]:
    """Returns recent system operation logs."""
    return get_recent_system_logs(limit=limit, level=level, search=search)
