"""运行中长任务的登记表。

## 为什么需要它

建书链路里的节点（kernel / contract / architecture / arc_blueprint / volume_plan）
都是**同步 HTTP 请求**：前端 `await` 一次 fetch，服务端 `await` 一次模型调用。
本地模型一次调用 20 秒起步，架构那种大节点能跑十几分钟。这段时间里：

* 前端只有一个 `busy` 字符串，除了等没有别的选择；
* 关掉页面、刷新浏览器，请求是断了，但**服务端那个 asyncio 任务还在跑**，
  模型照旧在算，token 照旧在烧——因为 uvicorn 在客户端断开时并不会取消 handler。

渲染（`render_jobs`）早就有自己的后台任务 + 取消通道，但那只覆盖渲染。

## 做法

**任务粒度 = 一次模型调用**，不是一次 HTTP 请求。id 直接复用日志条目 id
（`begin_llm_call` 的返回值），于是「任务行」和「日志行」是同一个对象：
作者在列表里看到的一行，就是日志里那一行，取消时也能精确落回它。

为什么不是请求级：自动巡航是同一请求里连发的 N 次调用（3 回合 × 导演 + 执笔
+ 审校）。把它算成一个任务，列表里就只有一行、label 停在第一次调用的名字上，
而作者真正想看见的是「第 2 回合执笔」这样的每一步。

中间件（见 `main.py`）看到请求头里带 `X-Task-Id`，就把整个 `call_next` 包成
一个 asyncio task 登记进来——现在这个 id 只作为**请求关联号**，不再决定任务粒度。
取消时直接 `task.cancel()`：CancelledError 会一路传到 `httpx` 的 await 点上，
连接被真正中断，模型端也会收到断开。

## 边界

* 进程内状态。uvicorn 单进程没问题；将来上多 worker 要么换成共享存储，
  要么用 sticky session——但那时 `GET /api/tasks` 也应该按 worker 归属过滤。
* 进程重启后登记表清空。这是对的：任务本来也随进程一起没了。前端轮询拿到
  空列表，面板自动收起，不会留下一个永远转圈的幽灵任务。
* `cancelled` 的条目会保留 `_LINGER_SECONDS` 再清掉，好让前端看到「已终止」
  而不是「凭空消失」——否则用户点完终止，面板一闪就没，像是没生效。
"""

from __future__ import annotations

import asyncio
import contextvars
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

__all__ = [
    "TaskEntry",
    "TaskRegistry",
    "registry",
    "current_task_id",
    "begin_task",
    "end_task",
    "finish_by_id",
    "update_attempt",
    "run_cancellable",
    "snapshot",
    "cancel",
    "get",
    "mark_request_cancelled",
    "is_request_cancelled",
    "clear_request",
]

TaskStatus = Literal["running", "cancelling", "cancelled", "succeeded", "failed"]

#: 取消后条目的保留时长。太短前端来不及轮询到「已终止」，
#: 太长会让面板里堆一排已经结束的任务。
_LINGER_SECONDS = 8.0

#: 当前**请求**的关联 id（来自 `X-Task-Id` 头）。中间件设置，服务层只读。
#: 注意它不是任务 id——任务是调用级的（见上面的「做法」）；这个值只用来把
#: 「同一请求里连发的多次调用」串起来，好在作者终止后把后续调用一起拦住。
#: 用 contextvar 而不是给每个函数加参数：模型网关在调用栈最深处，
#: 为了一个只用于观测与拦截的 id 去改几十个函数签名不值得。
current_task_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "current_task_id", default=None
)

#: 已经被作者终止的**请求**。任务本身是「一次模型调用」粒度的，所以取消一个
#: 任务只能掐掉那一次调用；但作者点「终止」时想停的是**整件事**——自动巡航
#: 是同一请求里连发的 N 次调用，掐掉第 3 次却让第 4 次照发，等于没停。
#:
#: 所以这里额外记一个请求级的「已终止」标记：取消任意一个任务时顺手打上，
#: 同一请求里的后续调用在发出前就会看到它并直接放弃。中间件在请求收尾时清掉，
#: 避免 id 复用时误伤（id 是随机的，但清理仍然必要——这是唯一会长期增长的结构）。
_cancelled_requests: set[str] = set()


def mark_request_cancelled(request_id: str | None) -> None:
    if request_id:
        _cancelled_requests.add(request_id)


def is_request_cancelled(request_id: str | None) -> bool:
    return bool(request_id) and request_id in _cancelled_requests


def clear_request(request_id: str | None) -> None:
    if request_id:
        _cancelled_requests.discard(request_id)


