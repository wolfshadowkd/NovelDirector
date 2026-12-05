import { useCallback, useEffect, useRef, useState } from "react";

import { api, onTaskStarted } from "../api";
import type { TaskView } from "../types";

/**
 * 右下角的任务面板：现在在跑什么、跑了多久、要不要停。
 *
 * 解决的问题很具体：建书链路里的节点是同步请求，架构那种一次能跑十几分钟。
 * 以前这段时间前端只有一个 `busy` 字符串，除了等没有任何办法；关掉页面请求
 * 是断了，但服务端那个 asyncio 任务还在跑，模型照旧在算。
 *
 * 面板本身不做任何业务判断，只做三件事：轮询、显示、转发「终止」。
 */

/** 有任务在跑时多久刷一次。1 秒足够让「已耗时」看起来是活的，又不至于打爆后端。 */
const POLL_ACTIVE_MS = 1000;

/**
 * 没有任务在跑时多久刷一次。
 *
 * 这个间隔只用来「发现别人起的任务」——本页起的任务会通过 `onTaskStarted`
 * 立刻唤醒面板，不必等这一拍。所以可以放得很慢：10 秒一次，一天也就八千多个
 * 请求，不至于把 `noveldirector.log` 刷满。
 */
const POLL_IDLE_MS = 10000;

/**
 * 被 `onTaskStarted` 唤醒后的「快档」持续时间。
 *
 * 请求发出到后端真正登记任务之间有几十毫秒（要等第一次模型调用），
 * 唤醒时立刻拉一次可能还看不到。快档覆盖这段空窗，避免「点了按钮，
 * 面板 10 秒后才出现」。
 */
const BOOST_MS = 12000;

const isActive = (t: TaskView) => t.status === "running" || t.status === "cancelling";

function fmtElapsed(ms: number): string {
  const total = Math.max(0, Math.round(ms / 1000));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return m > 0 ? `${m} 分 ${String(s).padStart(2, "0")} 秒` : `${s} 秒`;
}

const STATUS_TEXT: Record<TaskView["status"], string> = {
  running: "运行中",
  cancelling: "正在终止…",
  cancelled: "已终止",
  succeeded: "已完成",
  failed: "失败",
};

