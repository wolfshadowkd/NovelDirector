from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.api.deps import UserDep
from app.core import task_registry
from app.core.errors import HardValidationFailed
from app.core.logging import clear_all_logs, get_recent_llm_logs, get_recent_system_logs
from app.core.model_config import (
    ModelConfigSchema,
    ProviderProfile,
    model_config_manager,
)

router = APIRouter(prefix="/api", tags=["system"])


class TestConnectionRequest(BaseModel):
    base_url: str | None = None
    api_key: str | None = None
    #: 探测只做诊断，不写配置。带上 provider/model 才能给出「远程 Key 被拒」还是
    #: 「本地服务没启动」这种针对性结论。
    provider: str | None = None
    model: str | None = None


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
    #: 思考强度：auto（不下发，交给服务端默认）| high | medium | low | minimal。
    #: 只在确认是思考模型时下发，见 `model_gateway.invoke()`。
    reasoning_effort: (
        Literal["auto", "high", "medium", "low", "minimal"] | None
    ) = None
    #: 思考链开关：auto（按名称白名单 + 端点位置推断）| on | off。
    thinking_mode: Literal["auto", "on", "off"] | None = None
    #: 已从界面移除，保留字段只为兼容旧客户端与离线兜底。
    fallback_to_fake: bool | None = None
    #: 两个档位（local / openai_compatible）各自的连接参数，一次提交、一次保存。
    profiles: dict[str, ProviderProfile] | None = None


@router.get("/model-config", response_model=ModelConfigSchema)
async def get_model_config() -> ModelConfigSchema:
    """当前生效配置 + 每个 provider 档位已保存的参数。"""
    return model_config_manager.get_config()


@router.put("/model-config", response_model=ModelConfigSchema)
async def update_model_config(payload: UpdateModelConfigRequest) -> ModelConfigSchema:
    """保存档位并切换生效 provider（持久化落盘，服务重启或重编译后保持不变）。"""
    updates = payload.model_dump(exclude_unset=True)
    return model_config_manager.update_config(updates)


@router.post("/model-config/test")
async def test_model_connection(payload: TestConnectionRequest | None = None) -> dict[str, Any]:
    """Tests connectivity to the specified or configured local model endpoint."""
    return await model_config_manager.test_connection(
        base_url=payload.base_url if payload else None,
        api_key=payload.api_key if payload else None,
        provider=payload.provider if payload else None,
        model=payload.model if payload else None,
    )


@router.get("/logs/llm")
async def list_llm_logs(
    limit: int = Query(default=50, ge=1, le=200),
    node: str | None = Query(default=None),
    project_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> list[dict[str, Any]]:
    """Returns recent LLM interaction logs (including input prompts and model outputs).

    任务行就是日志行：`id` 同时也是任务 id，前端据此直接调
    `POST /api/tasks/{id}/cancel`。这里补一个 `cancellable`——只有服务端
    此刻真的握着这次调用的句柄才为 true（后端重启后留下的 PENDING 行不可终止，
    否则作者点下去只会拿到一个 404）。
    """
    rows = get_recent_llm_logs(limit=limit, node=node, project_id=project_id, status=status)
    for row in rows:
        entry = task_registry.get(str(row.get("id") or ""))
        row["cancellable"] = bool(entry is not None and entry.status == "running")
    return rows


@router.get("/logs/system")
async def list_system_logs(
    limit: int = Query(default=100, ge=1, le=500),
    level: str | None = Query(default=None),
    search: str | None = Query(default=None),
) -> list[dict[str, Any]]:
    """Returns recent system operation logs."""
    return get_recent_system_logs(limit=limit, level=level, search=search)


@router.delete("/logs")
async def clear_logs(
    user: UserDep,
    confirm: bool = Query(default=False),
) -> dict[str, Any]:
    """一键清理所有运行日志：内存缓冲 + `logs/*.log` + `logs/llm.jsonl` + 轮转备份。

    不可撤销，所以要求显式 `confirm=true`——界面上的二次确认是给作者看的，
    这个参数是给「手滑的 curl」看的。也正因为它不可撤销，这里挂了 `UserDep`：
    其余日志接口是只读的，而删除动作必须走一次 AuthGuard。
    """
    if not confirm:
        raise HardValidationFailed(
            "clearing logs requires confirm=true",
            details={"hint": "这是不可撤销操作，请显式确认"},
        )
    result = clear_all_logs()
    return {"cleared": True, "cleared_by": str(user["id"]), **result}

