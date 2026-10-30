import { useEffect, useRef, useState } from "react";
import { ApiError, api } from "../api";
import type { Chapter, ChapterVersion, RenderGateReport, ReviewBundle } from "../types";
import { BeatStudio } from "./BeatStudio";
import { Badge, Card, Empty, errorText, formatTime, Progress, Spinner, statusTone } from "./ui";

const DIMENSION_LABEL: Record<string, string> = {
  hook: "钩子",
  emotion_fit: "情绪贴合",
  pacing: "节奏",
  payoff_density: "爽点密度",
  ooc: "人物一致性",
  water: "水分",
  pov: "视角",
  other: "其他",
};

/** 各维度的量表范围与判读口径（PRD 15.10 要求界面标注量表）。 */
const DIMENSION_SCALE: Record<string, { max: number; hint: string }> = {
  hook: { max: 10, hint: "0–10 分，≥7 视为章末有钩子" },
  emotion_fit: { max: 100, hint: "0–100 分" },
  pacing: { max: 100, hint: "0–100 分" },
  payoff_density: { max: 100, hint: "0–100 分" },
  ooc: { max: 100, hint: "0–100 分，越高越不出戏" },
  water: { max: 100, hint: "0–100 分，<60 判注水" },
  pov: { max: 100, hint: "0–100 分" },
};

const HARD_CHECK_LABEL: Record<string, string> = {
  has_content: "正文非空",
  has_beat_map: "拍子映射完整",
  state_version_matches: "状态版本一致",
  chapter_length: "章节字数在平台区间",
  model_degraded: "模型未降级",
};

/**
 * 闸门的 `missing` 是后端给的机读码（`must_happen:0/3`），直接显示作者读不懂。
 * 这里翻成可执行的句子，未知码原样保留以便排查。
 */
function gateMissingText(code: string): string {
  if (code === "session_active") return "导演台还有进行中的会话，需要先收束";
  if (code === "hook_spec") return "章末钩子还没规划";
  if (code.startsWith("structural_completion:")) {
    const [have, need] = code.slice("structural_completion:".length).split("/");
    return `结构完成度不足：当前 ${Math.round(Number(have) * 100)}%，需要 ${Math.round(
      Number(need) * 100,
    )}%`;
  }
  if (code.startsWith("must_happen:")) {
    const [have, total] = code.slice("must_happen:".length).split("/");
    return `关键事件未全覆盖：${have}/${total}`;
  }
  if (code.startsWith("spec_assignment:")) {
    return `${code.slice("spec_assignment:".length)} 条必演状态变化还没分配到拍子`;
  }
  return code;
}

const TEXT_CHECK_LABEL: Record<string, string> = {
  hook_payoff: "规划钩子兑现",
  emotion_fit: "情绪贴合达标",
  pacing: "节奏达标",
};

const STATUS_LABEL: Record<string, string> = {
  outlined: "已大纲",
  directing: "导演中",
  goal_reached: "目标达成",
  ready_to_render: "可渲染",
  rendered: "已渲染",
  reviewing: "校审中",
  fixing: "待修复",
  finalized: "已定稿",
  published: "已发布",
  invalidated: "已失效",
};

