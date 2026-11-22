import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type {
  ChapterSpec,
  DeltaDraftView,
  PendingChapter,
  PipelineStatus,
  ValidationIssue,
} from "../types";
import { Badge, Card, Empty, errorText, formatTime, statusTone } from "./ui";

/**
 * 创作流水线工作台：Spec → Delta Draft → 正文 → 提交 Canon。
 *
 * 每一步都能单独重跑，因为真实创作里最常见的不是「从零生成」：
 * 细纲改了一个 Beat 只需要重提取 Delta；Delta 被校验拦住时正文不该重渲染；
 * 正文不满意时已批准的 Delta 不该再跑一遍模型。工作台因此按阶段呈现，
 * 而不是一个不可解释的「一键生成」。
 *
 * blocking 只来自确定性检查（版本过期 / 章节已定稿 / 重复序号…），
 * 模型给出的问题一律是 warning/advisory——这里按 `deterministic` 标出来。
 */

const STAGE_LABEL: Record<string, string> = {
  spec: "细纲",
  draft: "事实草案",
  render: "正文",
  commit: "正典",
};

const RESUME_LABEL: Record<string, string> = {
  spec: "下一步：编译 Chapter Spec",
  draft: "下一步：提取事实草案",
  render: "下一步：渲染正文",
  approve: "下一步：批准并提交草案",
  done: "这一章已经走完",
};

const SEVERITY_TONE: Record<string, "bad" | "warn" | "neutral"> = {
  blocking: "bad",
  warning: "warn",
  advisory: "neutral",
};

interface DraftRow {
  seq: number;
  subject_entity_id: string;
  subject_entity_type: string | null;
  state_domain: string;
  state_path: string;
  operation: string;
  after: string;
  must_present: boolean;
  status: string;
}

function rowsFromDraft(draft: DeltaDraftView): DraftRow[] {
  return draft.items.map((item) => ({
    seq: item.seq,
    subject_entity_id: item.subject_entity_id,
    subject_entity_type: item.subject_entity_type,
    state_domain: item.state_domain,
    state_path: item.state_path,
    operation: item.operation,
    after: item.after_value === null ? "" : JSON.stringify(item.after_value, null, 2),
    must_present: item.must_present,
    status: item.status,
  }));
}

function issueTone(issue: ValidationIssue): "bad" | "warn" | "neutral" {
  if (issue.severity === "blocking") return SEVERITY_TONE.blocking;
  return SEVERITY_TONE[issue.severity] ?? "neutral";
}

