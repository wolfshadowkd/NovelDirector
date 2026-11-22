import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api } from "../api";
import type {
  Chapter,
  ChapterExecutionContextView,
  ForeshadowState,
  NarrativeArc,
  StateView,
  WorkingStateResponse,
} from "../types";
import { Badge, Card, Empty, errorText, Spinner } from "./ui";

const TYPE_LABEL: Record<string, string> = {
  advance_main: "推进主线",
  character_growth: "角色成长",
  conflict_escalation: "冲突升级",
  foreshadow: "伏笔",
  relief_humor: "调节",
  reversal: "反转",
};

const TYPE_TONE: Record<string, "accent" | "good" | "warn" | "bad" | "neutral"> = {
  advance_main: "accent",
  character_growth: "good",
  conflict_escalation: "warn",
  reversal: "bad",
};

/** FR-ONB-08 三档篇幅。文案只描述叙事密度，具体字数由平台区间反推。 */
const PRESET_LABEL: Record<string, string> = {
  compact: "紧凑",
  standard: "标准",
  rich: "铺陈",
};

const PRESET_HINT: Record<string, string> = {
  compact: "动作与信息优先，删掉冗余铺陈",
  standard: "动作、对话与必要细节兼顾",
  rich: "允许环境烘托与心理层次铺展",
};

function parseMustHappen(raw: Chapter["must_happen"]): string[] {
  if (!raw) return [];
  if (Array.isArray(raw)) return raw.map(String);
  try {
    const parsed = JSON.parse(String(raw));
    return Array.isArray(parsed) ? parsed.map(String) : [String(raw)];
  } catch {
    return [String(raw)];
  }
}

/** FR-DIR-10：伏笔到期提醒（逾期 / 临近），左栏常驻。 */
function foreshadowAlerts(state: StateView | null, chapterNo: number) {
  if (!state) return { overdue: [] as ForeshadowState[], soon: [] as ForeshadowState[] };
  const open = (state.foreshadows ?? []).filter((f) =>
    ["planted", "reinforced", "misdirected"].includes(f.state),
  );
  const overdue = open.filter(
    (f) => f.reveal_window_end != null && f.reveal_window_end < chapterNo,
  );
  const soon = open.filter(
    (f) =>
      f.reveal_window_end != null &&
      f.reveal_window_end >= chapterNo &&
      f.reveal_window_end <= chapterNo + 1,
  );
  return { overdue, soon };
}

