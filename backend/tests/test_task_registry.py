"""长任务登记表：能不能真的停下来。

这一层的价值全在「取消是不是真的生效」上。如果只是把前端按钮点亮、后端照旧
等模型返回，那这个功能等于没做——token 还是烧完了，作者还是等了十几分钟。
所以下面的测试重点在取消路径，而不是 CRUD。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.core import task_registry
from app.core.errors import TaskCancelled


@pytest.fixture(autouse=True)
def clean_registry():
    task_registry.registry._entries.clear()
    task_registry._cancelled_requests.clear()
    yield
    task_registry.registry._entries.clear()
    task_registry._cancelled_requests.clear()


# ---------------------------------------------------------------- 登记与查询


def test_running_task_is_visible_in_snapshot():
    task_registry.begin_task(label="生成叙事架构", method="POST", path="/api/x", task_id="t1")

    views = task_registry.snapshot()

    assert [v["task_id"] for v in views] == ["t1"]
    assert views[0]["status"] == "running"
    assert views[0]["cancellable"] is True


def test_finished_tasks_sort_after_running_ones():
    first = task_registry.begin_task(label="早开始的", method="POST", path="/a", task_id="done")
    task_registry.end_task(first, status="succeeded")
    task_registry.begin_task(label="还在跑的", method="POST", path="/b", task_id="live")

    views = task_registry.snapshot()

    # 面板最上面永远是「现在该看的」
    assert views[0]["task_id"] == "live"
    assert views[1]["status"] == "succeeded"


def test_include_finished_false_hides_completed():
    done = task_registry.begin_task(label="完了", method="POST", path="/a", task_id="done")
    task_registry.end_task(done, status="succeeded")
    task_registry.begin_task(label="在跑", method="POST", path="/b", task_id="live")

    assert [v["task_id"] for v in task_registry.snapshot(include_finished=False)] == ["live"]


# ---------------------------------------------------------------- 取消


@pytest.mark.asyncio
async def test_cancel_cancels_the_underlying_task():
    entry = task_registry.begin_task(label="跑很久", method="POST", path="/x", task_id="t1")
    task = asyncio.create_task(asyncio.sleep(30))
    task_registry.registry.attach(entry, task)
    await asyncio.sleep(0)  # 让 task 真正跑起来

    view = task_registry.cancel("t1")
    assert view is not None
    assert view["status"] == "cancelling"

    with pytest.raises(asyncio.CancelledError):
        await task


def test_cancel_unknown_returns_none():
    assert task_registry.cancel("nope") is None


def test_cancel_is_idempotent():
    entry = task_registry.begin_task(label="x", method="POST", path="/x", task_id="t1")
    task_registry.end_task(entry, status="succeeded")

    view = task_registry.cancel("t1")

    # 连点两下不该报错，也不该把「已完成」改成「已取消」
    assert view is not None
    assert view["status"] == "succeeded"


@pytest.mark.asyncio
async def test_run_cancellable_turns_cancel_into_task_cancelled():
    """作者终止 → 抛 TaskCancelled（业务错误），而不是裸 CancelledError。

    这点很关键：CancelledError 是 BaseException，业务代码的 `except Exception`
    兜不住，会一路穿透到中间件，前端只能看到连接被掐断。
    """
    outer = asyncio.create_task(
        task_registry.run_cancellable(
            asyncio.sleep(30), task_id="t1", label="生成架构"
        )
    )
    await asyncio.sleep(0.05)

    task_registry.cancel("t1")

    with pytest.raises(TaskCancelled):
        await outer


@pytest.mark.asyncio
async def test_outer_cancellation_is_not_reported_as_user_cancel():
    """客户端断开 / 进程退出：原样抛 CancelledError，别伪装成「作者取消」。"""
    outer = asyncio.create_task(
        task_registry.run_cancellable(asyncio.sleep(30), task_id="t1", label="x")
    )
    await asyncio.sleep(0.05)

    outer.cancel()  # 没走 registry.cancel，模拟非用户取消

    with pytest.raises(asyncio.CancelledError):
        await outer


@pytest.mark.asyncio
async def test_cancelled_task_is_not_resurrected_by_a_second_model_call():
    """一个请求里可能调好几次模型（重试、压力包）。第 1 次被终止，第 2 次不许再发。"""
    first = asyncio.create_task(
        task_registry.run_cancellable(asyncio.sleep(30), task_id="t1", label="x")
    )
    await asyncio.sleep(0.05)
    task_registry.cancel("t1")
    with pytest.raises(TaskCancelled):
        await first

    # 同一个 task_id 再来一次
    with pytest.raises(TaskCancelled):
        await task_registry.run_cancellable(asyncio.sleep(0), task_id="t1", label="x")


# ---------------------------------------------------------------- 收尾


def test_finish_does_not_overwrite_cancelled():
    entry = task_registry.begin_task(label="x", method="POST", path="/x", task_id="t1")
    entry.status = "cancelling"
    task_registry.registry.finish_by_id("t1", status="succeeded")

    assert task_registry.get("t1").status == "cancelled"


def test_finish_by_id_marks_plain_success():
    task_registry.begin_task(label="x", method="POST", path="/x", task_id="t1")
    task_registry.finish_by_id("t1", status="succeeded")

    assert task_registry.get("t1").status == "succeeded"


# ---------------------------------------------------------------- 模型网关集成


class _HangingClient:
    """post 永远不返回，模拟「模型正在想」。"""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        #: 被真正发出去了几次。用来证明「终止之后，下一次调用没再发出去」。
        self.calls = 0

    def __call__(self, *args, **kwargs):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, headers=None, json=None):
        self.calls += 1
        self.started.set()
        await asyncio.sleep(60)
        raise AssertionError("不该走到这里：请求应该已经被取消")


@pytest.mark.asyncio
async def test_gateway_registers_the_model_call_and_can_be_cancelled(monkeypatch):
    """端到端：面板能看到这次调用，点终止后调用真的被打断。

    任务 id 现在是**日志条目 id**（不是请求 id）：任务行与日志行是同一个对象，
    所以这里不再断言 id 等于请求头，而是断言「恰好一行、标题来自网关」。
    """
    from app.services import model_gateway as gw

    client = _HangingClient()
    monkeypatch.setattr(gw.httpx, "AsyncClient", client)
    monkeypatch.setattr(
        gw.model_config_manager,
        "get_config",
        lambda: SimpleNamespace(
            provider="local",
            base_url="http://127.0.0.1:8888/v1",
            api_key="",
            timeout=30,
            temperature=0.5,
            max_tokens=8192,
            fallback_to_fake=False,
            thinking_mode="auto",
        ),
    )
    monkeypatch.setattr(
        gw.model_config_manager, "get_model_for_node", lambda node: "Qwen3.6-35B"
    )

    token = task_registry.current_task_id.set("t-gw")
    try:
        running = asyncio.create_task(
            gw.model_gateway.invoke(
                node="onboarding",
                task_name="生成叙事架构",
                messages=[{"role": "user", "content": "给个架构"}],
                max_retries=0,
            )
        )
        await client.started.wait()

        views = task_registry.snapshot()
        assert len(views) == 1
        assert views[0]["status"] == "running"
        assert views[0]["cancellable"] is True
        # 标题来自网关的 task_name，不是前端猜的路径
        assert views[0]["label"] == "生成叙事架构"

        task_registry.cancel(views[0]["task_id"])

        with pytest.raises(TaskCancelled):
            await running
    finally:
        task_registry.current_task_id.reset(token)


@pytest.mark.asyncio
async def test_each_model_call_in_one_request_is_its_own_task(monkeypatch):
    """一次请求里的 N 次调用 = N 个任务（自动巡航就是这样）。

    这是「一个任务一行、不折叠」的前提：粒度是调用，不是请求。
    """
    from app.services import model_gateway as gw

    class _OkClient:
        def __call__(self, *a, **k):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *e):
            return False

        async def post(self, url, headers=None, json=None):
            import httpx

            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "好的"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                },
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(gw.httpx, "AsyncClient", _OkClient())
    monkeypatch.setattr(
        gw.model_config_manager,
        "get_config",
        lambda: SimpleNamespace(
            provider="local",
            base_url="http://127.0.0.1:8888/v1",
            api_key="",
            timeout=30,
            temperature=0.5,
            max_tokens=8192,
            fallback_to_fake=False,
            thinking_mode="auto",
        ),
    )
    monkeypatch.setattr(
        gw.model_config_manager, "get_model_for_node", lambda node: "Qwen3.6-35B"
    )

    token = task_registry.current_task_id.set("t-autopilot")
    try:
        for turn in (1, 2, 3):
            await gw.model_gateway.invoke(
                node="narrator",
                task_name=f"场景执笔渲染 Turn {turn}/3",
                messages=[{"role": "user", "content": "写一句"}],
                max_retries=0,
            )
    finally:
        task_registry.current_task_id.reset(token)

    views = task_registry.snapshot()
    assert len(views) == 3
    assert {v["label"] for v in views} == {
        "场景执笔渲染 Turn 1/3",
        "场景执笔渲染 Turn 2/3",
        "场景执笔渲染 Turn 3/3",
    }
    assert all(v["status"] == "succeeded" for v in views)


@pytest.mark.asyncio
async def test_a_model_call_without_task_header_is_still_visible(monkeypatch):
    """没带 X-Task-Id 也要登记。

    任务粒度是「一次模型调用」，后台渲染、定时任务这类没有请求头的调用
    同样该被看见——以前它们在这张表里是完全隐形的。
    """
    from app.services import model_gateway as gw

    class _OkClient:
        def __call__(self, *a, **k):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *e):
            return False

        async def post(self, url, headers=None, json=None):
            import httpx

            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "好的"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                },
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(gw.httpx, "AsyncClient", _OkClient())
    monkeypatch.setattr(
        gw.model_config_manager,
        "get_config",
        lambda: SimpleNamespace(
            provider="local",
            base_url="http://127.0.0.1:8888/v1",
            api_key="",
            timeout=30,
            temperature=0.5,
            max_tokens=8192,
            fallback_to_fake=False,
            thinking_mode="auto",
        ),
    )
    monkeypatch.setattr(
        gw.model_config_manager, "get_model_for_node", lambda node: "Qwen3.6-35B"
    )

    res = await gw.model_gateway.invoke(
        node="narrator",
        messages=[{"role": "user", "content": "写一句"}],
        max_retries=0,
    )

    assert res.content == "好的"
    views = task_registry.snapshot()
    assert len(views) == 1
    assert views[0]["status"] == "succeeded"
    assert views[0]["cancellable"] is False


# ---------------------------------------------------------------- 路由


@pytest.mark.asyncio
async def test_list_route_reports_running_count():
    from app.api import routes_tasks

    task_registry.begin_task(label="x", method="POST", path="/x", task_id="t1")
    done = task_registry.begin_task(label="y", method="POST", path="/y", task_id="t2")
    task_registry.end_task(done, status="succeeded")

    res = await routes_tasks.list_tasks(user={"id": "u"}, include_finished=True)

    assert res["running"] == 1
    assert {t["task_id"] for t in res["tasks"]} == {"t1", "t2"}


@pytest.mark.asyncio
async def test_cancel_route_without_inflight_call_marks_cancelled_immediately():
    """取消时正好没有模型调用在跑（两次调用之间）→ 直接落成已取消。

    这一格最容易漏：如果只在「有 task 句柄」时才落状态，作者在这 200 毫秒里
    点终止，面板会一直显示运行中，然后下一次模型调用照发不误。
    """
    from app.api import routes_tasks

    task_registry.begin_task(label="x", method="POST", path="/x", task_id="t1")

    res = await routes_tasks.cancel_task("t1", user={"id": "u"})

    assert res["task"]["status"] == "cancelled"


@pytest.mark.asyncio
async def test_cancel_route_404s_for_unknown_task():
    from app.api import routes_tasks
    from app.core.errors import NotFound

    with pytest.raises(NotFound):
        await routes_tasks.cancel_task("nope", user={"id": "u"})


# ---------------------------------------------------------------- 中间件


async def _noop_receive():
    return {"type": "http.request"}


async def _noop_send(message):
    return None


@pytest.mark.asyncio
async def test_middleware_publishes_task_id_to_the_gateway():
    """前端只传 id；中间件负责让它出现在 contextvar 里，网关才读得到。"""
    from app.core.task_middleware import TaskContextMiddleware

    seen: dict[str, object] = {}

    async def app(scope, receive, send):
        seen["tid"] = task_registry.current_task_id.get()

    scope = {"type": "http", "headers": [(b"x-task-id", b"t-abc")]}
    await TaskContextMiddleware(app)(scope, _noop_receive, _noop_send)

    assert seen["tid"] == "t-abc"


@pytest.mark.asyncio
async def test_middleware_leaves_untagged_requests_alone():
    from app.core.task_middleware import TaskContextMiddleware

    seen: dict[str, object] = {}

    async def app(scope, receive, send):
        seen["tid"] = task_registry.current_task_id.get()

    await TaskContextMiddleware(app)({"type": "http", "headers": []}, _noop_receive, _noop_send)

    assert seen["tid"] is None
    assert task_registry.snapshot() == []


@pytest.mark.asyncio
async def test_middleware_closes_the_entry_when_the_request_ends():
    """模型调用正常、但后续步骤抛错时，条目也得落地，不能留幽灵任务。"""
    from app.core.task_middleware import TaskContextMiddleware

    async def app(scope, receive, send):
        task_registry.begin_task(label="x", method="POST", path="/x", task_id="t-abc")

    scope = {"type": "http", "headers": [(b"x-task-id", b"t-abc")]}
    await TaskContextMiddleware(app)(scope, _noop_receive, _noop_send)

    assert task_registry.get("t-abc").status == "succeeded"


@pytest.mark.asyncio
async def test_middleware_turns_cancellation_into_499():
    """取消要变成 499，而不是 500 或「200 + 兜底数据」。

    这一格是端到端实测踩出来的：`volume_plan` 的 `except Exception` 把取消当成
    模型失败，返回了 200 和一份编出来的卷结构。`TaskCancelled` 改成 BaseException
    就是为了穿过这类兜底，最后由这里统一收成 499。
    """
    from app.core.task_middleware import TaskContextMiddleware

    async def app(scope, receive, send):
        # 真实链路上是网关在发请求时登记的，这里手动补上
        task_registry.begin_task(label="x", method="POST", path="/x", task_id="t-abc")
        raise TaskCancelled("任务已被终止", details={"task_id": "t-abc"})

    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "headers": [(b"x-task-id", b"t-abc")]}
    await TaskContextMiddleware(app)(scope, _noop_receive, send)

    start = next(m for m in sent if m["type"] == "http.response.start")
    body = next(m for m in sent if m["type"] == "http.response.body")
    assert start["status"] == 499
    assert b"TASK_CANCELLED" in body["body"]
    # 条目要落成 cancelled，面板才能显示「已终止」
    assert task_registry.get("t-abc").status == "cancelled"


def test_task_cancelled_is_not_swallowed_by_except_exception():
    """这是整个设计的支点：业务层 109 处 `except Exception` 必须放过它。"""
    caught = False
    try:
        try:
            raise TaskCancelled("停")
        except Exception:  # noqa: BLE001 - 就是要在测这个
            caught = True
    except TaskCancelled:
        pass
    assert caught is False


# ---------------------------------------------------------------- 终止的终态与传播


def _patch_gateway(monkeypatch, client):
    from app.services import model_gateway as gw

    monkeypatch.setattr(gw.httpx, "AsyncClient", client)
    monkeypatch.setattr(
        gw.model_config_manager,
        "get_config",
        lambda: SimpleNamespace(
            provider="local",
            base_url="http://127.0.0.1:8888/v1",
            api_key="",
            timeout=30,
            temperature=0.5,
            max_tokens=8192,
            fallback_to_fake=False,
            thinking_mode="auto",
        ),
    )
    monkeypatch.setattr(
        gw.model_config_manager, "get_model_for_node", lambda node: "Qwen3.6-35B"
    )


@pytest.mark.asyncio
async def test_cancel_records_the_call_as_cancelled_with_its_full_input(monkeypatch):
    """终止只掐调用，不掐记录：日志行落「已终止」，输入照旧完整。

    这是把日志改成任务之后最容易踩的坑——为了「让状态变绿」而在取消路径上
    跳过 `log_llm_interaction`，结果那一行的输入输出全空，事后无法复盘
    「它到底在算什么」。
    """
    from app.core import logging as log_module
    from app.services import model_gateway as gw

    log_module._llm_buffer.clear()
    log_module._llm_pending.clear()

    client = _HangingClient()
    _patch_gateway(monkeypatch, client)

    task_name = "生成叙事架构（终止用例）"
    prompt = "把第一章的架构写成三段式，每段含一个转折"
    token = task_registry.current_task_id.set("t-cancel")
    try:
        running = asyncio.create_task(
            gw.model_gateway.invoke(
                node="onboarding",
                task_name=task_name,
                messages=[{"role": "user", "content": prompt}],
                max_retries=0,
            )
        )
        await client.started.wait()
        task_registry.cancel(task_registry.snapshot()[0]["task_id"])
        with pytest.raises(TaskCancelled):
            await running
    finally:
        task_registry.current_task_id.reset(token)

    entries = [e for e in log_module.get_recent_llm_logs(limit=50) if e["task_name"] == task_name]
    assert entries, "被终止的调用必须在日志里留下记录"
    entry = entries[0]
    assert entry["status"] == "CANCELLED"
    assert "终止" in (entry["error"] or "")
    joined = "\n".join(str(m.get("content", "")) for m in entry["input"]["messages"])
    assert prompt in joined, "输入不能因为终止而丢失"


@pytest.mark.asyncio
async def test_cancelling_one_call_stops_the_rest_of_the_request(monkeypatch):
    """终止 = 停整条链。

    任务粒度是调用，所以「已终止」标记必须挂在**请求**上：否则掐掉第 1 次调用，
    第 2 次还会照发，自动巡航会在作者点了终止之后继续往下跑。
    """
    from app.services import model_gateway as gw

    client = _HangingClient()
    _patch_gateway(monkeypatch, client)

    token = task_registry.current_task_id.set("t-chain")
    try:
        first = asyncio.create_task(
            gw.model_gateway.invoke(
                node="director",
                task_name="构思剧情走向 Turn 1/3",
                messages=[{"role": "user", "content": "第一拍"}],
                max_retries=0,
            )
        )
        await client.started.wait()
        task_registry.cancel(task_registry.snapshot()[0]["task_id"])
        with pytest.raises(TaskCancelled):
            await first

        assert client.calls == 1
        with pytest.raises(TaskCancelled):
            await gw.model_gateway.invoke(
                node="narrator",
                task_name="场景执笔渲染 Turn 1/3",
                messages=[{"role": "user", "content": "第二拍"}],
                max_retries=0,
            )
        # 关键断言：第二次调用根本没有发出去
        assert client.calls == 1
    finally:
        task_registry.current_task_id.reset(token)