export function ArchitectureV2Panel({
  projectId,
  refreshKey,
}: {
  projectId: string;
  refreshKey: number;
}) {
  const [items, setItems] = useState<PendingChapter[]>([]);
  const [chapterId, setChapterId] = useState<string | null>(null);
  const [status, setStatus] = useState<PipelineStatus | null>(null);
  const [draft, setDraft] = useState<DeltaDraftView | null>(null);
  const [spec, setSpec] = useState<ChapterSpec | null>(null);
  const [rows, setRows] = useState<DraftRow[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const loadList = useCallback(async () => {
    const res = await api.getPendingChapters(projectId);
    setItems(res.items);
    setChapterId((current) => current ?? res.items[0]?.chapter_id ?? null);
  }, [projectId]);

  const loadChapter = useCallback(
    async (id: string) => {
      const next = await api.getPipelineStatus(projectId, id);
      setStatus(next);
      if (next.steps.draft.draft_id) {
        const d = await api.getDeltaDraft(projectId, next.steps.draft.draft_id);
        setDraft(d);
        setRows(rowsFromDraft(d));
      } else {
        setDraft(null);
        setRows([]);
      }
      try {
        setSpec(await api.getSpec(projectId, id));
      } catch {
        // 没有 Spec 是正常状态（还没编译），不是错误。
        setSpec(null);
      }
    },
    [projectId],
  );

  useEffect(() => {
    let cancelled = false;
    setError("");
    loadList().catch((err) => {
      if (!cancelled) setError(errorText(err));
    });
    return () => {
      cancelled = true;
    };
  }, [loadList, refreshKey]);

  useEffect(() => {
    if (!chapterId) {
      setStatus(null);
      return;
    }
    let cancelled = false;
    setError("");
    loadChapter(chapterId).catch((err) => {
      if (!cancelled) setError(errorText(err));
    });
    return () => {
      cancelled = true;
    };
  }, [chapterId, loadChapter, refreshKey]);

  const runStage = async (stopAfter: "spec" | "draft" | "render") => {
    if (!chapterId) return;
    setBusy(stopAfter);
    setError("");
    setNotice("");
    try {
      const res = await api.runPipeline(projectId, { chapter_id: chapterId, stop_after: stopAfter });
      if (res.blocked) {
        setNotice(
          `被确定性检查拦住：${res.blocked.blocking_issue_ids.join("、")}。先修草案，正文不会被写出来。`,
        );
      } else {
        setNotice(`${STAGE_LABEL[stopAfter] ?? stopAfter} 已完成。`);
      }
      await loadChapter(chapterId);
      await loadList();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  };

  const saveRows = async () => {
    if (!draft) return;
    setBusy("save");
    setError("");
    try {
      const payload = rows.map((row) => ({
        seq: row.seq,
        subject_entity_id: row.subject_entity_id || null,
        subject_entity_type: row.subject_entity_type,
        state_domain: row.state_domain,
        state_path: row.state_path,
        operation: row.operation,
        after_value: row.after.trim() ? JSON.parse(row.after) : null,
        must_present: row.must_present,
      }));
      const next = await api.updateDeltaDraftItems(projectId, draft.id, payload);
      setDraft(next);
      setRows(rowsFromDraft(next));
      setNotice("草案明细已保存；再次校验请重跑「事实草案」阶段。");
    } catch (err) {
      setError(err instanceof SyntaxError ? `after_value 不是合法 JSON：${err.message}` : errorText(err));
    } finally {
      setBusy(null);
    }
  };

  const approve = async () => {
    if (!draft) return;
    setBusy("approve");
    setError("");
    try {
      const next = await api.approveDeltaDraft(projectId, draft.id);
      setDraft(next);
      setNotice("草案已批准。提交之前正文与事实都还没变。");
      if (chapterId) await loadChapter(chapterId);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  };

  const commit = async () => {
    if (!draft || !chapterId) return;
    setBusy("commit");
    setError("");
    try {
      const res = await api.commitDeltaDraft(projectId, draft.id);
      setNotice(
        `已提交：状态版本 ${String(res.state_version ?? "—")} · 章节版本 ${String(
          (res.chapter_version as { version?: number } | null)?.version ?? "—",
        )}`,
      );
      await loadChapter(chapterId);
      await loadList();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  };

  const blocking = useMemo(
    () => (status?.steps.draft.issues ?? []).filter((issue) => issue.severity === "blocking"),
    [status],
  );

  return (
    <div style={{ display: "grid", gap: 12 }}>
      <Card
        title="章节流水线"
        subtitle="Spec → 事实草案 → 正文 → 正典。每一步都能单独重跑，blocking 只由代码产生。"
        actions={
          <button className="ghost" onClick={() => loadList().catch((err) => setError(errorText(err)))}>
            刷新
          </button>
        }
      >
        {items.length === 0 ? (
          <Empty>还没有章节。</Empty>
        ) : (
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            {items.map((item) => (
              <button
                key={item.chapter_id}
                className={item.chapter_id === chapterId ? "tab tab-active" : "tab"}
                onClick={() => setChapterId(item.chapter_id)}
              >
                第 {item.chapter_no} 章 · {item.title ?? "未命名"}
                {item.validation_status === "blocked" && (
                  <Badge tone="bad">blocking</Badge>
                )}
                {item.spec_status === null && <Badge tone="warn">无细纲</Badge>}
              </button>
            ))}
          </div>
        )}
        {error && <div className="error-box">{error}</div>}
        {notice && <div className="callout">{notice}</div>}
      </Card>

      {!chapterId && <Empty>选一章开始。</Empty>}

      {status && (
        <>
          <Card
            title={`第 ${status.chapter_no} 章 · ${RESUME_LABEL[status.resume_from] ?? status.resume_from}`}
            subtitle={`章节状态 ${status.chapter_status} · 正文 ${
              status.steps.render.word_count ?? 0
            } 字`}
            actions={
              <div className="card-actions">
                <button className="ghost" disabled={busy !== null} onClick={() => runStage("spec")}>
                  {busy === "spec" ? "编译中…" : "① 编译细纲"}
                </button>
                <button
                  className="ghost"
                  disabled={busy !== null || !status.steps.spec.done}
                  onClick={() => runStage("draft")}
                >
                  {busy === "draft" ? "提取中…" : "② 提取事实"}
                </button>
                <button
                  className="ghost"
                  disabled={busy !== null || !status.steps.draft.done || blocking.length > 0}
                  onClick={() => runStage("render")}
                >
                  {busy === "render" ? "渲染中…" : "③ 渲染正文"}
                </button>
                <button
                  className="primary"
                  disabled={
                    busy !== null ||
                    !draft ||
                    draft.status === "committed" ||
                    draft.items.length === 0
                  }
                  onClick={commit}
                >
                  {busy === "commit" ? "提交中…" : "④ 提交正典"}
                </button>
              </div>
            }
          >
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              {(["spec", "draft", "render", "commit"] as const).map((stage) => {
                const step = status.steps[stage];
                return (
                  <Badge
                    key={stage}
                    tone={
                      step.done
                        ? "good"
                        : stage === "draft" && blocking.length > 0
                          ? "bad"
                          : "neutral"
                    }
                  >
                    {STAGE_LABEL[stage]} {step.done ? "✓" : "—"}
                  </Badge>
                );
              })}
              {status.steps.spec.version !== undefined && (
                <Badge tone="accent">Spec v{status.steps.spec.version}</Badge>
              )}
              {draft && <Badge tone={statusTone(draft.status)}>草案 {draft.status}</Badge>}
            </div>

            {(status.steps.spec.problems ?? []).length > 0 && (
              <ul className="callout">
                {(status.steps.spec.problems ?? []).map((item, index) => (
                  <li key={index}>{item}</li>
                ))}
              </ul>
            )}
          </Card>

          {blocking.length > 0 && (
            <Card title="Blocking（代码判定，必须先修）" subtitle="这些不是建议：提交会被拒绝。">
              <ul style={{ margin: 0, paddingLeft: 18 }}>
                {blocking.map((issue) => (
                  <li key={issue.issue_id}>
                    <Badge tone={issueTone(issue)}>{issue.severity}</Badge> [{issue.issue_type}]{" "}
                    {issue.description}
                    {issue.evidence_refs.length > 0 && (
                      <span className="muted small"> · 证据：{issue.evidence_refs.join("、")}</span>
                    )}
                  </li>
                ))}
              </ul>
            </Card>
          )}

          {(status.steps.draft.issues ?? []).some((issue) => issue.severity !== "blocking") && (
            <Card title="模型建议（永不阻断）" subtitle="模型只能出 warning / advisory。">
              <ul style={{ margin: 0, paddingLeft: 18 }}>
                {(status.steps.draft.issues ?? [])
                  .filter((issue) => issue.severity !== "blocking")
                  .map((issue) => (
                    <li key={issue.issue_id}>
                      <Badge tone={issueTone(issue)}>{issue.severity}</Badge> {issue.description}
                    </li>
                  ))}
              </ul>
            </Card>
          )}

          {spec && (
            <Card
              title={`Chapter Spec v${spec.version}`}
              subtitle={`状态 ${spec.status} · ${spec.scenes.length} 场 · 编译来源 ${
                JSON.stringify(spec.compiled_from)
              }`}
              actions={
                spec.status === "draft" ? (
                  <button
                    className="ghost"
                    onClick={() =>
                      api
                        .approveSpec(projectId, spec.chapter_id)
                        .then(setSpec)
                        .catch((err) => setError(errorText(err)))
                    }
                  >
                    批准细纲
                  </button>
                ) : (
                  <Badge tone="good">已批准</Badge>
                )
              }
            >
              <div style={{ display: "grid", gap: 6 }}>
                <div>
                  <b>目标：</b>
                  {spec.direction.goal || "—"}
                </div>
                <div>
                  <b>冲突：</b>
                  {spec.direction.conflict || "—"}
                </div>
                <div>
                  <b>转折：</b>
                  {spec.direction.turning_point || "—"}
                </div>
                <div>
                  <b>钩子：</b>
                  {spec.direction.hook || "—"}
                </div>
                {spec.direction.must_happen.length > 0 && (
                  <div>
                    <b>必须发生：</b>
                    {spec.direction.must_happen.join("；")}
                  </div>
                )}
                {spec.direction.unknown_notes.length > 0 && (
                  <div>
                    <b>未定事项：</b>
                    {spec.direction.unknown_notes.join("；")}
                  </div>
                )}
              </div>

              <ol style={{ marginTop: 12, paddingLeft: 18 }}>
                {spec.scenes.map((scene) => (
                  <li key={scene.scene_key}>
                    <b>
                      场 {scene.seq} · {scene.goal || "—"}
                    </b>
                    <span className="muted small">
                      {" "}
                      冲突 {scene.conflict || "—"} · 结果 {scene.outcome}
                      {scene.location_name ? ` · 地点 ${scene.location_name}` : ""}
                    </span>
                    <ul style={{ paddingLeft: 16 }}>
                      {scene.beats.map((beat) => (
                        <li key={beat.beat_key}>
                          <Badge tone="accent">{beat.beat_type}</Badge> {beat.description}
                        </li>
                      ))}
                    </ul>
                  </li>
                ))}
              </ol>
            </Card>
          )}

          {draft && (
            <Card
              title={`事实草案 · ${draft.items.length} 条`}
              subtitle={`期望状态版本 ${draft.expected_state_version} · 分支 ${draft.branch_no} · 循环 ${draft.loop_iteration}`}
              actions={
                <div className="card-actions">
                  <button className="ghost" disabled={busy !== null} onClick={saveRows}>
                    {busy === "save" ? "保存中…" : "保存明细"}
                  </button>
                  <button
                    className="primary"
                    disabled={busy !== null || draft.status !== "draft"}
                    onClick={approve}
                  >
                    {draft.status === "draft" ? "批准草案" : `已 ${draft.status}`}
                  </button>
                </div>
              }
            >
              {rows.length === 0 && <Empty>草案里没有明细：重新提取，或回到细纲补 Beat。</Empty>}

              {rows.map((row, index) => (
                <div key={`${row.seq}-${index}`} className="delta-box" style={{ marginBottom: 10 }}>
                  <div className="delta" style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                    <Badge tone="accent">#{row.seq}</Badge>
                    <Badge>{row.state_domain}</Badge>
                    <span>{row.state_path}</span>
                    <Badge tone="warn">{row.operation}</Badge>
                    {row.subject_entity_type && <Badge>{row.subject_entity_type}</Badge>}
                    <label className="small">
                      <input
                        type="checkbox"
                        checked={row.must_present}
                        onChange={(event) => {
                          const copy = [...rows];
                          copy[index] = { ...row, must_present: event.target.checked };
                          setRows(copy);
                        }}
                      />{" "}
                      必须出现
                    </label>
                    <button
                      className="ghost small"
                      title="删除这条明细"
                      onClick={() => setRows(rows.filter((_, i) => i !== index))}
                    >
                      删除
                    </button>
                  </div>
                  <textarea
                    value={row.after}
                    rows={2}
                    onChange={(event) => {
                      const copy = [...rows];
                      copy[index] = { ...row, after: event.target.value };
                      setRows(copy);
                    }}
                    style={{ width: "100%", marginTop: 6, fontFamily: "monospace", fontSize: 12 }}
                  />
                </div>
              ))}

              {draft.unresolved_changes.length > 0 && (
                <div className="callout">
                  未决议变更 {draft.unresolved_changes.length} 条：提交前需要写清它们的目标状态。
                </div>
              )}
            </Card>
          )}

          {status.chapter_text && (
            <Card title="当前正文" subtitle={`${status.chapter_text.length} 字`}>
              <pre style={{ whiteSpace: "pre-wrap", margin: 0, maxHeight: 360, overflow: "auto" }}>
                {status.chapter_text}
              </pre>
            </Card>
          )}

          {status.steps.commit.done && (
            <Card title="正典已提交">
              <div className="small muted">
                Delta {status.steps.commit.delta_id || "—"} · 状态版本{" "}
                {status.steps.commit.state_version ?? "—"}
              </div>
            </Card>
          )}
        </>
      )}
    </div>
  );
}

/** 校验历史：先看最近一次，再往下翻。 */
export function ValidationHistoryPanel({ projectId }: { projectId: string }) {
  const [items, setItems] = useState<Array<Record<string, unknown>>>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [issues, setIssues] = useState<ValidationIssue[]>([]);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    setError("");
    api
      .listValidations(projectId, 20)
      .then((res) => {
        if (!cancelled) setItems(res.items as unknown as Array<Record<string, unknown>>);
      })
      .catch((err) => {
        if (!cancelled) setError(errorText(err));
      });
    return () => {
      cancelled = true;
    };
  }, [projectId]);

  const open = (runId: string) => {
    setSelected(runId);
    api
      .getValidation(projectId, runId)
      .then((run) => setIssues(run.issues ?? []))
      .catch((err) => setError(errorText(err)));
  };

  return (
    <Card title="校验历史" subtitle="blocking 由代码计算；模型问题一律压到 warning 以下。">
      {error && <div className="error-box">{error}</div>}
      {items.length === 0 ? (
        <Empty>还没有校验记录。</Empty>
      ) : (
        <ul style={{ margin: 0, paddingLeft: 18 }}>
          {items.map((item) => (
            <li key={String(item.id)}>
              <button className="ghost" onClick={() => open(String(item.id))}>
                {String(item.target_object_type)} · {String(item.overall_status)}
              </button>
              <span className="muted small">
                {" "}
                {formatTime(String(item.created_at ?? ""))} ·{" "}
                {(item.blocking_issue_ids as string[] | undefined)?.length ?? 0} blocking
              </span>
            </li>
          ))}
        </ul>
      )}
      {selected && issues.length > 0 && (
        <ul style={{ marginTop: 12, paddingLeft: 18 }}>
          {issues.map((issue) => (
            <li key={issue.issue_id}>
              <Badge tone={issueTone(issue)}>{issue.severity}</Badge> [{issue.issue_type}]{" "}
              {issue.description}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
