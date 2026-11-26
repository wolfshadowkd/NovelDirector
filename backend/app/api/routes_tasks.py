"""运行中任务的查询与终止。

对应前端右下角的「任务面板」：作者点了「生成架构」之后，能看见现在在跑什么、
跑了多久，并且能真的把它停下来——而不是只能对着转圈等十几分钟。

任务本体是**请求级**的：一次长请求 = 一个任务，取消只掐其中的模型调用
（见 `app/core/task_registry.py` 与 `model_gateway` 里的 `_post`）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.api.deps import UserDep
from app.core import task_registry
from app.core.errors import NotFound

router = APIRouter(prefix="/api", tags=["tasks"])


@router.get("/tasks")
async def list_tasks(
    user: UserDep,
    include_finished: bool = True,
) -> dict[str, Any]:
    """列出当前进程里登记的任务。

    `include_finished=false` 只返回还在跑的，前端轮询用这个就够。
    默认带上刚结束的（保留约 8 秒），这样作者点完终止能看到「已终止」，
    而不是面板一闪就没了、像是没生效。
    """
    tasks = task_registry.snapshot(include_finished=include_finished)
    return {"tasks": tasks, "running": sum(1 for t in tasks if t["status"] in {"running", "cancelling"})}


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str, user: UserDep) -> dict[str, Any]:
    """终止一个任务。

    幂等：已经在取消中或已结束的，原样返回当前状态，不报错——作者连点两下
    不该看到 500。只有完全找不到这个 id 才 404（通常是进程重启过）。
    """
    view = task_registry.cancel(task_id)
    if view is None:
        raise NotFound("任务不存在或已结束", details={"task_id": task_id})
    return {"task": view}
