import { useEffect, useState } from "react";
import { api } from "../api";
import type { Sandbox, SandboxView } from "../types";
import { Badge, Card, Empty, errorText, Spinner } from "./ui";

/**
 * 「沙盒舞台」页：现在场上有什么局势。
 *
 * 交互式共创不规划「第几章发生什么」。这一页回答四个问题：
 *
 *   1. 主角此刻被困在哪（边界）；
 *   2. 满足什么才能出去（出口条件）；
 *   3. 场上哪几方在抢同一个东西，它们会怎么反制（在场势力）；
 *   4. 哪只钟不等人、路上藏着哪些可被发现的异常（时钟 / 线索 / 触发器）。
 *
 * 页面上没有「第 N 章必须发生」的位置：那是剧情规划，属于旧蓝图，不是舞台。
 */

function ClockBar({ step, total, kind }: { step: number; total: number; kind: string }) {
  const ratio = total > 0 ? Math.max(0, Math.min(1, step / total)) : 0;
  const tone = kind === "countdown" ? (ratio <= 0.25 ? "var(--bad)" : "var(--warn)") : "var(--good)";
  return (
    <span className="sandbox-clock-bar" aria-hidden>
      {Array.from({ length: total }).map((_, index) => (
        <span
          key={index}
          className="sandbox-clock-pip"
          style={{ background: index < step ? tone : "transparent", borderColor: tone }}
        />
      ))}
    </span>
  );
}