@dataclass
class TaskEntry:
    id: str
    label: str
    #: 发起这次调用的 HTTP 请求 id（`X-Task-Id`）。只用于「作者终止一次调用后，
    #: 同一请求里的后续调用不要再发」，不参与展示——任务本身是调用级的。
    request_id: str = ""
    #: method/path 只用于诊断（面板上不展示）。网关登记任务时并不知道这两个值，
    #: 所以留默认空串——它们不是必填信息，别为了填满字段去伪造。
    method: str = ""
    path: str = ""
    status: TaskStatus = "running"
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float | None = None
    task: asyncio.Task[Any] | None = field(default=None, repr=False)
    error: str | None = None
    #: 当前是第几次尝试（1 起）。重试不新开任务——一行一事，但要让作者看见
    #: 「这是第 2 次，上一次因为什么失败」。
    attempt: int = 1
    #: 上一次尝试的失败原因。运行中时前端拿它拼「正在第 N 次重试：…」。
    last_error: str | None = None

    @property
    def elapsed_ms(self) -> int:
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return int((end - self.started_at) * 1000)

    def to_view(self) -> dict[str, Any]:
        return {
            "task_id": self.id,
            "label": self.label,
            "method": self.method,
            "path": self.path,
            "status": self.status,
            "elapsed_ms": self.elapsed_ms,
            "error": self.error,
            "attempt": self.attempt,
            "last_error": self.last_error,
            # 前端据此决定「能不能点终止」：已经在取消中的不要重复点。
            "cancellable": self.status == "running",
        }


class TaskRegistry:
    """进程内的长任务登记表。

    没有加锁：所有操作都发生在同一个事件循环线程里，中间没有 await 让出点，
    所以不存在并发写。
    """

    def __init__(self) -> None:
        self._entries: dict[str, TaskEntry] = {}

    # -- 生命周期 ---------------------------------------------------------

    def register(
        self,
        *,
        label: str,
        method: str,
        path: str,
        task_id: str | None = None,
        request_id: str = "",
    ) -> TaskEntry:
        tid = task_id or uuid.uuid4().hex
        entry = TaskEntry(
            id=tid, label=label or path, method=method, path=path, request_id=request_id
        )
        self._entries[tid] = entry
        return entry

    def ensure(self, task_id: str, label: str, *, request_id: str = "") -> TaskEntry:
        """按 id 取条目，没有就建。**已经取消的不会被复活**。

        复活是真实的坑：同一个模型调用会重试（`_degrade_payload`），作者在第 1 次
        尝试时点了终止，第 2 次尝试不该接着跑。
        """
        entry = self._entries.get(task_id)
        if entry is None:
            entry = TaskEntry(id=task_id, label=label or task_id, request_id=request_id)
            self._entries[task_id] = entry
        else:
            if label and entry.label in ("", entry.id):
                entry.label = label
            if request_id and not entry.request_id:
                entry.request_id = request_id
        return entry

    def attach(self, entry: TaskEntry, task: asyncio.Task[Any]) -> None:
        entry.task = task

    def update_attempt(
        self, task_id: str, *, attempt: int, last_error: str | None = None
    ) -> None:
        """记录「现在是第几次尝试」以及上一次为什么失败。

        一次尝试失败不等于任务失败——重试还在继续，面板上它仍然是「运行中」，
        只是多一行「第 2 次尝试 · 上次输出被截断」。真正的终态由 `finish` 落。
        """
        entry = self._entries.get(task_id)
        if entry is None:
            return
        entry.attempt = max(1, int(attempt or 1))
        if last_error:
            entry.last_error = last_error

    def finish(self, entry: TaskEntry, *, status: TaskStatus, error: str | None = None) -> None:
        if entry.status == "cancelled" and status != "cancelled":
            # 已经被取消的，别让收尾逻辑改写成 succeeded
            return
        entry.status = status
        entry.error = error
        entry.finished_at = time.monotonic()
        entry.task = None

    def finish_by_id(self, task_id: str, *, status: TaskStatus, error: str | None = None) -> None:
        """请求收尾时调用：条目存在才落状态。中间件用它兜底。"""
        entry = self._entries.get(task_id)
        if entry is not None and entry.status in {"running", "cancelling"}:
            self.finish(
                entry,
                status="cancelled" if entry.status == "cancelling" else status,
                error=error,
            )

    def discard(self, task_id: str) -> None:
        self._entries.pop(task_id, None)

    # -- 查询 -------------------------------------------------------------

    def get(self, task_id: str) -> TaskEntry | None:
        return self._entries.get(task_id)

    def prune(self) -> None:
        """清掉已经结束且过了保留期的条目。每次快照前顺手做。"""
        now = time.monotonic()
        for tid, entry in list(self._entries.items()):
            if entry.status in {"cancelled", "succeeded", "failed"}:
                if entry.finished_at is None or now - entry.finished_at > _LINGER_SECONDS:
                    self._entries.pop(tid, None)

    def snapshot(self, *, include_finished: bool = True) -> list[dict[str, Any]]:
        self.prune()
        views = [
            e.to_view()
            for e in self._entries.values()
            if include_finished or e.status in {"running", "cancelling"}
        ]
        # 正在跑的排前面，其余按开始时间倒序——面板里最上面永远是「现在该看的」。
        views.sort(key=lambda v: (v["status"] not in {"running", "cancelling"}, -v["elapsed_ms"]))
        return views

    # -- 取消 -------------------------------------------------------------

    def cancel(self, task_id: str) -> dict[str, Any] | None:
        """取消一个任务；返回取消后的视图，找不到返回 None。

        状态先落成 `cancelling` 再动 task：前端可能在这一瞬间又轮询一次，
        先让它看到「正在取消」，避免连点。

        同时给这个任务所属的**请求**打上已终止标记：任务只有一次调用，
        但作者想停的是整件事（自动巡航是同一请求里连发的 N 次调用）。
        没有这一步，掐掉第 3 次调用之后第 4 次还会照发。
        """
        entry = self._entries.get(task_id)
        if entry is None:
            return None
        if entry.status != "running":
            # 已经结束的条目：仍然把**请求**标记为已终止。
            # 旧实现直接返回，于是「上一次尝试刚失败、下一次重试还没发出」的那
            # 半秒里点终止等于没点——下一次尝试会照发。任务 id 是链级的，这个
            # 窗口确实存在。
            mark_request_cancelled(entry.request_id)
            return entry.to_view()
        entry.status = "cancelling"
        mark_request_cancelled(entry.request_id)
        task = entry.task
        if task is not None and not task.done():
            task.cancel()
        else:
            # 任务句柄已经没了（请求刚好结束），直接落成已取消
            self.finish(entry, status="cancelled")
        return entry.to_view()