export function DirectorDesk({
  projectId,
  chapter,
  onChanged,
  onOpenManuscript,
}: {
  projectId: string;
  chapter: Chapter;
  stateVersion?: number;
  onChanged: () => void;
  onOpenManuscript: () => void;
}) {
  const [stateView, setStateView] = useState<StateView | null>(null);
  const [presetBusy, setPresetBusy] = useState(false);
  const [localNotice, setLocalNotice] = useState("");
  const [arcs, setArcs] = useState<NarrativeArc[]>([]);
  const [workingState, setWorkingState] = useState<WorkingStateResponse | null>(null);
  const [finalizing, setFinalizing] = useState(false);

  // ==================== Execution Tier v3.0 State ====================
  const [execCtx, setExecCtx] = useState<ChapterExecutionContextView | null>(null);
  const [execLoading, setExecLoading] = useState(false);
  const [execError, setExecError] = useState<string | null>(null);
  const [execBusy, setExecBusy] = useState<string | null>(null);
  const [actorPreviews, setActorPreviews] = useState<Record<string, string>>({});
  const [actorBusy, setActorBusy] = useState<Record<string, boolean>>({});
  const inFlightRef = useRef(false);

  const loadExecutionContext = useCallback(async () => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    setExecLoading(true);
    setExecError(null);
    try {
      const ctx = await api.getExecutionContext(projectId, chapter.id);
      setExecCtx(ctx);
    } catch (err) {
      const msg = errorText(err);
      console.warn("加载执行上下文失败:", err);
      setExecError(msg);
    } finally {
      inFlightRef.current = false;
      setExecLoading(false);
    }
  }, [projectId, chapter.id]);

  useEffect(() => {
    void loadExecutionContext();
  }, [loadExecutionContext]);

  async function handleRefreshOptions() {
    setExecBusy("options");
    try {
      const opts = await api.generateExecutionTurnOptions(projectId, chapter.id, true);
      setExecCtx((prev) => (prev ? { ...prev, current_options: opts } : null));
    } catch (err) {
      setLocalNotice(errorText(err));
    } finally {
      setExecBusy(null);
    }
  }

  async function handleActorPreview(optionId: string) {
    setActorBusy((prev) => ({ ...prev, [optionId]: true }));
    try {
      const res = await api.actorPreviewTurn(projectId, chapter.id, optionId);
      setActorPreviews((prev) => ({ ...prev, [optionId]: res.preview_dialogue_and_action }));
    } catch (err) {
      setLocalNotice(errorText(err));
    } finally {
      setActorBusy((prev) => ({ ...prev, [optionId]: false }));
    }
  }

  async function handleSelectAndRender(optionId: string) {
    setExecBusy(`render-${optionId}`);
    try {
      const nextCtx = await api.selectAndRenderTurn(projectId, chapter.id, { option_id: optionId });
      setExecCtx(nextCtx);
      onChanged();
    } catch (err) {
      setLocalNotice(errorText(err));
    } finally {
      setExecBusy(null);
    }
  }

  async function handleRunAutopilot() {
    setExecBusy("autopilot");
    try {
      const autoRes = await api.runAutopilot(projectId, chapter.id, { max_edits: 1 });
      setLocalNotice(
        `🚀 自动巡航已完成本章全部推演！共推进 ${autoRes.turns_executed} 回合，正文已达 ${autoRes.final_word_count} 字。`
      );
      await loadExecutionContext();
      onChanged();
    } catch (err) {
      setLocalNotice(errorText(err));
    } finally {
      setExecBusy(null);
    }
  }

  async function handleFinalizeGate() {
    setExecBusy("gate");
    try {
      const finalCtx = await api.finalizeChapterGate(projectId, chapter.id, 1);
      setExecCtx(finalCtx);
      onChanged();
    } catch (err) {
      setLocalNotice(errorText(err));
    } finally {
      setExecBusy(null);
    }
  }

  async function handleCommitRollover() {
    setExecBusy("commit");
    try {
      const commCtx = await api.commitAndRolloverChapter(projectId, chapter.id);
      setExecCtx(commCtx);
      setLocalNotice("✅ 本章终稿状态已对账并提交！已封印 Canon 快照，成功推进跨章起跑线。");
      onChanged();
    } catch (err) {
      setLocalNotice(errorText(err));
    } finally {
      setExecBusy(null);
    }
  }

  async function handleFinalize() {
    if (
      !window.confirm(
        "确认定稿本章？本章所有沙盒暂存状态将原子合并提交入正典 (Canon State)，不可回滚。"
      )
    ) {
      return;
    }
    setFinalizing(true);
    try {
      const res = await api.finalizeChapterAtomic(projectId, chapter.id);
      setLocalNotice(
        `本章已定稿！已原子合并提交 ${res.committed_deltas?.length || 0} 项变更至正典。`
      );
      onChanged();
      const ws = await api.getWorkingState(projectId, chapter.id);
      setWorkingState(ws);
    } catch (err) {
      setLocalNotice(errorText(err));
    } finally {
      setFinalizing(false);
    }
  }

  useEffect(() => {
    let cancelled = false;
    api
      .getState(projectId)
      .then((data) => {
        if (!cancelled) setStateView(data);
      })
      .catch(() => undefined);
    api
      .listArcs(projectId, "active")
      .then((data) => {
        if (!cancelled) setArcs(data || []);
      })
      .catch(() => {
        if (!cancelled) setArcs([]);
      });
    api
      .getWorkingState(projectId, chapter.id)
      .then((data) => {
        if (!cancelled) setWorkingState(data);
      })
      .catch(() => {
        if (!cancelled) setWorkingState(null);
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, chapter.id]);

  const mustHappen = useMemo(() => parseMustHappen(chapter.must_happen), [chapter.must_happen]);
  const coveredMap = useMemo(() => {
    const map = new Map<string, boolean>();
    for (const item of chapter.completion_detail?.must_happen ?? []) {
      map.set(item.item, item.covered);
    }
    return map;
  }, [chapter.completion_detail]);
  const coveredCount = mustHappen.filter((item) => coveredMap.get(item)).length;
  const structural = Number(chapter.structural_completion ?? 0);
  const alerts = foreshadowAlerts(stateView, chapter.chapter_no);

  const preset = chapter.length_preset || "standard";
  const presetLocked = chapter.status === "finalized" || chapter.status === "published";
  const busy = !!execBusy || execLoading || presetBusy;

  async function changePreset(next: "compact" | "standard" | "rich") {
    if (next === preset) return;
    setPresetBusy(true);
    setLocalNotice("");
    try {
      const result = await api.updateChapterSettings(projectId, chapter.id, next);
      const plan = result.length_plan;
      setLocalNotice(
        `篇幅档位已切换为「${PRESET_LABEL[next]}」：本章目标 ${plan.target_words} 字 / ${plan.beat_count} 拍。` +
          (result.needs_rerender
            ? ` 现有正文 ${result.current_word_count} 字已落在区间外，请重渲染后再校审。`
            : ""),
      );
      onChanged();
    } catch (err) {
      setLocalNotice(errorText(err));
    } finally {
      setPresetBusy(false);
    }
  }

  const notice = localNotice;

  return (
    <div className="desk-grid desk-grid-3">
      {/* ------------------------------------------------ 左栏：目标树 + 伏笔 */}
      <aside className="desk-col desk-left">
        <Card title="🎯 本章目标树" subtitle="must_happen 全覆盖 + 场景结构 + 钩子 = 结构完成度">
          <div className="goal-title">{chapter.goal_title || chapter.title}</div>
          {chapter.goal_description && (
            <p className="muted small goal-desc">{chapter.goal_description}</p>
          )}
          <div className="progress-line">
            <span>结构完成度</span>
            <b className={structural >= 0.9 ? "tone-good" : ""}>
              {(structural * 100).toFixed(0)}%
            </b>
          </div>
          <div className="progress-line">
            <span>关键事件</span>
            <b>
              {coveredCount}/{mustHappen.length || 0}
            </b>
          </div>
          {mustHappen.length > 0 && (
            <ul className="goal-tree">
              {mustHappen.map((item, index) => {
                const covered = coveredMap.get(item) ?? false;
                return (
                  <li key={`${index}-${item}`} className={covered ? "covered" : ""}>
                    <span aria-hidden>{covered ? "✅" : "⏳"}</span>
                    <span>{item}</span>
                  </li>
                );
              })}
            </ul>
          )}
          {chapter.completion_detail?.hook_planned != null && (
            <div className="progress-line">
              <span>章末钩子</span>
              <b>{chapter.completion_detail.hook_planned ? "已规划" : "未规划"}</b>
            </div>
          )}
        </Card>

        <Card title="🪝 伏笔到期提醒" subtitle="FR-DIR-10：逾期与临近的未回收伏笔">
          {alerts.overdue.length === 0 && alerts.soon.length === 0 ? (
            <Empty>没有逾期或临近的伏笔。</Empty>
          ) : (
            <ul className="foreshadow-alerts">
              {alerts.overdue.map((item) => (
                <li key={item.id} className="overdue">
                  <Badge tone="bad">逾期</Badge>
                  <span>{item.content}</span>
                  <em>窗口止于第 {item.reveal_window_end} 章</em>
                </li>
              ))}
              {alerts.soon.map((item) => (
                <li key={item.id} className="soon">
                  <Badge tone="warn">临近</Badge>
                  <span>{item.content}</span>
                  <em>窗口止于第 {item.reveal_window_end} 章</em>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card title="🌐 跨章剧情弧" subtitle="当前卷推进中的长线叙事承诺">
          {arcs.length === 0 ? (
            <Empty>暂无活跃的跨章剧情弧。</Empty>
          ) : (
            <ul className="foreshadow-alerts">
              {arcs.map((arc) => (
                <li key={arc.id} style={{ display: "flex", flexDirection: "column", gap: 3, alignItems: "flex-start" }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, width: "100%" }}>
                    <Badge tone="accent">{arc.name}</Badge>
                    <span className="muted small" style={{ marginLeft: "auto" }}>
                      {arc.target_chapters?.length ? `第 ${arc.target_chapters.join(",")} 章` : ""}
                    </span>
                  </div>
                  <span style={{ fontSize: 13 }}>{arc.core_promise}</span>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card title="篇幅档位" subtitle="改档不动已写正文">
          <div className="preset-row">
            {(["compact", "standard", "rich"] as const).map((option) => (
              <button
                key={option}
                className={option === preset ? "primary" : "ghost"}
                disabled={presetLocked || busy}
                title={PRESET_HINT[option]}
                onClick={() => changePreset(option)}
              >
                {PRESET_LABEL[option]}
              </button>
            ))}
          </div>
          <p className="muted small">
            {presetLocked ? "已定稿，档位锁定" : `当前 ${preset}，按平台章长区间反推字数与拍数`}
          </p>
        </Card>
      </aside>

      {/* ------------------------------------------------ 中栏：推进 */}
      <div className="desk-col desk-center">
        <Card
          title={`第 ${chapter.chapter_no} 章 · ${chapter.title}`}
          subtitle="推进过程以对话时间线呈现，汇聚回合试演、Delta 状态事实与选择留痕。"
          actions={
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              {workingState?.session && workingState.session.status === "in_progress" && (
                <span title="当前章节处于草稿沙盒中，生成的状态仅对本章工作区可见">
                  <Badge tone="warn">
                    沙盒草稿 ({workingState.deltas_count} 条变更)
                  </Badge>
                </span>
              )}
              {workingState?.session?.status === "finalized" ? (
                <Badge tone="good">正典已定稿</Badge>
              ) : (
                <button
                  className="primary small"
                  disabled={busy || finalizing}
                  onClick={handleFinalize}
                  title="将本章草稿沙盒内的全部工作状态原子合并提交为不可逆的故事正典"
                >
                  {finalizing ? <Spinner /> : "定稿并提交正典"}
                </button>
              )}
              {execCtx ? (
                <Badge tone={execCtx.status === "finalized" ? "good" : "accent"}>
                  {execCtx.status === "finalized"
                    ? "正典已定稿"
                    : `第 ${execCtx.current_turn} / ${execCtx.estimated_turns} 回合`}
                </Badge>
              ) : (
                <Badge tone="neutral">加载中</Badge>
              )}
            </div>
          }
        >
          {notice && <p className="notice-box" style={{ marginBottom: 12 }}>{notice}</p>}

          {/* V3 Execution Action Header */}
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: "16px", background: "#161920", padding: "10px 14px", borderRadius: "8px", border: "1px solid #282f3a" }}>
            <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
              <span style={{ fontWeight: 600, color: "#d4af37", fontSize: "14px" }}>
                🚀 动态场景回合推演台 (Director v3.0)
              </span>
              <span className="muted small" style={{ borderLeft: "1px solid #333", paddingLeft: "10px" }}>
                基于大纲航标与叙事契约的双通道智能导演系统
              </span>
            </div>
            {execCtx && (
              <button
                type="button"
                className="primary"
                onClick={handleRunAutopilot}
                disabled={!!execBusy || execCtx.status === "finalized"}
                style={{ background: "linear-gradient(135deg, #d4af37, #aa8010)", border: "none", color: "#111", fontWeight: 700 }}
              >
                {execBusy === "autopilot" ? <Spinner label="巡航跑完全章中…" /> : "🚀 自动巡航跑完全章 (Autopilot)"}
              </button>
            )}
          </div>

          <div className="v3-execution-container">
              {execLoading && !execCtx && (
                <div style={{ textAlign: "center", padding: "40px 20px", background: "#161920", borderRadius: "8px", border: "1px dashed #c9a96b", marginBottom: "16px" }}>
                  <Spinner label="正在初始化动态场景回合推演台（构思第 1 回合场景推进方案中）…" />
                  <p className="muted small" style={{ marginTop: "12px" }}>
                    正在结合章节蓝图路标、世界快照与契约护栏，由 Director v3.0 实时生成 3 组差异化推进方案，请稍候…
                  </p>
                </div>
              )}

              {execError && !execCtx && (
                <div style={{ textAlign: "center", padding: "30px 20px", background: "#1c1414", borderRadius: "8px", border: "1px solid #e74c3c", marginBottom: "16px" }}>
                  <p style={{ color: "#e74c3c", fontWeight: 600, margin: "0 0 12px" }}>⚠️ 加载推演上下文失败：{execError}</p>
                  <button type="button" className="primary small" onClick={loadExecutionContext}>
                    🔄 重试加载推演台
                  </button>
                </div>
              )}

              {/* 引力坐标系与时钟标头 */}
              {execCtx && (
                <div style={{ background: "#1a1e27", border: "1px solid #c9a96b", borderRadius: "8px", padding: "16px", marginBottom: "16px" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", borderBottom: "1px solid #2d3340", paddingBottom: "10px", marginBottom: "10px" }}>
                    <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
                      <span style={{ fontSize: "16px", fontWeight: 700, color: "#d4af37" }}>
                        🎯 回合坐标：第 {execCtx.current_turn} / {execCtx.estimated_turns} 回合
                      </span>
                      {execCtx.current_turn >= execCtx.estimated_turns && (
                        <Badge tone="warn">🔥 收敛终末回合</Badge>
                      )}
                    </div>
                    <div style={{ display: "flex", gap: "12px", fontSize: "13px" }}>
                      <span className="muted">本回合预算: <b>~{execCtx.turn_budget} 字</b></span>
                      <span className="muted">已生成: <b>{execCtx.current_chars} / {execCtx.target_word_count} 字</b></span>
                    </div>
                  </div>

                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "12px", fontSize: "13px", marginBottom: "12px" }}>
                    <div style={{ background: "#13161c", padding: "8px 12px", borderRadius: "6px" }}>
                      <span style={{ color: "#d4af37", fontWeight: 600 }}>🎨 自由推演空间：</span>
                      <span style={{ color: "#ccc" }}>{execCtx.freedom_space || "作者与导演临场博弈策略"}</span>
                    </div>
                    <div style={{ background: "#13161c", padding: "8px 12px", borderRadius: "6px" }}>
                      <span style={{ color: "#e67e22", fontWeight: 600 }}>🪝 章末引力钩子：</span>
                      <span style={{ color: "#ccc" }}>{execCtx.exit_hook?.hook_target || "向下一章抛出悬念"}</span>
                    </div>
                  </div>

                  {/* 路标管线 (Waypoints Pipeline) */}
                  <div style={{ marginTop: "8px" }}>
                    <div className="muted small" style={{ marginBottom: "6px" }}>📍 章节有序路标引力：</div>
                    <div style={{ display: "flex", flexWrap: "wrap", gap: "8px" }}>
                      {execCtx.completed_waypoints && execCtx.completed_waypoints.map((wp, i) => (
                        <span key={`comp-${i}`} style={{ background: "rgba(46, 204, 113, 0.15)", border: "1px solid #2ecc71", color: "#2ecc71", padding: "4px 8px", borderRadius: "4px", fontSize: "12px" }}>
                          ✅ [路标{wp.order}] {wp.objective}
                        </span>
                      ))}
                      {execCtx.pending_waypoints && execCtx.pending_waypoints.map((wp, i) => (
                        <span key={`pend-${i}`} style={{ background: "rgba(241, 196, 15, 0.15)", border: "1px solid #f1c40f", color: "#f1c40f", padding: "4px 8px", borderRadius: "4px", fontSize: "12px" }}>
                          ⏳ [路标{wp.order}] {wp.objective} {wp.unlocks_timeline_guard ? `(🔒 解锁: ${wp.unlocks_timeline_guard})` : ""}
                        </span>
                      ))}
                    </div>
                  </div>
                </div>
              )}

              {/* 已渲染场景留痕流 (Rendered Scene Turns Stream) */}
              {execCtx && execCtx.turn_history && execCtx.turn_history.length > 0 && (
                <div style={{ display: "flex", flexDirection: "column", gap: "16px", marginBottom: "20px" }}>
                  <div style={{ fontSize: "14px", fontWeight: 600, color: "#e6c387" }}>
                    📖 本章已生成场景流 ({execCtx.turn_history.length} 个回合)
                  </div>
                  {execCtx.turn_history.map((th) => (
                    <div key={th.turn_no} style={{ background: "#181b22", border: "1px solid #2b313d", borderRadius: "8px", padding: "16px" }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", borderBottom: "1px solid #2a2f3a", paddingBottom: "8px", marginBottom: "12px" }}>
                        <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                          <Badge tone="accent">第 {th.turn_no} 回合</Badge>
                          <b style={{ fontSize: "15px", color: "#e6c387" }}>{th.selected_option?.title || `回合 ${th.turn_no}`}</b>
                          <span className="muted small">📍 {th.selected_option?.scene_location || "现场"}</span>
                        </div>
                        <span className="muted small">{th.word_count} 字</span>
                      </div>
                      {th.timeline_summary && (
                        <div style={{ background: "rgba(201, 169, 107, 0.1)", borderLeft: "3px solid #c9a96b", padding: "6px 10px", fontSize: "12px", color: "#ddd", marginBottom: "12px" }}>
                          📖 <b>Canon 事实记录：</b> {th.timeline_summary}
                        </div>
                      )}
                      <div style={{ lineHeight: 1.8, fontSize: "14px", color: "#cfd3dc", whiteSpace: "pre-wrap" }}>
                        {th.scene_text}
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {/* 质量闸门报告与终审区 (Quality Gate & Reviewer v2.0) */}
              {execCtx && (execCtx.status === "turns_completed" || execCtx.status === "finalized" || execCtx.review_result) && (
                <div style={{ background: "#161920", border: "1px solid #d4af37", borderRadius: "8px", padding: "18px", marginBottom: "20px" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "14px" }}>
                    <div>
                      <h3 style={{ margin: 0, color: "#d4af37" }}>🏆 全章质量闸门报告 (Reviewer v2.0 & ChapterEditor)</h3>
                      <p className="muted small" style={{ margin: "4px 0 0" }}>无截断全章商业诊断（0~10分，7分为及格线）与契约红线闭环</p>
                    </div>
                    {execCtx.review_result ? (
                      <Badge tone={execCtx.review_result.overall_pass ? "good" : "bad"}>
                        {execCtx.review_result.overall_pass ? "✅ 终审合格通过" : "⚠️ 存在待修病灶"}
                      </Badge>
                    ) : (
                      <button className="primary" onClick={handleFinalizeGate} disabled={!!execBusy}>
                        {execBusy === "gate" ? <Spinner label="终审评估中…" /> : "🔍 立即触发终审质检"}
                      </button>
                    )}
                  </div>

                  {execCtx.review_result && (
                    <>
                      <div style={{ display: "grid", gridTemplateColumns: "repeat(3, 1fr)", gap: "10px", marginBottom: "14px" }}>
                        <div style={{ background: "#1c202a", padding: "10px", borderRadius: "6px" }}>
                          <div className="muted small">钩子与悬念</div>
                          <b style={{ fontSize: "18px", color: execCtx.review_result.scores.hook_and_cliffhanger >= 7 ? "#2ecc71" : "#e74c3c" }}>
                            {execCtx.review_result.scores.hook_and_cliffhanger} <span style={{ fontSize: "12px", color: "#888" }}>/ 10</span>
                          </b>
                        </div>
                        <div style={{ background: "#1c202a", padding: "10px", borderRadius: "6px" }}>
                          <div className="muted small">基调与情绪</div>
                          <b style={{ fontSize: "18px", color: execCtx.review_result.scores.tone_and_emotion_fit >= 7 ? "#2ecc71" : "#e74c3c" }}>
                            {execCtx.review_result.scores.tone_and_emotion_fit} <span style={{ fontSize: "12px", color: "#888" }}>/ 10</span>
                          </b>
                        </div>
                        <div style={{ background: "#1c202a", padding: "10px", borderRadius: "6px" }}>
                          <div className="muted small">节奏与去水</div>
                          <b style={{ fontSize: "18px", color: execCtx.review_result.scores.pacing_and_anti_water >= 7 ? "#2ecc71" : "#e74c3c" }}>
                            {execCtx.review_result.scores.pacing_and_anti_water} <span style={{ fontSize: "12px", color: "#888" }}>/ 10</span>
                          </b>
                        </div>
                        <div style={{ background: "#1c202a", padding: "10px", borderRadius: "6px" }}>
                          <div className="muted small">爽点与张力</div>
                          <b style={{ fontSize: "18px", color: execCtx.review_result.scores.payoff_and_tension >= 7 ? "#2ecc71" : "#e74c3c" }}>
                            {execCtx.review_result.scores.payoff_and_tension} <span style={{ fontSize: "12px", color: "#888" }}>/ 10</span>
                          </b>
                        </div>
                        <div style={{ background: "#1c202a", padding: "10px", borderRadius: "6px" }}>
                          <div className="muted small">人物语言与防OOC</div>
                          <b style={{ fontSize: "18px", color: execCtx.review_result.scores.character_voice_and_ooc >= 7 ? "#2ecc71" : "#e74c3c" }}>
                            {execCtx.review_result.scores.character_voice_and_ooc} <span style={{ fontSize: "12px", color: "#888" }}>/ 10</span>
                          </b>
                        </div>
                        <div style={{ background: "#1c202a", padding: "10px", borderRadius: "6px" }}>
                          <div className="muted small">POV视角一致性</div>
                          <b style={{ fontSize: "18px", color: execCtx.review_result.scores.pov_consistency >= 7 ? "#2ecc71" : "#e74c3c" }}>
                            {execCtx.review_result.scores.pov_consistency} <span style={{ fontSize: "12px", color: "#888" }}>/ 10</span>
                          </b>
                        </div>
                      </div>

                      {execCtx.review_result.contract_violations && execCtx.review_result.contract_violations.length > 0 && (
                        <div style={{ background: "rgba(231, 76, 60, 0.1)", border: "1px solid #e74c3c", padding: "8px 12px", borderRadius: "6px", marginBottom: "10px" }}>
                          <b style={{ color: "#e74c3c" }}>⚠️ 契约违背项：</b>
                          <ul style={{ margin: "4px 0 0", paddingLeft: "20px" }}>
                            {execCtx.review_result.contract_violations.map((v, i) => (
                              <li key={i} style={{ color: "#ff8b80" }}>{v}</li>
                            ))}
                          </ul>
                        </div>
                      )}

                      {execCtx.editor_result && (
                        <div style={{ background: "rgba(52, 152, 219, 0.1)", border: "1px solid #3498db", padding: "8px 12px", borderRadius: "6px", marginBottom: "10px" }}>
                          <b style={{ color: "#3498db" }}>🛠️ ChapterEditor 定向精修闭环生效：</b>
                          <span className="muted small" style={{ marginLeft: "8px" }}>已针对病灶完成外科手术式改写 ({execCtx.editor_result.word_count} 字)</span>
                        </div>
                      )}

                      <div style={{ display: "flex", justifyContent: "flex-end", marginTop: "12px", gap: "10px" }}>
                        {!execCtx.is_committed && (
                          <button
                            className="primary"
                            onClick={handleCommitRollover}
                            disabled={!!execBusy}
                            style={{ background: "#238636", borderColor: "#2ea043" }}
                          >
                            {execBusy === "commit" ? <Spinner label="对账提交中…" /> : "🔒 确认定稿并跨章结算 (Commit & Rollover)"}
                          </button>
                        )}
                        <button className="ghost" onClick={onOpenManuscript}>
                          前往正文校审与导出 →
                        </button>
                      </div>
                    </>
                  )}
                </div>
              )}

              {/* 终稿状态对账与跨章提交结果报告 (ChapterStateCommitter) */}
              {execCtx && (execCtx.status === "finalized" || execCtx.reconciliation_result) && (
                <div style={{ background: "#151922", border: "1px solid #3fb950", borderRadius: "8px", padding: "18px", marginBottom: "20px" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "12px", borderBottom: "1px solid #283141", paddingBottom: "10px" }}>
                    <div>
                      <h3 style={{ margin: 0, color: "#3fb950", display: "flex", alignItems: "center", gap: "8px" }}>
                        <span>🔒 终稿状态对账与跨章结算（ChapterStateCommitter）</span>
                        {execCtx.is_committed ? (
                          <Badge tone="good">✓ 已合入正典并封印 Canon 快照</Badge>
                        ) : (
                          <Badge tone="warn">待提交</Badge>
                        )}
                      </h3>
                      <p className="muted small" style={{ margin: "4px 0 0" }}>
                        以最终定稿正文为准执行轻量事实核查，杜绝状态漂移，沉淀不可变长期记忆并衔接下一章起跑线。
                      </p>
                    </div>
                    {!execCtx.is_committed && (
                      <button className="primary" onClick={handleCommitRollover} disabled={!!execBusy}>
                        {execBusy === "commit" ? <Spinner label="对账提交中…" /> : "🚀 立即执行终稿对账"}
                      </button>
                    )}
                  </div>

                  {execCtx.reconciliation_result && (
                    <div style={{ display: "grid", gap: "12px" }}>
                      {/* 1. 终稿客观事实摘要 & 物理衔接锚点 */}
                      <div style={{ background: "#1a212d", padding: "12px", borderRadius: "6px", border: "1px solid #233044" }}>
                        <div style={{ fontSize: "13px", fontWeight: 600, color: "#58a6ff", marginBottom: "4px" }}>
                          📖 本章客观正典摘要（Canon Summary · 存入长期记忆库）：
                        </div>
                        <div style={{ fontSize: "13px", color: "#c9d1d9", lineHeight: 1.6 }}>
                          {execCtx.reconciliation_result.chapter_canon_summary}
                        </div>
                        <div style={{ marginTop: "8px", fontSize: "12px", color: "#8b949e" }}>
                          <span style={{ color: "#d29922", fontWeight: 600 }}>⚓ 下一章衔接物理画面锚点：</span>
                          <span style={{ color: "#f0f6fc", marginLeft: "4px" }}>{execCtx.reconciliation_result.chapter_ending_physical_anchor}</span>
                        </div>
                        <div style={{ marginTop: "4px", fontSize: "12px", color: "#8b949e" }}>
                          <span style={{ color: "#3fb950", fontWeight: 600 }}>📍 终稿落脚场景：</span>
                          <span style={{ color: "#f0f6fc", marginLeft: "4px" }}>{execCtx.reconciliation_result.confirmed_final_location_name}</span>
                        </div>
                      </div>

                      {/* 2. 角色终局状态与伤势结算 */}
                      {execCtx.reconciliation_result.character_reconciliations?.length > 0 && (
                        <div style={{ background: "#1a212d", padding: "12px", borderRadius: "6px", border: "1px solid #233044" }}>
                          <div style={{ fontSize: "13px", fontWeight: 600, color: "#58a6ff", marginBottom: "8px" }}>
                            👥 角色终局状态与伤势核算：
                          </div>
                          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", gap: "8px" }}>
                            {execCtx.reconciliation_result.character_reconciliations.map((cr) => (
                              <div key={cr.character_id} style={{ background: "#11161f", padding: "8px 10px", borderRadius: "4px", fontSize: "12px" }}>
                                <div style={{ display: "flex", justifyContent: "space-between", marginBottom: "4px" }}>
                                  <b style={{ color: "#f0f6fc" }}>{cr.character_id}</b>
                                  <Badge tone={cr.actual_end_status === "alive" ? "good" : "bad"}>{cr.actual_end_status}</Badge>
                                </div>
                                <div style={{ color: "#8b949e" }}>身体: <span style={{ color: "#c9d1d9" }}>{cr.actual_physical_condition || "健康平稳"}</span></div>
                                <div style={{ color: "#8b949e" }}>情绪: <span style={{ color: "#c9d1d9" }}>{cr.actual_emotional_state}</span></div>
                              </div>
                            ))}
                          </div>
                        </div>
                      )}

                      {/* 3. 即兴物资与认知事实变化 */}
                      {((execCtx.reconciliation_result.emergent_inventory_changes?.length ?? 0) > 0 ||
                        (execCtx.reconciliation_result.emergent_knowledge_gains?.length ?? 0) > 0) && (
                        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "12px" }}>
                          <div style={{ background: "#1a212d", padding: "10px", borderRadius: "6px" }}>
                            <div style={{ fontSize: "12px", fontWeight: 600, color: "#58a6ff", marginBottom: "6px" }}>
                              🎒 正文即兴物资变化：
                            </div>
                            {execCtx.reconciliation_result.emergent_inventory_changes?.length ? (
                              <ul style={{ margin: 0, paddingLeft: "16px", fontSize: "12px" }}>
                                {execCtx.reconciliation_result.emergent_inventory_changes.map((item, i) => (
                                  <li key={i} style={{ color: "#c9d1d9" }}>
                                    [{item.action === "gain" ? "获得" : "消耗/失去"}] {item.owner_character_id}: {item.item_name}
                                  </li>
                                ))}
                              </ul>
                            ) : (
                              <div className="muted small">无预期外物资变化</div>
                            )}
                          </div>

                          <div style={{ background: "#1a212d", padding: "10px", borderRadius: "6px" }}>
                            <div style={{ fontSize: "12px", fontWeight: 600, color: "#58a6ff", marginBottom: "6px" }}>
                              🧠 正文即兴认知事实获取：
                            </div>
                            {execCtx.reconciliation_result.emergent_knowledge_gains?.length ? (
                              <ul style={{ margin: 0, paddingLeft: "16px", fontSize: "12px" }}>
                                {execCtx.reconciliation_result.emergent_knowledge_gains.map((kg, i) => (
                                  <li key={i} style={{ color: "#c9d1d9" }}>
                                    {kg.character_id}: {kg.fact}
                                  </li>
                                ))}
                              </ul>
                            ) : (
                              <div className="muted small">无预期外认知获取</div>
                            )}
                          </div>
                        </div>
                      )}

                      {/* 4. 正文即兴具名重要实体回流提示 */}
                      {execCtx.reconciliation_result.emergent_named_entities?.length > 0 && (
                        <div style={{ background: "rgba(163, 113, 247, 0.1)", border: "1px solid #a371f766", padding: "10px", borderRadius: "6px", fontSize: "12px" }}>
                          <b style={{ color: "#a371f7" }}>✨ 正文新诞生具名实体（已生成回流凭证）：</b>
                          <div style={{ display: "flex", flexWrap: "wrap", gap: "8px", marginTop: "6px" }}>
                            {execCtx.reconciliation_result.emergent_named_entities.map((ent, i) => (
                              <span key={i} style={{ background: "#211a36", padding: "4px 8px", borderRadius: "4px", border: "1px solid #a371f744", color: "#d2a8ff" }}>
                                [{ent.entity_type === "character" ? "新角色" : "新地点"}] {ent.name}: {ent.brief_description}
                              </span>
                            ))}
                          </div>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )}

              {/* 回合选项推进区 (Director v3.0 Options) */}
              {execCtx && execCtx.status === "in_progress" && (
                <div className="v3-options-deck" style={{ marginBottom: "20px" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "12px" }}>
                    <h4 style={{ margin: 0, color: "#e6c387" }}>
                      🎯 第 {execCtx.current_turn} 回合场景推进方案 (3选1)
                    </h4>
                    <button className="ghost small" onClick={handleRefreshOptions} disabled={!!execBusy}>
                      {execBusy === "options" ? <Spinner label="刷新中…" /> : "🎲 重新构思选项"}
                    </button>
                  </div>

                  {(!execCtx.current_options || execCtx.current_options.length === 0) ? (
                    <div style={{ textAlign: "center", padding: "24px 16px", background: "#171a22", borderRadius: "8px", border: "1px dashed #3a4253" }}>
                      <p className="muted" style={{ margin: "0 0 12px" }}>当前回合暂无可用方案，点击下方按钮开始构思。</p>
                      <button type="button" className="primary small" onClick={handleRefreshOptions} disabled={!!execBusy}>
                        {execBusy === "options" ? <Spinner label="构思中…" /> : "🎲 立即构思场景推进方案"}
                      </button>
                    </div>
                  ) : (
                    <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
                      {execCtx.current_options.map((opt) => (
                      <div key={opt.option_id} style={{ background: "#171a22", border: "1px solid #2d3340", borderRadius: "8px", padding: "16px", transition: "border-color 0.2s" }}>
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", marginBottom: "10px" }}>
                          <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                            <span style={{ background: "#d4af37", color: "#111", padding: "2px 8px", borderRadius: "4px", fontWeight: 700, fontSize: "13px" }}>
                              {opt.option_id}
                            </span>
                            <Badge tone={TYPE_TONE[opt.strategy_type] || "neutral"}>
                              {TYPE_LABEL[opt.strategy_type] || opt.strategy_type}
                            </Badge>
                            <b style={{ fontSize: "16px", color: "#fff" }}>{opt.title}</b>
                          </div>
                          <span className="muted small" style={{ background: "#212631", padding: "2px 8px", borderRadius: "4px" }}>
                            📍 {opt.scene_location}
                          </span>
                        </div>

                        {/* 场景交锋动作蓝图 */}
                        <div style={{ background: "#13151b", padding: "10px 14px", borderRadius: "6px", marginBottom: "10px" }}>
                          <div className="muted small" style={{ marginBottom: "6px" }}>🎬 场景行动交锋流程：</div>
                          <ol style={{ margin: 0, paddingLeft: "18px", lineHeight: 1.6, color: "#ccc" }}>
                            {opt.turn_beat_outline && opt.turn_beat_outline.map((step, sIdx) => (
                              <li key={sIdx}>{step}</li>
                            ))}
                          </ol>
                        </div>

                        {/* 戏剧意图与潜台词 */}
                        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "8px", fontSize: "12px", marginBottom: "10px" }}>
                          <div style={{ color: "#d8b273" }}>🎭 <b>冲突焦点：</b>{opt.dramatic_intent?.dramatic_goal}</div>
                          <div style={{ color: "#95a5a6" }}>🌊 <b>情绪走向：</b>{opt.dramatic_intent?.emotional_shift}</div>
                          {opt.dramatic_intent?.information_gap && (
                            <div style={{ color: "#3498db" }}>🔍 <b>信息差：</b>{opt.dramatic_intent.information_gap}</div>
                          )}
                          {opt.dramatic_intent?.dialogue_subtext && (
                            <div style={{ color: "#9b59b6" }}>💬 <b>潜台词：</b>{opt.dramatic_intent.dialogue_subtext}</div>
                          )}
                        </div>

                        {/* 代价与风险 */}
                        {opt.risk_or_cost && (
                          <div style={{ color: "#e67e22", fontSize: "12px", marginBottom: "10px" }}>
                            ⚠️ <b>代价/隐患：</b>{opt.risk_or_cost}
                          </div>
                        )}

                        {/* 强类型状态增量 */}
                        {opt.state_deltas?.fulfills_waypoint_ids && opt.state_deltas.fulfills_waypoint_ids.length > 0 && (
                          <div style={{ fontSize: "12px", color: "#2ecc71", marginBottom: "10px" }}>
                            🎯 <b>将达成路标：</b> {opt.state_deltas.fulfills_waypoint_ids.join(", ")}
                          </div>
                        )}

                        {/* Actor 微试演片段 */}
                        {actorPreviews[opt.option_id] && (
                          <div style={{ background: "rgba(201, 169, 107, 0.08)", border: "1px dashed #c9a96b", borderRadius: "6px", padding: "10px 14px", marginBottom: "12px", fontSize: "13px", lineHeight: 1.6, color: "#f0d5a3" }}>
                            <div style={{ fontWeight: 600, marginBottom: "4px" }}>🎭 微试演对白片段 (Actor v2.0)：</div>
                            {actorPreviews[opt.option_id]}
                          </div>
                        )}

                        {/* 操作按钮组 */}
                        <div style={{ display: "flex", justifyContent: "flex-end", gap: "10px", marginTop: "12px", borderTop: "1px solid #252b36", paddingTop: "10px" }}>
                          <button
                            type="button"
                            className="ghost"
                            onClick={() => handleActorPreview(opt.option_id)}
                            disabled={actorBusy[opt.option_id]}
                          >
                            {actorBusy[opt.option_id] ? <Spinner label="试演中…" /> : "🎭 微试演 (Actor v2.0)"}
                          </button>
                          <button
                            type="button"
                            className="primary"
                            onClick={() => handleSelectAndRender(opt.option_id)}
                            disabled={!!execBusy}
                            style={{ background: "#c9a96b", color: "#111", fontWeight: 600 }}
                          >
                            {execBusy === `render-${opt.option_id}` ? (
                              <Spinner label="渲染中 (~800字)…" />
                            ) : (
                              "✍️ 选定并渲染场景 (Narrator v3.0)"
                            )}
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                  )}
                </div>
              )}
            </div>
        </Card>
      </div>

      {/* ------------------------------------------------ 右栏：必达路标与推进状态 */}
      <aside className="desk-col desk-right">
        <Card
          title="本章必达路标清单"
          subtitle="大纲规划的核心航标与达成状态"
          actions={
            <button className="ghost small" onClick={loadExecutionContext} disabled={execLoading}>
              刷新
            </button>
          }
        >
          {(!execCtx || (!execCtx.completed_waypoints?.length && !execCtx.pending_waypoints?.length)) ? (
            <Empty>暂无路标数据，章节蓝图加载完成后将展示必达航标。</Empty>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
              {execCtx.completed_waypoints?.map((wp, idx) => (
                <div
                  key={`completed-${idx}`}
                  style={{
                    background: "#121b15",
                    border: "1px solid #27ae60",
                    borderRadius: "6px",
                    padding: "8px 10px",
                    fontSize: "13px",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: "6px", marginBottom: "4px" }}>
                    <Badge tone="good">路标 {wp.order || idx + 1} · 已达成</Badge>
                    <span style={{ fontWeight: 600, color: "#2ecc71" }}>{wp.objective}</span>
                  </div>
                  {wp.tone_checkpoint && (
                    <div className="muted small" style={{ fontSize: "11px" }}>
                      基调核验点：{wp.tone_checkpoint}
                    </div>
                  )}
                  {wp.unlocks_timeline_guard && (
                    <div className="muted small" style={{ fontSize: "11px" }}>
                      🔒 解锁禁区：{wp.unlocks_timeline_guard}
                    </div>
                  )}
                </div>
              ))}
              {execCtx.pending_waypoints?.map((wp, idx) => (
                <div
                  key={`pending-${idx}`}
                  style={{
                    background: "#161920",
                    border: "1px solid #282f3a",
                    borderRadius: "6px",
                    padding: "8px 10px",
                    fontSize: "13px",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: "6px", marginBottom: "4px" }}>
                    <Badge tone="neutral">路标 {wp.order || idx + 1} · 推进中</Badge>
                    <span style={{ fontWeight: 600 }}>{wp.objective}</span>
                  </div>
                  {wp.tone_checkpoint && (
                    <div className="muted small" style={{ fontSize: "11px" }}>
                      基调核验点：{wp.tone_checkpoint}
                    </div>
                  )}
                  {wp.unlocks_timeline_guard && (
                    <div className="muted small" style={{ fontSize: "11px" }}>
                      🔒 解锁禁区：{wp.unlocks_timeline_guard}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </Card>

        <Card title="本章推进状态">
          <dl className="kv">
            <dt>章节状态</dt>
            <dd>
              <Badge tone={chapter.status === "finalized" ? "good" : "accent"}>
                {chapter.status}
              </Badge>
            </dd>
            <dt>推演回合</dt>
            <dd>第 {execCtx?.current_turn ?? 1} / {execCtx?.estimated_turns ?? 4} 回合</dd>
            <dt>正文字数</dt>
            <dd>{execCtx?.current_chars ?? 0} 字（目标约 {execCtx?.target_word_count ?? 3000} 字）</dd>
            <dt>主审质检</dt>
            <dd>
              {execCtx?.review_result ? (
                <Badge tone={execCtx.review_result.overall_pass ? "good" : "warn"}>
                  {execCtx.review_result.overall_pass ? "通过" : "待精修"}
                </Badge>
              ) : (
                <Badge tone="neutral">未质检</Badge>
              )}
            </dd>
          </dl>
          {chapter.status === "finalized" && (
            <button className="primary" onClick={onOpenManuscript} style={{ width: "100%", marginTop: "12px" }}>
              前往正文预览 →
            </button>
          )}
        </Card>
      </aside>
    </div>
  );
}
