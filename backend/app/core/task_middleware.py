"""把 `X-Task-Id` 放进 contextvar，并把「作者终止」转成 499。

刻意写成纯 ASGI 中间件，而不是 `@app.middleware("http")`：

* `BaseHTTPMiddleware` 会把内层 app 跑在 anyio 的 task group 里，contextvar
  在那种结构下传不进去（这是它的已知行为），网关就永远读不到任务 id；
* 纯 ASGI 中间件和路由在同一个 task 里，`current_task_id.set()` 自然可见。

这里**只做标记与收尾，不做取消**。取消落在 `model_gateway` 的每一次模型调用上
（见 `task_registry.run_cancellable`）：掐掉整个请求会把正在写库的事务撕开，
掐掉一次 HTTP 调用则只会让这一次调用干净地失败。

单独成文件而不是塞在 `main.py` 里，是为了测试能直接 import 它——导入 `main`
会顺带重配日志和建引擎，测试里不需要这些副作用。
"""

from __future__ import annotations

import json

from app.core import task_registry
from app.core.errors import TaskCancelled


class TaskContextMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        raw_headers = dict(scope.get("headers") or [])
        task_id = (raw_headers.get(b"x-task-id") or b"").decode("latin-1").strip()
        if not task_id:
            return await self.app(scope, receive, send)

        token = task_registry.current_task_id.set(task_id)
        status = "succeeded"
        response_started = False

        async def _send(message):
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, _send)
        except TaskCancelled as exc:
            status = "cancelled"
            # 响应还没开始写，才能改成 499。已经写了一半就只断开——
            # 那种情况下硬塞一个 JSON 会得到一份拼不起来的响应体。
            if not response_started:
                await self._send_cancelled(send, exc)
        except BaseException:
            status = "failed"
            raise
        finally:
            # 请求收尾兜底：模型调用正常返回但后续步骤抛错时，条目也得落地，
            # 否则面板上会留下一个永远 running 的幽灵任务。
            #
            # 任务粒度已经是「一次调用」（见 `task_registry`），每条调用由网关
            # 自己落终态；这里按请求 id 收尾只是兜底（请求级条目现在不存在，
            # 调用即无操作），保留它是为了将来真有人按请求登记时不会漏。
            task_registry.current_task_id.reset(token)
            task_registry.finish_by_id(task_id, status=status)
            # 清掉「已终止」标记：它只对一个请求有意义，留着会随着请求数增长。
            task_registry.clear_request(task_id)

    @staticmethod
    async def _send_cancelled(send, exc: TaskCancelled) -> None:
        """用和 `error_body()` 一样的信封，前端只需要认 `code`。"""
        body = json.dumps(
            {
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "details": exc.details,
                }
            },
            ensure_ascii=False,
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": TaskCancelled.http_status,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("latin-1")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