export function Manuscript({
  projectId,
  chapter,
  refreshKey,
  onChanged,
  onOpenRollback,
}: {
  projectId: string;
  chapter: Chapter;
  refreshKey: number;
  onChanged: () => void;
  onOpenRollback: () => void;
}) {
  const [mode, setMode] = useState<"prose" | "beat_studio">("prose");
  const [editing, setEditing] = useState(false);
  const [editContent, setEditContent] = useState("");
  const [polishFactsCheck, setPolishFactsCheck] = useState<{
    total_facts: number;
    missing_count: number;
    unverifiable_count: number;
    scope: string;
    missing_facts: Array<{
      beat_id?: string;
      beat_seq?: number;
      scene_seq?: number;
      entity_type?: string;
      field?: string;
      to_value?: unknown;
      needle?: string;
    }>;
    passed: boolean;
  } | null>(null);
  const [versions, setVersions] = useState<ChapterVersion[]>([]);
  const [reviews, setReviews] = useState<ReviewBundle[]>([]);
  /** 渲染闸门的真实结论（FR-DIR-03 / 评审 D3）：缺什么要逐条列出来。 */
  const [gate, setGate] = useState<RenderGateReport | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [content, setContent] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  /** 后台渲染的逐拍进度：`render` 一章要几分钟，不给进度等于假死。 */
  const [renderProgress, setRenderProgress] = useState<{ done: number; total: number } | null>(
    null,
  );
  /** 钩子代码 → 中文标签（章末钩子是读者留存的第一杠杆，不能只显示代码）。 */
  const [hookLabels, setHookLabels] = useState<Record<string, string>>({});
  const aliveRef = useRef(true);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    api
      .craftTaxonomy()
      .then((taxonomy) => {
        if (cancelled) return;
        setHookLabels(
          Object.fromEntries(taxonomy.hooks.map((hook) => [hook.code, hook.label])),
        );
      })
      .catch(() => {
        // 词表只是展示增强，取不到就退回显示代码。
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    setNotice("");
    setError("");
  }, [chapter.id]);

  useEffect(() => {
    let cancelled = false;
    setError("");
    Promise.all([
      api.listVersions(projectId, chapter.id),
      api.listReviews(projectId, chapter.id),
      api.getRenderGate(projectId, chapter.id).catch(() => null),
    ])
      .then(async ([versionRows, reviewRows, gateReport]) => {
        if (cancelled) return;
        setVersions(versionRows);
        setReviews(reviewRows);
        setGate(gateReport);
        const currentVersion = versionRows.find((v) => v.is_current) ?? versionRows[0];
        setSelectedId(currentVersion?.id ?? null);
        if (currentVersion) {
          const full = await api.getVersion(projectId, chapter.id, currentVersion.id);
          if (!cancelled) setContent(full.content ?? "");
        } else {
          setContent("");
        }
      })
      .catch((err) => {
        if (!cancelled) setError(errorText(err));
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, chapter.id, refreshKey, chapter.status]);

  const selected = versions.find((v) => v.id === selectedId) ?? null;
  const current = versions.find((v) => v.is_current) ?? null;
  const latestReview = reviews[0] ?? null;
  const finalized = chapter.status === "finalized" || chapter.status === "published";
  const invalidated = chapter.status === "invalidated";
  // `invalidated` chapters were cascaded away by a rollback: their text is
  // readable history, but nothing may be rendered/reviewed/finalized on them
  // until a new Delta puts the chapter back on the current branch.
  const immutable = finalized || invalidated;

  async function selectVersion(version: ChapterVersion) {
    setSelectedId(version.id);
    setError("");
    try {
      const full = await api.getVersion(projectId, chapter.id, version.id);
      setContent(full.content ?? "");
    } catch (err) {
      setError(errorText(err));
    }
  }

  /**
   * 轮询后台渲染任务，直到成功/失败。pageshow 与标签页切走都不影响：
   * 任务跑在服务端，前端只是观察者。
   */
  async function waitForRender(jobId: string) {
    for (;;) {
      if (!aliveRef.current) return null;
      const job = await api.renderJob(projectId, chapter.id, jobId);
      setRenderProgress({ done: job.beats_done, total: job.beats_total });
      if (job.status === "succeeded") return job;
      if (job.status === "failed" || job.status === "cancelled") {
        throw new Error(job.error ? `渲染失败：${job.error}` : "渲染失败，请重试。");
      }
      await new Promise((resolve) => setTimeout(resolve, 1200));
    }
  }

  async function showRenderedVersion(versionId: string | null) {
    const rows = await api.listVersions(projectId, chapter.id);
    setVersions(rows);
    const target = rows.find((v) => v.id === versionId) ?? rows.find((v) => v.is_current);
    if (!target) return null;
    setSelectedId(target.id);
    const full = await api.getVersion(projectId, chapter.id, target.id);
    setContent(full.content ?? "");
    return target;
  }

  async function runRender(mode: "first" | "rerender") {
    setBusy("render");
    setError("");
    setNotice("");
    setRenderProgress(null);
    try {
      const started = await api.renderInBackground(projectId, chapter.id);
      if (!started.queued) {
        // 命中幂等键：服务端直接回了已有版本，不必再轮询。
        const target = await showRenderedVersion(started.chapter_version?.id ?? null);
        setNotice(
          target
            ? `这次请求命中了幂等键，复用第 ${target.version} 版正文。`
            : "这次请求命中了幂等键，复用了已有渲染结果。",
        );
        onChanged();
        return;
      }
      setNotice(`已开始渲染（共 ${started.beats_total ?? 0} 拍），正在逐拍生成……`);
      const job = await waitForRender(started.render_job_id as string);
      if (!job || !aliveRef.current) return;
      const target = await showRenderedVersion(job.chapter_version_id);
      const degraded = job.degraded
        ? `注意：有 ${job.degraded_beats.length} 拍走了本地降级文案，定稿前必须重新渲染。`
        : "";
      setNotice(
        mode === "first"
          ? `已渲染 ${job.word_count ?? target?.word_count ?? 0} 字。${degraded}`
          : `已生成第 ${target?.version ?? "新"} 版正文，旧版本保留为历史。${degraded}`,
      );
      onChanged();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
      setRenderProgress(null);
    }
  }

  async function render() {
    await runRender("first");
  }

  async function review() {
    setBusy("review");
    setError("");
    setNotice("");
    try {
      const bundle = await api.review(projectId, chapter.id);
      setReviews(await api.listReviews(projectId, chapter.id));
      setNotice(
        bundle.report.passed
          ? `校审通过，总分 ${bundle.report.total_score}。`
          : `校审未通过，总分 ${bundle.report.total_score}，需要修复。`,
      );
      onChanged();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  async function finalize() {
    setBusy("finalize");
    setError("");
    setNotice("");
    try {
      await api.finalize(projectId, chapter.id);
      setNotice("已定稿，并写入 chapter_finalize 状态快照。此章正文与状态不可再改，除非回滚。");
      onChanged();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  async function savePolish() {
    if (!editContent.trim()) return;
    setBusy("polish");
    setError("");
    setNotice("");
    try {
      const res = await api.polishChapter(projectId, chapter.id, {
        content: editContent,
        reason: "创作者直接修改",
      });
      setVersions(await api.listVersions(projectId, chapter.id));
      setSelectedId(res.chapter_version.id);
      setContent(res.chapter_version.content);
      setPolishFactsCheck(res.facts_check);
      setEditing(false);
      const unverifiable =
        res.facts_check.unverifiable_count > 0
          ? `（另有 ${res.facts_check.unverifiable_count} 条事实无可读文本，未参与比对）`
          : "";
      setNotice(
        `已保存为第 v${res.chapter_version.version} 版正文。事实对账通过：${res.facts_check.total_facts} 条预定事实全部保留${unverifiable}。`
      );
      onChanged();
    } catch (err) {
      // FR-REN-05：删改事实的编辑必须被拒（422），逐条列出缺失事实并保持编辑态，
      // 绝不能提示「已保存」——那会让作者以为改动生效了。
      const details =
        err instanceof ApiError && err.status === 422
          ? (err.details as
              | {
                  violations?: Array<Record<string, unknown>>;
                  unverifiable?: Array<Record<string, unknown>>;
                  scope?: string;
                }
              | undefined)
          : undefined;
      if (details && Array.isArray(details.violations)) {
        setPolishFactsCheck({
          total_facts: 0,
          missing_count: details.violations.length,
          unverifiable_count: (details.unverifiable ?? []).length,
          scope: details.scope ?? "document",
          missing_facts: details.violations as never,
          passed: false,
        });
        setError("本次修改删改了本章拍子预定的事实，未保存。请补回下列事实后重新保存。");
        return;
      }
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  async function rerender() {
    await runRender("rerender");
  }

  // 闸门结论以服务端为准：`missing` 是可执行的清单，而不是一句「未达标」。
  const renderBlocked = gate ? !gate.ready : !current && chapter.status === "directing";

  return (
    <div className="manuscript-layout">
      <div className="manuscript-main">
        <Card
          title={`第 ${chapter.chapter_no} 章 · ${chapter.title}`}
          subtitle="正文由 BeatRenderSpec 渲染；改剧情请回到导演台提交 Delta，而不是直接改正文。"
          actions={<Badge tone={statusTone(chapter.status)}>{STATUS_LABEL[chapter.status] ?? chapter.status}</Badge>}
        >
          <div className="stat-row">
            <div className="stat">
              <span className="muted small">正文版本</span>
              <b>{chapter.latest_version ?? "—"}</b>
            </div>
            <div className="stat">
              <span className="muted small">字数</span>
              <b>{chapter.word_count.toLocaleString()}</b>
            </div>
            <div className="stat">
              <span className="muted small">状态版本</span>
              <b>v{chapter.state_version_after ?? "—"}</b>
            </div>
            <div className="stat">
              <span className="muted small">目标达成</span>
              <b>{chapter.goal_reached_at ? "是" : "否"}</b>
            </div>
            {chapter.hook_type && (
              <div className="stat">
                <span className="muted small">章末钩子</span>
                <b>{hookLabels[chapter.hook_type] ?? chapter.hook_type}</b>
              </div>
            )}
          </div>

          {chapter.promised_payoff && (
            <p className="muted small" style={{ marginTop: "-4px" }}>
              本章规划爽点：{chapter.promised_payoff}
            </p>
          )}

          {invalidated && (
            <div className="check-banner check-bad">
              <b>这一章已被回滚失效</b>
              <span>正文版本仍可查看，但当前分支不再引用它。需要重新导演并渲染。</span>
            </div>
          )}

          {renderBlocked && (
            <div className="check-banner check-bad" style={{ marginTop: "12px", marginBottom: "12px" }}>
              <b>⚠️ 渲染闸门未放行</b>
              <span>
                本章大纲推进尚未收束（当前状态: {STATUS_LABEL[chapter.status] ?? chapter.status}）。
                按规范，必须在导演台走完多轮共创推进达成目标（或由作者显式收束）后方可解锁渲染，
                杜绝「正文先行、状态追认」。
              </span>
              {gate && gate.missing.length > 0 && (
                <ul className="gate-missing">
                  {gate.missing.map((item, index) => (
                    <li key={index}>{gateMissingText(item)}</li>
                  ))}
                </ul>
              )}
              {gate && (
                <span className="muted small">
                  结构完成度 {(gate.completion * 100).toFixed(0)}% · 关键事件{" "}
                  {gate.must_happen.covered}/{gate.must_happen.total} · 章末钩子{" "}
                  {gate.hook_planned ? "已规划" : "未规划"}
                </span>
              )}
              {gate?.active_session_id && (
                <span className="muted small">
                  还有进行中的导演会话，请在导演台收束后再回来渲染。
                </span>
              )}
            </div>
          )}

          {gate?.manual_conclude && (
            <p className="notice-box small">
              本章由作者显式收束（完成度保留真实值 {(gate.completion * 100).toFixed(0)}%），
              闸门按「显式越权」放行。
            </p>
          )}

          <div className="action-bar">
            <button
              className="primary"
              onClick={render}
              disabled={busy !== null || immutable || renderBlocked}
              title={renderBlocked ? "需先在导演台完成多轮推进并收束会话后方可渲染" : undefined}
            >
              {busy === "render" ? <Spinner label="渲染中…" /> : current ? "重新渲染" : "渲染正文"}
            </button>
            <button className="ghost" onClick={review} disabled={busy !== null || !current || immutable}>
              {busy === "review" ? <Spinner label="校审中…" /> : "校审"}
            </button>
            <button
              className="ghost"
              onClick={finalize}
              disabled={busy !== null || !current || immutable || !latestReview?.report.passed}
            >
              {busy === "finalize" ? <Spinner label="定稿中…" /> : "定稿"}
            </button>
            {finalized && (
              <button className="ghost danger" onClick={onOpenRollback}>
                要改剧情？去回滚
              </button>
            )}
          </div>

          {error && <p className="error-box">{error}</p>}
          {notice && <p className="notice-box">{notice}</p>}
          {renderProgress && renderProgress.total > 0 && (
            <div style={{ marginTop: "8px" }}>
              <Progress value={(renderProgress.done / renderProgress.total) * 100} />
              <p className="muted small">
                正在渲染第 {Math.min(renderProgress.done + 1, renderProgress.total)} /{" "}
                {renderProgress.total} 拍…
              </p>
            </div>
          )}

          <div
            style={{
              display: "flex",
              gap: "10px",
              marginTop: "16px",
              marginBottom: "16px",
              borderBottom: "1px solid #30363d",
              paddingBottom: "10px",
              alignItems: "center",
            }}
          >
            <button
              className={mode === "prose" ? "primary" : "ghost"}
              onClick={() => {
                setMode("prose");
                setEditing(false);
              }}
              style={{ fontSize: "13px", padding: "6px 14px" }}
            >
              📖 章节正文阅读
            </button>
            <button
              className={mode === "beat_studio" ? "primary" : "ghost"}
              onClick={() => {
                setMode("beat_studio");
                setEditing(false);
              }}
              style={{ fontSize: "13px", padding: "6px 14px" }}
            >
              🎬 拍子工坊与微调 (Beat Studio)
            </button>
            {mode === "prose" && current && !immutable && (
              <button
                className={editing ? "primary" : "ghost"}
                onClick={() => {
                  if (editing) {
                    setEditing(false);
                  } else {
                    setEditContent(content);
                    setEditing(true);
                    setPolishFactsCheck(null);
                  }
                }}
                style={{ fontSize: "13px", padding: "6px 14px", marginLeft: "auto" }}
              >
                {editing ? "👁️ 退出编辑" : "✏️ 润色/直改 (Polish)"}
              </button>
            )}
          </div>

          {polishFactsCheck && !polishFactsCheck.passed && (
            <div className="check-banner check-bad" style={{ marginBottom: "16px" }}>
              <b>⚠️ 修改被拒：删改了本章预定事实（{polishFactsCheck.missing_count} 处）</b>
              <span>
                改字可以，改剧情不行。下列事实在修改后的正文里找不到了，本次修改<strong>未保存</strong>，
                请把它们写回正文后重新保存。
              </span>
              <ul style={{ margin: "6px 0 0 18px", padding: 0, fontSize: "12px" }}>
                {polishFactsCheck.missing_facts.map((item, index) => (
                  <li key={index}>
                    第 {item.beat_seq ?? "?"} 拍 · {item.entity_type ?? "?"}.{item.field ?? "?"}：
                    {String(item.needle ?? item.to_value ?? "")}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {mode === "prose" ? (
            editing ? (
              <div style={{ display: "flex", flexDirection: "column", gap: "12px", marginTop: "12px" }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span className="muted small">
                    💡 创作者正文直改通道：修改后将自动保存为全新正文版本，并执行第二层事实对账（Facts Check）。已定稿后严格只读。
                  </span>
                  <span className="muted small">当前字数: {editContent.length} 字</span>
                </div>
                <textarea
                  rows={18}
                  value={editContent}
                  onChange={(e) => setEditContent(e.target.value)}
                  style={{
                    width: "100%",
                    padding: "12px",
                    backgroundColor: "#0d1117",
                    border: "1px solid #30363d",
                    borderRadius: "6px",
                    color: "#c9d1d9",
                    fontFamily: "monospace",
                    fontSize: "14px",
                    lineHeight: 1.6,
                    resize: "vertical",
                  }}
                />
                <div style={{ display: "flex", gap: "10px", justifyContent: "flex-end" }}>
                  <button className="ghost" onClick={() => setEditing(false)} disabled={busy !== null}>
                    取消
                  </button>
                  <button className="primary" onClick={savePolish} disabled={busy !== null || !editContent.trim()}>
                    {busy === "polish" ? <Spinner label="保存并对账中…" /> : "保存为新版本并对账"}
                  </button>
                </div>
              </div>
            ) : (
              <>
                {selected && !selected.is_current && (
                  <div className="check-banner">
                    <b>正在查看历史版本 v{selected.version}</b>
                    <span>当前版本是 v{current?.version ?? "—"}。历史正文只读。</span>
                  </div>
                )}

                <article className="prose">
                  {content ? (
                    content
                      .split(/\n{2,}/)
                      .filter((paragraph) => paragraph.trim())
                      .map((paragraph, index) => <p key={index}>{paragraph}</p>)
                  ) : (
                    <Empty>还没有正文。先渲染当前状态。</Empty>
                  )}
                </article>
              </>
            )
          ) : (
            <BeatStudio
              projectId={projectId}
              chapterId={chapter.id}
              chapterNo={chapter.chapter_no}
              locked={immutable}
              onUpdated={async () => {
                const versionRows = await api.listVersions(projectId, chapter.id);
                setVersions(versionRows);
                const curr = versionRows.find((v) => v.is_current) ?? versionRows[0];
                if (curr) {
                  setSelectedId(curr.id);
                  const full = await api.getVersion(projectId, chapter.id, curr.id);
                  setContent(full.content ?? "");
                }
                onChanged();
              }}
            />
          )}

          <footer className="manuscript-foot">
            <span className="muted small">
              最后更新 {formatTime(selected?.created_at)}
              {selected ? ` · 基于状态 v${selected.state_version}` : ""}
            </span>
            {current && !immutable && mode === "prose" && (
              <button className="ghost small-btn" onClick={rerender} disabled={busy !== null}>
                再渲染一版
              </button>
            )}
          </footer>
        </Card>
      </div>

      <aside className="manuscript-side">
        <Card title="版本历史" subtitle="每次渲染都保留；仅一个 is_current。">
          {versions.length === 0 ? (
            <Empty>还没有渲染版本。</Empty>
          ) : (
            <ul className="version-list">
              {versions.map((version) => (
                <li key={version.id}>
                  <button
                    className={`version ${version.id === selectedId ? "version-active" : ""}`}
                    onClick={() => selectVersion(version)}
                  >
                    <span>
                      <b>v{version.version}</b>
                      {version.is_current && <Badge tone="good">当前</Badge>}
                    </span>
                    <span className="muted small">
                      {version.word_count.toLocaleString()} 字 · 状态 v{version.state_version}
                    </span>
                    <span className="muted small">{formatTime(version.created_at)}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card
          title="校审"
          subtitle="三层分栏：硬校验（拦截定稿）· 文本校验与问题单（可修）· 七维评分（带量表）。"
        >
          {!latestReview ? (
            <Empty>还没有校审记录。</Empty>
          ) : (
            <>
              <div className="review-head">
                <div className={`score-ring ${latestReview.report.passed ? "ring-good" : "ring-bad"}`}>
                  <b>{Number(latestReview.report.total_score).toFixed(1)}</b>
                  <span>第 {latestReview.report.round} 轮</span>
                </div>
                <div>
                  <Badge tone={latestReview.report.passed ? "good" : "warn"}>
                    {latestReview.report.passed ? "通过" : "未通过"}
                  </Badge>
                  <p className="muted small">
                    硬校验 {latestReview.report.hard_passed ? "通过" : "失败"} ·{" "}
                    {formatTime(latestReview.report.created_at)}
                  </p>
                </div>
              </div>

              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(3, minmax(0, 1fr))",
                  gap: "16px",
                  marginTop: "14px",
                  alignItems: "start",
                }}
              >
                {/* ① 硬校验：不通过则无法定稿 */}
                <section>
                  <h5 className="section-title">① 硬校验</h5>
                  <ul className="plain-list small">
                    {Object.entries(latestReview.report.hard_checks).map(([key, value]) => {
                      const detail =
                        value && typeof value === "object"
                          ? (value as Record<string, unknown>)
                          : null;
                      const isHard = detail ? detail.hard === true : true;
                      const ok = detail
                        ? isHard
                          ? detail.in_range !== false
                          : true
                        : Boolean(value);
                      return (
                        <li key={key}>
                          <span>{ok ? "✅" : "❌"}</span>{" "}
                          {HARD_CHECK_LABEL[key] ?? key}
                          {key === "chapter_length" && detail && (
                            <span className="muted small">
                              {" "}
                              · {String(detail.words)} 字 / 区间 {String(detail.range_min)}–
                              {String(detail.range_max)}（目标 {String(detail.target_words)}）
                            </span>
                          )}
                          {!isHard && <span className="muted small"> · 仅提示</span>}
                        </li>
                      );
                    })}
                  </ul>
                </section>

                {/* ② 文本校验 + 问题单 */}
                <section>
                  <h5 className="section-title">② 文本校验</h5>
                  <ul className="plain-list small">
                    {Object.entries(latestReview.report.text_checks).map(([key, value]) => {
                      if (key === "hook_payoff" && value && typeof value === "object") {
                        const check = value as {
                          planned_hook?: string;
                          present?: boolean;
                          evidence?: string;
                          note?: string;
                        };
                        return (
                          <li key={key}>
                            <span>{check.present ? "✅" : "❌"}</span> 规划钩子兑现
                            {check.planned_hook && (
                              <div className="muted small">规划：{check.planned_hook}</div>
                            )}
                            {check.note && <div className="muted small">{check.note}</div>}
                            {check.evidence && (
                              <div className="muted small">章末：…{check.evidence}</div>
                            )}
                          </li>
                        );
                      }
                      return (
                        <li key={key}>
                          <span>{value ? "✅" : "❌"}</span>{" "}
                          {DIMENSION_LABEL[key] ?? TEXT_CHECK_LABEL[key] ?? key}
                        </li>
                      );
                    })}
                  </ul>
                  {latestReview.issues.length > 0 && (
                    <>
                      <h5 className="section-title">问题单</h5>
                      <ul className="issue-list">
                        {latestReview.issues.map((issue) => (
                          <li key={issue.id}>
                            <Badge tone={issue.severity === "high" ? "bad" : "warn"}>
                              {DIMENSION_LABEL[issue.dimension] ?? issue.dimension}
                            </Badge>
                            <p>{issue.fix_instruction || issue.evidence}</p>
                          </li>
                        ))}
                      </ul>
                    </>
                  )}
                </section>

                {/* ③ 七维评分：每个维度标明量表范围 */}
                <section>
                  <h5 className="section-title">③ 维度评分</h5>
                  <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
                    {Object.entries(latestReview.report.dimensions).map(([key, value]) => {
                      const scale = DIMENSION_SCALE[key] ?? { max: 100, hint: "" };
                      return (
                        <div key={key} title={scale.hint}>
                          <div
                            style={{
                              display: "flex",
                              justifyContent: "space-between",
                              alignItems: "baseline",
                            }}
                          >
                            <span className="muted small">
                              {DIMENSION_LABEL[key] ?? key}
                            </span>
                            <span className="small">
                              <b>{Number(value).toFixed(1)}</b>
                              <span className="muted small"> / {scale.max}</span>
                            </span>
                          </div>
                          <Progress value={(Number(value) / scale.max) * 100} />
                        </div>
                      );
                    })}
                  </div>
                  <p className="muted small" style={{ marginTop: "8px" }}>
                    通过线取自平台配置；钩子为 0–10 量表，其余为 0–100。
                  </p>
                </section>
              </div>

              {reviews.length > 1 && (
                <p className="muted small">共 {reviews.length} 轮校审，上方为最新一轮。</p>
              )}
            </>
          )}
        </Card>

        <Card title="渲染规则">
          <ul className="plain-list small">
            <li>每个 must_enact 的 Delta item 必须恰好有一个 primary Beat。</li>
            <li>校审必须基于当前 is_current 正文版本，且状态版本一致。</li>
            <li>定稿后正文与状态不可改；需要改剧情只能回滚到之前的版本。</li>
          </ul>
        </Card>
      </aside>
    </div>
  );
}
