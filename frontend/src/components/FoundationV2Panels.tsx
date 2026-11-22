import { useEffect, useState } from "react";
import { api } from "../api";
import type {
  CanonEvent,
  DependencyEdge,
  ForeshadowEvidence,
  ForeshadowV2,
  NarrativeSnapshot,
  StaleTarget,
  UnknownItem,
} from "../types";
import { Badge, Card, Empty, errorText, formatTime } from "./ui";

/**
 * 事实层与派生层的只读/裁决面板。
 *
 * 三个页面都在回答同一个问题：「这本书现在到底以什么为准」。
 *
 * - 正典：`canon_events` 是**已提交**事实的语义索引；真正的权威仍是
 *   `state_deltas + delta_items`（append-only）。
 * - 依赖：上游改了之后，哪些下游需要复核。stale 不等于错误，但也不能当没发生。
 * - 未决 / 信号：都是派生索引，可以重建，**永不阻断**提交。
 */

export function CanonPanel({ projectId, refreshKey }: { projectId: string; refreshKey: number }) {
  const [events, setEvents] = useState<CanonEvent[]>([]);
  const [count, setCount] = useState(0);
  const [stale, setStale] = useState<StaleTarget[]>([]);
  const [edges, setEdges] = useState<DependencyEdge[]>([]);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    setError("");
    Promise.all([api.listCanonEvents(projectId, 100), api.getProvenance(projectId, "stale")])
      .then(([canon, provenance]) => {
        if (cancelled) return;
        setEvents(canon.items);
        setCount(canon.count);
        setStale(provenance.stale);
        setEdges(provenance.edges);
      })
      .catch((err) => {
        if (!cancelled) setError(errorText(err));
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, refreshKey]);

  return (
    <div style={{ display: "grid", gap: 12 }}>
      {error && <div className="error-box">{error}</div>}

      <Card title="正典事件" subtitle={`已提交事实 ${count} 条（语义索引，事实权威仍是 Delta 日志）`}>
        {events.length === 0 ? (
          <Empty>还没有已提交的正典事件。</Empty>
        ) : (
          <ol style={{ margin: 0, paddingLeft: 18 }}>
            {events.map((event) => (
              <li key={event.id} style={{ marginBottom: 6 }}>
                <Badge tone="accent">第 {event.chapter_no} 章</Badge>{" "}
                <Badge>{event.event_type}</Badge> {event.description}
                <div className="muted small">
                  {event.story_time ? `故事时间 ${event.story_time} · ` : ""}
                  分支 {event.branch_no} · 循环 {event.loop_iteration}
                  {event.committed_at ? ` · ${formatTime(event.committed_at)}` : ""}
                  {event.knowledge_changes.length > 0
                    ? ` · 认知变化 ${event.knowledge_changes.length} 条`
                    : ""}
                </div>
              </li>
            ))}
          </ol>
        )}
      </Card>

      <Card
        title="上游变更影响"
        subtitle="stale 表示「上游改过、下游需要复核」：不是错误，但不能当成没发生。"
      >
        {stale.length === 0 ? (
          <Empty>没有过期的下游对象。</Empty>
        ) : (
          <ul style={{ margin: 0, paddingLeft: 18 }}>
            {stale.map((item) => (
              <li key={`${item.target_object_type}-${item.target_object_id ?? ""}`}>
                <Badge tone="warn">{item.target_object_type}</Badge> v{item.target_version}
                <ul style={{ paddingLeft: 16 }}>
                  {item.affected_by.map((source, index) => (
                    <li key={index} className="muted small">
                      ← {source.object_type} v{source.version}
                      {source.object_id ? ` (${source.object_id.slice(0, 8)})` : ""}
                      {source.reason ? `：${source.reason}` : ""}
                    </li>
                  ))}
                </ul>
              </li>
            ))}
          </ul>
        )}
      </Card>

      <Card title="依赖边" subtitle="hard / soft / reference；过期状态可追溯。">
        {edges.length === 0 ? (
          <Empty>还没有过期依赖边。</Empty>
        ) : (
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
            <thead>
              <tr>
                <th align="left">上游</th>
                <th align="left">下游</th>
                <th align="left">类型</th>
                <th align="left">状态</th>
              </tr>
            </thead>
            <tbody>
              {edges.map((edge) => (
                <tr key={edge.id}>
                  <td>
                    {edge.source_object_type} v{edge.source_version}
                  </td>
                  <td>
                    {edge.target_object_type} v{edge.target_version}
                  </td>
                  <td>{edge.dependency_type}</td>
                  <td>
                    <Badge tone={edge.validity_status === "stale" ? "warn" : "neutral"}>
                      {edge.validity_status}
                    </Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  );
}

const PRIORITY_LABEL: Record<string, string> = {
  high: "高",
  normal: "中",
  low: "低",
};

const UNKNOWN_TONE: Record<string, "warn" | "good" | "neutral" | "bad"> = {
  open: "warn",
  deferred: "neutral",
  resolved: "good",
  rejected: "bad",
};

export function UnknownPanel({
  projectId,
  refreshKey,
}: {
  projectId: string;
  refreshKey: number;
}) {
  const [items, setItems] = useState<UnknownItem[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<string | null>(null);

  const load = () =>
    api
      .listUnknown(projectId, "open")
      .then((res) => setItems(res.items))
      .catch((err) => setError(errorText(err)));

  useEffect(() => {
    setError("");
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, refreshKey]);

  const refresh = async () => {
    setBusy("refresh");
    setError("");
    try {
      await api.refreshUnknown(projectId);
      await load();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  };

  const decide = async (id: string, status: "resolved" | "deferred" | "rejected") => {
    setBusy(id);
    setError("");
    try {
      await api.resolveUnknown(projectId, id, { status });
      await load();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <Card
      title="未决信息"
      subtitle="派生索引：从 Bible / Contract / Genesis / Planning 扫出来，源改了就自动关闭；不反写源文档。"
      actions={
        <button className="ghost" disabled={busy !== null} onClick={refresh}>
          {busy === "refresh" ? "重建中…" : "重建索引"}
        </button>
      }
    >
      {error && <div className="error-box">{error}</div>}
      {items.length === 0 ? (
        <Empty>没有打开着的未决问题。注意：这不代表全书没有疑问，只代表源文档里没有记录。</Empty>
      ) : (
        <ul style={{ margin: 0, paddingLeft: 0, listStyle: "none", display: "grid", gap: 10 }}>
          {items.map((item) => (
            <li key={item.id} className="delta-box">
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                <Badge tone={item.decision_priority === "high" ? "bad" : "warn"}>
                  {PRIORITY_LABEL[item.decision_priority] ?? item.decision_priority}
                </Badge>
                <Badge>{item.source_object_type}</Badge>
                <Badge tone={UNKNOWN_TONE[item.resolution_status] ?? "neutral"}>
                  {item.resolution_status}
                </Badge>
                {item.field_path && <span className="muted small">{item.field_path}</span>}
                <span className="muted small">v{item.source_version}</span>
              </div>
              <div style={{ marginTop: 4 }}>{item.question}</div>
              {item.impact_scope.length > 0 && (
                <div className="muted small">影响：{item.impact_scope.join(" / ")}</div>
              )}
              <div style={{ display: "flex", gap: 8, marginTop: 6 }}>
                <button
                  className="ghost small"
                  disabled={busy !== null}
                  onClick={() => decide(item.id, "resolved")}
                >
                  已解决
                </button>
                <button
                  className="ghost small"
                  disabled={busy !== null}
                  onClick={() => decide(item.id, "deferred")}
                >
                  稍后再说
                </button>
                <button
                  className="ghost small"
                  disabled={busy !== null}
                  onClick={() => decide(item.id, "rejected")}
                >
                  不是问题
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

const KIND_LABEL: Record<string, string> = {
  thread_progress: "线索推进",
  arc_progress: "剧情弧推进",
  promise_status: "承诺状态",
  tension: "张力",
  emotion_curve: "情绪曲线",
  payoff_status: "兑现状态",
};

const FORESHADOW_STATE_LABEL: Record<string, string> = {
  planned: "已规划",
  planted: "已埋设",
  reinforced: "已强化",
  misdirected: "已误导",
  revealed: "已揭示",
  closed: "已关闭",
  abandoned: "已放弃",
};

const ADVANCE_OPTIONS: Array<{ value: "setup" | "reinforce" | "misdirect" | "reveal" | "payoff" | "abandon"; label: string }> = [
  { value: "setup", label: "埋设" },
  { value: "reinforce", label: "强化" },
  { value: "misdirect", label: "误导" },
  { value: "reveal", label: "揭示" },
  { value: "payoff", label: "兑现" },
  { value: "abandon", label: "放弃" },
];

export function SignalPanel({
  projectId,
  refreshKey,
  chapterId,
}: {
  projectId: string;
  refreshKey: number;
  chapterId?: string | null;
}) {
  const [snapshot, setSnapshot] = useState<NarrativeSnapshot | null>(null);
  const [foreshadows, setForeshadows] = useState<ForeshadowV2[]>([]);
  const [evidence, setEvidence] = useState<Record<string, ForeshadowEvidence[]>>({});
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [newContent, setNewContent] = useState("");
  const [newImportance, setNewImportance] = useState(3);

  useEffect(() => {
    let cancelled = false;
    setError("");
    Promise.all([api.getNarrativeSnapshot(projectId), api.listForeshadowsV2(projectId)])
      .then(([narrative, list]) => {
        if (cancelled) return;
        setSnapshot(narrative);
        setForeshadows(list.items);
      })
      .catch((err) => {
        if (!cancelled) setError(errorText(err));
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, refreshKey]);

  const recompute = async () => {
    setBusy("recompute");
    setError("");
    try {
      await api.recomputeNarrative(projectId);
      setSnapshot(await api.getNarrativeSnapshot(projectId));
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  };

  const planForeshadow = async () => {
    if (!newContent.trim()) return;
    setBusy("plan");
    setError("");
    try {
      await api.planForeshadowV2(projectId, {
        content: newContent.trim(),
        importance: newImportance,
        foreshadow_type: "mystery_clue",
      });
      setNewContent("");
      setForeshadows((await api.listForeshadowsV2(projectId)).items);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  };

  const openEvidence = async (foreshadowId: string) => {
    setBusy(foreshadowId);
    setError("");
    try {
      const res = await api.getForeshadowEvidence(projectId, foreshadowId);
      setEvidence((prev) => ({ ...prev, [foreshadowId]: res.items }));
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  };

  const advance = async (
    foreshadowId: string,
    eventType: "setup" | "reinforce" | "misdirect" | "reveal" | "payoff" | "abandon",
  ) => {
    setBusy(foreshadowId);
    setError("");
    try {
      // 没有证据不许推进：这里把「当前章节」当证据来源，没有章节时直接拒绝。
      if (!chapterId) throw new Error("先在「创作流水线」里选一章：伏笔推进必须有正文证据。");
      await api.advanceForeshadow(projectId, foreshadowId, {
        event_type: eventType,
        chapter_id: chapterId,
        evidence_ref: `chapter:${chapterId}`,
      });
      setForeshadows((await api.listForeshadowsV2(projectId)).items);
      await openEvidence(foreshadowId);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div style={{ display: "grid", gap: 12 }}>
      {error && <div className="error-box">{error}</div>}

      <Card
        title="叙事信号"
        subtitle={`派生看板，永不阻断提交 · 状态版本 ${snapshot?.state_version ?? "—"}`}
        actions={
          <button className="ghost" disabled={busy !== null} onClick={recompute}>
            {busy === "recompute" ? "重算中…" : "重算信号"}
          </button>
        }
      >
        {!snapshot || Object.keys(snapshot.signals).length === 0 ? (
          <Empty>还没有叙事信号；提交章节后会自动派生。</Empty>
        ) : (
          <div style={{ display: "grid", gap: 12 }}>
            {Object.entries(snapshot.signals).map(([kind, signals]) => (
              <div key={kind}>
                <h4 style={{ margin: "0 0 6px" }}>
                  {KIND_LABEL[kind] ?? kind}{" "}
                  <span className="muted small">（{signals.length} 条）</span>
                </h4>
                <ul style={{ margin: 0, paddingLeft: 18 }}>
                  {signals.map((signal, index) => (
                    <li key={`${signal.subject_id}-${index}`}>
                      <span className="muted small">
                        {signal.subject_type ?? "—"}
                        {signal.subject_id ? ` ${signal.subject_id.slice(0, 8)}` : ""}
                      </span>{" "}
                      <code style={{ fontSize: 11 }}>{JSON.stringify(signal.value)}</code>
                      <span className="muted small">
                        {" "}
                        · 来源 {signal.source}
                        {signal.confidence !== null ? ` · 置信 ${signal.confidence}` : ""}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        )}
      </Card>

      <Card title="伏笔证据链" subtitle="没有证据不能推进；每次转移都留一条 foreshadow_event。">
        <div style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 12, flexWrap: "wrap" }}>
          <input
            value={newContent}
            onChange={(event) => setNewContent(event.target.value)}
            placeholder="新增伏笔：例如「钟楼指针倒转」"
            style={{ flex: 1, minWidth: 240 }}
          />
          <label className="small">
            重要度
            <select
              value={newImportance}
              onChange={(event) => setNewImportance(Number(event.target.value))}
              style={{ marginLeft: 4 }}
            >
              {[1, 2, 3, 4, 5].map((value) => (
                <option key={value} value={value}>
                  {value}
                </option>
              ))}
            </select>
          </label>
          <button className="ghost" disabled={busy !== null || !newContent.trim()} onClick={planForeshadow}>
            规划
          </button>
        </div>

        {foreshadows.length === 0 ? (
          <Empty>还没有伏笔。规划期只能创建「已规划」，正文写了才算埋设。</Empty>
        ) : (
          <ul style={{ margin: 0, paddingLeft: 0, listStyle: "none", display: "grid", gap: 10 }}>
            {foreshadows.map((item) => (
              <li key={item.id} className="delta-box">
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                  <Badge tone={item.state === "revealed" || item.state === "closed" ? "good" : "accent"}>
                    {FORESHADOW_STATE_LABEL[item.state] ?? item.state}
                  </Badge>
                  <Badge tone={item.importance >= 4 ? "bad" : "neutral"}>重要度 {item.importance}</Badge>
                  <Badge>{item.foreshadow_type ?? "—"}</Badge>
                  <Badge tone={item.evidence_count > 0 ? "good" : "warn"}>
                    证据 {item.evidence_count}
                  </Badge>
                </div>
                <div style={{ marginTop: 4 }}>{item.content}</div>
                <div className="muted small">
                  埋设章 {item.planted_chapter || "—"} · 生命周期 v{item.lifecycle_version}
                  {item.target_window && Object.keys(item.target_window).length > 0
                    ? ` · 目标窗口 ${JSON.stringify(item.target_window)}`
                    : ""}
                </div>
                <div style={{ display: "flex", gap: 6, marginTop: 6, flexWrap: "wrap" }}>
                  {ADVANCE_OPTIONS.map((option) => (
                    <button
                      key={option.value}
                      className="ghost small"
                      disabled={busy !== null}
                      onClick={() => advance(item.id, option.value)}
                    >
                      {option.label}
                    </button>
                  ))}
                  <button className="ghost small" disabled={busy !== null} onClick={() => openEvidence(item.id)}>
                    查看证据
                  </button>
                </div>
                {evidence[item.id] && (
                  <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
                    {evidence[item.id].map((event) => (
                      <li key={event.id} className="muted small">
                        {formatTime(event.created_at)} · {event.event_type} ·{" "}
                        {event.evidence_ref ?? event.description ?? "—"}
                      </li>
                    ))}
                    {evidence[item.id].length === 0 && <li className="muted small">还没有证据。</li>}
                  </ul>
                )}
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}