#: 全局单例。名字短，因为调用点很多。
registry = TaskRegistry()


# -- 给路由和中间件用的薄封装 ------------------------------------------------


def begin_task(*, label: str, method: str, path: str, task_id: str | None = None) -> TaskEntry:
    return registry.register(label=label, method=method, path=path, task_id=task_id)


def end_task(entry: TaskEntry, *, status: TaskStatus, error: str | None = None) -> None:
    registry.finish(entry, status=status, error=error)


def ensure_task(task_id: str, label: str, *, request_id: str = "") -> TaskEntry:
    """按 id 取条目，没有就建。网关在每次尝试开始时用它登记「第几次」。"""
    return registry.ensure(task_id, label, request_id=request_id)


def snapshot(*, include_finished: bool = True) -> list[dict[str, Any]]:
    return registry.snapshot(include_finished=include_finished)


def cancel(task_id: str) -> dict[str, Any] | None:
    return registry.cancel(task_id)


def get(task_id: str) -> TaskEntry | None:
    return registry.get(task_id)


def finish_by_id(task_id: str, *, status: TaskStatus, error: str | None = None) -> None:
    registry.finish_by_id(task_id, status=status, error=error)


def update_attempt(
    task_id: str, *, attempt: int, last_error: str | None = None
) -> None:
    registry.update_attempt(task_id, attempt=attempt, last_error=last_error)


async def run_cancellable(
    coro: Any,
    *,
    task_id: str,
    label: str,
    request_id: str | None = None,
) -> Any:
    """把一次模型调用跑在可取消的子任务里。

    这是整个功能的关键一跳。为什么是**子任务**而不是直接 await：

    * 直接 await 的话，取消只能靠调用方（请求）被掐断，那会连带把外层事务撕开；
    * 包成子任务后，`registry.cancel()` 能精确取消这一次 HTTP 调用，CancelledError
      在 `httpx` 的 await 点上抛出，连接真的断开，模型端也会收到。

    取消之后**不往上抛 CancelledError，而是抛 `TaskCancelled`**：业务代码按普通
    异常处理即可（`except Exception` 就能兜住），不必在每个调用点单独处理取消。
    """
    from app.core.errors import TaskCancelled

    def _abort(reason: str) -> None:
        # 协程对象必须关掉，否则日志里会留一条 "coroutine ... was never awaited"，
        # 排查真问题时是纯噪音。
        close = getattr(coro, "close", None)
        if callable(close):
            close()
        raise TaskCancelled(reason, details={"task_id": task_id})

    if is_request_cancelled(request_id):
        # 同一请求里的后续调用：作者已经终止过了，别再发。
        _abort("任务已被终止")

    entry = registry.ensure(task_id, label, request_id=request_id or "")
    if entry.status == "cancelled":
        _abort("任务已被终止")

    task = asyncio.create_task(coro)
    entry.task = task
    try:
        return await task
    except asyncio.CancelledError:
        if entry.status in {"cancelling", "cancelled"}:
            registry.finish(entry, status="cancelled")
            raise TaskCancelled("任务已被终止", details={"task_id": task_id}) from None
        # 不是作者点的（客户端断开 / 进程退出）：原样传播，别伪装成「作者取消」。
        # 但条目得落终态，否则面板上会留下一个永远 running 的幽灵任务。
        registry.finish(entry, status="failed", error="请求被中断（客户端断开或进程退出）")
        if not task.done():
            task.cancel()
        raise
    finally:
        entry.task = None