export function TaskPanel() {
  const [tasks, setTasks] = useState<TaskView[]>([]);
  const [collapsed, setCollapsed] = useState(false);
  const [cancelling, setCancelling] = useState<Record<string, boolean>>({});
  const [notice, setNotice] = useState<string | null>(null);
  const timerRef = useRef<number | null>(null);
  // 轮询期间组件可能卸载；用它挡住「卸载后 setState」的警告。
  const aliveRef = useRef(true);

  /**
   * 最新的任务列表。
   *
   * 必须有这个 ref：轮询循环是一次性的（依赖数组为空），如果直接在 `tick` 里
   * 读 `tasks`，读到的是**首次渲染**时的闭包值（空数组），于是「有任务在跑」
   * 永远判断为 false——实测就是这样，任务跑着但每 6 秒才刷新一次，
   * 「已耗时」一跳跳 6 秒，看着像卡住了。
   */
  const tasksRef = useRef<TaskView[]>([]);
  /** 快档截止时间（`Date.now()` 时间戳）。0 表示不在快档。 */
  const boostUntilRef = useRef(0);

  const applyTasks = useCallback((next: TaskView[]) => {
    tasksRef.current = next;
    setTasks(next);
  }, []);

  const poll = useCallback(async () => {
    try {
      const res = await api.listTasks(true);
      if (!aliveRef.current) return;
      applyTasks(res.tasks);
    } catch {
      // 后端没起来 / 正在重启：面板安静收起，不要在界面上报错——
      // 它只是个辅助面板，不该抢业务错误的位置。
      if (aliveRef.current) applyTasks([]);
    }
  }, [applyTasks]);

  useEffect(() => {
    aliveRef.current = true;
    let stopped = false;
    let timer: number | null = null;

    const tick = async () => {
      if (stopped) return;
      await poll();
      if (stopped || !aliveRef.current) return;
      // 节奏只看「现在有没有任务在跑」和「是不是刚被唤醒」，
      // 两者都从 ref 读，保证拿到的是最新值。
      const fast = tasksRef.current.some(isActive) || Date.now() < boostUntilRef.current;
      timer = window.setTimeout(tick, fast ? POLL_ACTIVE_MS : POLL_IDLE_MS);
      timerRef.current = timer;
    };

    void tick();

    // 作者点了长任务按钮：立刻拉一次，并进入快档。
    // 新任务开始时清掉上一个任务遗留的「已终止」提示, , 它只对被取消的那次调用有意义。
    const off = onTaskStarted(() => {
      if (stopped) return;
      setNotice(null);
      boostUntilRef.current = Date.now() + BOOST_MS;
      if (timer !== null) window.clearTimeout(timer);
      void tick();
    });

    return () => {
      stopped = true;
      aliveRef.current = false;
      off();
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [poll]);

  // 本地秒表：后端 1 秒轮一次，但「已耗时」要看起来在跳，否则像卡住了。
  const [, forceTick] = useState(0);
  const hasActive = tasks.some(isActive);
  useEffect(() => {
    if (!hasActive) return;
    const id = window.setInterval(() => forceTick((n) => n + 1), 1000);
    return () => window.clearInterval(id);
  }, [hasActive]);

  const onCancel = async (task: TaskView) => {
    setCancelling((prev) => ({ ...prev, [task.task_id]: true }));
    setNotice(null);
    try {
      const res = await api.cancelTask(task.task_id);
      setTasks((prev) =>
        prev.map((t) => (t.task_id === task.task_id ? res.task : t)),
      );
      setNotice("已终止。可以直接重新执行——这次不会再空转烧 token。");
    } catch (err) {
      const msg = err instanceof Error ? err.message : "终止失败";
      setNotice(`终止失败：${msg}`);
    } finally {
      setCancelling((prev) => {
        const next = { ...prev };
        delete next[task.task_id];
        return next;
      });
    }
  };

  if (tasks.length === 0) return null;

  const running = tasks.filter(isActive);

  return (
    <div className="task-panel" role="status" aria-live="polite">
      <button
        type="button"
        className="task-panel-head"
        onClick={() => setCollapsed((v) => !v)}
        title={collapsed ? "展开任务面板" : "收起任务面板"}
      >
        <span className="task-panel-dot" data-active={running.length > 0} />
        <span className="task-panel-title">
          {running.length > 0 ? `${running.length} 个任务在跑` : "任务已结束"}
        </span>
        <span className="task-panel-caret">{collapsed ? "▲" : "▼"}</span>
      </button>

      {!collapsed && (
        <div className="task-panel-body">
          {tasks.map((t) => (
            <div key={t.task_id} className="task-row" data-status={t.status}>
              <div className="task-row-main">
                <div className="task-row-label" title={t.label}>
                  {t.label}
                </div>
                <div className="task-row-meta">
                  <span className="task-row-status">{STATUS_TEXT[t.status]}</span>
                  {typeof t.attempt === "number" && t.attempt > 1 && (
                    <span className="task-row-time" style={{ color: "var(--warn)" }}>
                      · 第 {t.attempt} 次尝试
                    </span>
                  )}
                  <span className="task-row-time">· {fmtElapsed(t.elapsed_ms)}</span>
                </div>
                {t.status === "running" && t.last_error && (
                  <div
                    title={t.last_error}
                    style={{
                      fontSize: 11,
                      color: "var(--warn)",
                      marginTop: 2,
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                      whiteSpace: "nowrap",
                    }}
                  >
                    上次失败：{t.last_error}
                  </div>
                )}
              </div>
              {t.status === "running" && (
                <button
                  type="button"
                  className="task-row-cancel"
                  disabled={cancelling[t.task_id]}
                  onClick={() => void onCancel(t)}
                >
                  {cancelling[t.task_id] ? "终止中…" : "终止"}
                </button>
              )}
            </div>
          ))}

          {notice && <div className="task-panel-notice">{notice}</div>}

          {running.length > 0 && (
            <div className="task-panel-hint">
              终止只会打断模型调用，已写入的内容不会回滚。
            </div>
          )}
        </div>
      )}
    </div>
  );
}