function SandboxBody({ sandbox }: { sandbox: Sandbox }) {
  const running = sandbox.clocks.filter((clock) => !clock.spent);
  const spent = sandbox.clocks.filter((clock) => clock.spent);

  return (
    <div style={{ display: "grid", gap: 14 }}>
      <div className="live-facts">
        <div className="live-fact">
          <span className="live-fact-label">边界</span>
          <div className="live-fact-body">{sandbox.boundary || "（未写：这一关拦不住跑飞）"}</div>
        </div>
        <div className="live-fact">
          <span className="live-fact-label">出口条件</span>
          <div className="live-fact-body">
            {sandbox.exit_condition || "（开放沙盒：何时离开由作者决定）"}
          </div>
        </div>
      </div>

      <div>
        <h4 className="section-title">时钟（不等人）</h4>
        {running.length === 0 ? (
          <div className="muted small">
            {spent.length === 0 ? "（还没有时钟）" : "所有时钟都已到期或填满。"}
          </div>
        ) : (
          <div className="live-facts">
            {running.map((clock) => (
              <div className="live-fact" key={clock.clock_id}>
                <span className="live-fact-label">
                  {clock.kind === "countdown" ? "倒计时" : "推进"}
                </span>
                <div className="live-fact-body">
                  <div className="sandbox-clock-head">
                    <b>{clock.name}</b>
                    <ClockBar step={clock.step} total={clock.total_steps} kind={clock.kind} />
                    <span className="muted small">
                      {clock.kind === "countdown" ? "剩" : ""} {clock.step}/{clock.total_steps}
                    </span>
                  </div>
                  {clock.visible_signal && (
                    <div className="muted small">读者看到的信号：{clock.visible_signal}</div>
                  )}
                  {clock.ticks_on.length > 0 && (
                    <div className="muted small">推进会走格：{clock.ticks_on.join("、")}</div>
                  )}
                  {clock.on_expire && (
                    <div className="muted small sandbox-danger">
                      {clock.kind === "countdown" ? "到期" : "填满"}：{clock.on_expire}
                    </div>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      <div>
        <h4 className="section-title">在场势力</h4>
        {sandbox.active_forces.length === 0 ? (
          <Empty>暂无在场势力。</Empty>
        ) : (
          <div className="sandbox-forces">
            {sandbox.active_forces.map((force) => (
              <article className="sandbox-force" key={force.force_id}>
                <header>
                  <b>{force.name || force.force_id}</b>
                  <span className="muted small">{force.force_id}</span>
                </header>
                <dl className="kv small">
                  <dt>欲望</dt>
                  <dd>{force.want || "—"}</dd>
                  <dt>反制</dt>
                  <dd>{force.behavior || "—"}</dd>
                  <dt>弱点</dt>
                  <dd>{force.weakness || "—"}</dd>
                </dl>
              </article>
            ))}
          </div>
        )}
      </div>

      <div>
        <h4 className="section-title">线索（可被发现，也可被错过）</h4>
        {sandbox.clue_pool.length === 0 ? (
          <div className="muted small">（还没有预埋线索）</div>
        ) : (
          <div className="live-facts">
            {sandbox.clue_pool.map((clue) => (
              <div className="live-fact" key={clue.clue_id}>
                <span className="live-fact-label">
                  {clue.found ? "✓ 已发现" : clue.converted_to ? "↗ 已转化" : "未发现"}
                </span>
                <div className="live-fact-body">
                  <div>
                    <b>{clue.surface}</b>
                  </div>
                  <div className="muted small">查到会知道：{clue.reveals}</div>
                  <div className="muted small">
                    发现方式：{clue.discoverable_by.join("、") || "—"}
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      <div>
        <h4 className="section-title">触发器（状态满足才发生）</h4>
        {sandbox.triggers.length === 0 ? (
          <div className="muted small">（还没有触发器）</div>
        ) : (
          <div className="live-facts">
            {sandbox.triggers.map((trigger) => (
              <div className="live-fact" key={trigger.trigger_id}>
                <span className="live-fact-label">
                  {trigger.fired ? "已触发" : "待触发"}
                </span>
                <div className="live-fact-body">
                  <div>
                    <b>{trigger.name || trigger.trigger_id}</b>
                  </div>
                  <div className="muted small">
                    条件：
                    {trigger.when
                      .map((cond) => `${cond.kind}:${cond.key} ${cond.op} ${String(cond.value)}`)
                      .join(" 且 ")}
                  </div>
                  <div className="muted small">结果：{trigger.then}</div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

export function SandboxPanel({
  projectId,
  refreshKey,
}: {
  projectId: string;
  refreshKey: number;
}) {
  const [view, setView] = useState<SandboxView | null>(null);
  const [draft, setDraft] = useState<Sandbox | null>(null);
  const [problems, setProblems] = useState<string[]>([]);
  const [busy, setBusy] = useState<"" | "design" | "confirm">("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const reload = () => {
    setLoading(true);
    api
      .getSandbox(projectId)
      .then(setView)
      .catch((err) => setError(errorText(err)))
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    let cancelled = false;
    setError("");
    setLoading(true);
    api
      .getSandbox(projectId)
      .then((data) => {
        if (!cancelled) setView(data);
      })
      .catch((err) => {
        if (!cancelled) setError(errorText(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, refreshKey]);

  async function design() {
    setBusy("design");
    setError("");
    try {
      const result = await api.designSandbox(projectId, {});
      setDraft(result.sandbox);
      setProblems(result.problems ?? []);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy("");
    }
  }

  async function confirm(sandbox: Sandbox) {
    setBusy("confirm");
    setError("");
    try {
      await api.confirmSandbox(projectId, { sandbox, replace_current: true });
      setDraft(null);
      setProblems([]);
      reload();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy("");
    }
  }

  if (loading && !view) return <Spinner label="读取舞台…" />;
  if (error && !view) return <Empty>{error}</Empty>;
  if (!view) return null;

  const current = view.sandbox;

  return (
    <div style={{ display: "grid", gap: 12 }}>
      {error && <div className="check-banner check-bad">{error}</div>}

      {draft ? (
        <Card
          title="舞台草案"
          subtitle="这是一份草案，还没写进这本书。确认后导演台会按这个局势推演。"
          actions={
            <div style={{ display: "flex", gap: 8 }}>
              <button className="primary" onClick={() => confirm(draft)} disabled={busy !== ""}>
                {busy === "confirm" ? "确认中…" : "✓ 确认这个舞台"}
              </button>
              <button className="ghost" onClick={design} disabled={busy !== ""}>
                重新设计
              </button>
            </div>
          }
        >
          {problems.length > 0 && (
            <div className="check-banner check-warn">
              <b>舞台自检提示</b>
              <span>{problems.join("；")}</span>
            </div>
          )}
          <SandboxBody sandbox={draft} />
        </Card>
      ) : current ? (
        <Card
          title={current.name || "当前舞台"}
          subtitle="导演台只在这块舞台的边界内找不同的路；离开舞台由出口条件决定，不由章号决定。"
          actions={
            <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
              <Badge tone="good">进行中</Badge>
              <Badge tone="neutral">#{current.seq_no}</Badge>
              <button className="ghost" onClick={design} disabled={busy !== ""}>
                {busy === "design" ? "设计中…" : "设计下一个舞台"}
              </button>
            </div>
          }
        >
          <SandboxBody sandbox={current} />
        </Card>
      ) : (
        <Card
          title="沙盒舞台"
          subtitle="这本书还没有舞台：导演台目前按章节目标推演，没有「这一关走不出去」的边界。"
          actions={
            <button className="primary" onClick={design} disabled={busy !== ""}>
              {busy === "design" ? "设计中…" : "设计当前舞台"}
            </button>
          }
        >
          <div className="muted small" style={{ lineHeight: 1.7 }}>
            舞台只描述「现在场上有什么」：主角被困在哪、满足什么才能出去、谁在抢同一个东西、
            哪只钟不等人。它不写「第几章发生什么」，也不会替作者决定剧情走向。
          </div>
        </Card>
      )}

      {view.history.length > 0 && (
        <Card title="走过的舞台" subtitle="换舞台时旧舞台保留，供回滚与追溯。">
          <div className="live-panel">
            <div className="live-items">
              {view.history.map((item) => (
                <div className="live-item" key={item.id}>
                  <div className="live-item-main">
                    <b>
                      #{item.seq_no} {item.name}
                    </b>
                    <div className="live-item-note muted small">{item.exit_condition || "（开放）"}</div>
                  </div>
                  <div className="live-item-meta">
                    {item.status === "active" ? "进行中" : item.status === "exited" ? "已离开" : "已退休"}
                  </div>
                </div>
              ))}
            </div>
          </div>
        </Card>
      )}
    </div>
  );
}
