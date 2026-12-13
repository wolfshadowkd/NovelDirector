import { useEffect, useRef, useState } from "react";
import { ApiError, api } from "../api";
import { describeDeltaValue } from "../lib/deltaValue";
import type {
  Chapter,
  ChapterVersion,
  RenderGateReport,
  RenderJob,
  ReviewBundle,
  StyleEditorView,
} from "../types";
import { STYLE_ISSUE_LABEL } from "../types";
import { BeatStudio } from "./BeatStudio";
import { ValidationHistoryPanel } from "./ValidationHistory";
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
  chapter_length: "章节字数在目标区间（±10%）",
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

const JOB_STATUS_LABEL: Record<RenderJob["status"], string> = {
  queued: "排队中",
  running: "渲染中",
  succeeded: "已完成",
  failed: "已失败",
  cancelled: "已终止",
};

function jobTone(status: RenderJob["status"]): "neutral" | "good" | "warn" | "bad" | "accent" {
  if (status === "succeeded") return "good";
  if (status === "failed") return "bad";
  if (status === "cancelled") return "neutral";
  return "accent";
}

/** 后台任务的 `worker_lost` 之类错误是机读码，得翻译成作者能行动的话。 */
function jobErrorText(job: RenderJob): string {
  const raw = job.error ?? "";
  if (raw.startsWith("worker_lost")) {
    return "后台渲染进程已退出（多为服务重启或代码热重载），任务被自动回收，本章渲染锁已释放，可以直接重新渲染。";
  }
  if (raw === "cancelled_by_author") return "作者手动终止了本次渲染。";
  return raw || "渲染失败，但没有留下错误信息。";
}

const PIPELINE_STAGES = [
  { step: 1, label: "大纲规划", desc: "主线与事件定位" },
  { step: 2, label: "导演共创", desc: "分拍推进与收束" },
  { step: 3, label: "正文渲染", desc: "逐拍文学渲染" },
  { step: 4, label: "质量校审", desc: "契约红线与量表" },
  { step: 5, label: "锁定定稿", desc: "入库冻结并推进状态" },
];

function getPipelineStep(status: string): number {
  if (status === "outlined") return 1;
  if (status === "directing" || status === "goal_reached" || status === "ready_to_render") return 2;
  if (status === "rendered") return 3;
  if (status === "reviewing" || status === "fixing") return 4;
  if (status === "finalized" || status === "published") return 5;
  return 2;
}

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
  const [activeTab, setActiveTab] = useState<"prose" | "review" | "beat_studio">("prose");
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
  /** 编辑框的来源标记：哪一版正文、是不是 AI 建议稿。保存后必须回到「手改」。 */
  const [editSource, setEditSource] = useState<"manual" | "ai">("manual");
  /** AI 精修这一轮看到了什么：问题单 + 没给出建议稿的原因。 */
  const [editProposal, setEditProposal] = useState<StyleEditorView | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  /**
   * 当前渲染任务。任务跑在服务端，前端只是观察者：
   * 刷新页面靠 `latestRenderJob` 找回，逐拍进度也从这里读，不再另开一份状态。
   */
  const [renderJob, setRenderJob] = useState<RenderJob | null>(null);
  /** 心跳显示用的本地时钟：作者要能看出「任务还活着」还是「早就凉了」。 */
  const [clock, setClock] = useState(() => Date.now());
  /** 钩子代码 → 中文标签（章末钩子是读者留存的第一杠杆，不能只显示代码）。 */
  const [hookLabels, setHookLabels] = useState<Record<string, string>>({});
  const aliveRef = useRef(true);
  /** 已经接管过的任务 id：StrictMode 双挂载会让恢复逻辑跑两遍，避免双份轮询。 */
  const resumingRef = useRef<string | null>(null);
  /**
   * 当前章节 id。轮询是长跑循环，切章后它还会继续收上一章的数据，
   * 于是「终止渲染」按钮会指向另一章的 job——必须让循环自己认路退出。
   */
  const chapterIdRef = useRef(chapter.id);
  chapterIdRef.current = chapter.id;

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
    // 上一章的任务不能串到这一章的界面上（进度条/终止按钮都会指错对象）。
    setRenderJob(null);
    resumingRef.current = null;
  }, [chapter.id]);

  /**
   * 找回本章最近一次渲染任务。后台任务活在服务端，刷新页面、切走再切回
   * 都不能让作者以为「任务凭空消失、渲染锁还锁着」。还在跑就自动接管；
   * 已经失败的就把原因摆在界面上，作者才知道下一步该做什么。
   */
  useEffect(() => {
    let cancelled = false;
    api
      .latestRenderJob(projectId, chapter.id)
      .then(({ job }) => {
        if (cancelled || !job || !aliveRef.current) return;
        setRenderJob(job);
        if (
          (job.status === "queued" || job.status === "running") &&
          resumingRef.current !== job.render_job_id
        ) {
          resumingRef.current = job.render_job_id;
          void resumeRender(job);
        }
      })
      .catch(() => {
        // 取不到任务状态不影响读正文，静默降级。
      });
    return () => {
      cancelled = true;
    };
    // resumeRender 是稳定语义的组件内函数，不需要进依赖（进会每轮重建重跑）。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, chapter.id]);

  const jobActive = renderJob?.status === "queued" || renderJob?.status === "running";

  /** 任务在跑时每 5 秒重算一次「上次心跳多久前」，让假死可见。 */
  useEffect(() => {
    if (!jobActive) return;
    setClock(Date.now());
    const timer = window.setInterval(() => setClock(Date.now()), 5000);
    return () => window.clearInterval(timer);
  }, [jobActive]);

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
   * 轮询后台渲染任务，直到终态。pageshow 与标签页切走都不影响：
   * 任务跑在服务端，前端只是观察者。`cancelled` 也算终态——作者主动终止
   * 不该显示成「渲染失败」。
   */
  async function waitForRender(jobId: string): Promise<RenderJob | null> {
    const ownerChapter = chapter.id;
    for (;;) {
      // 组件卸载或作者切了章：这个循环不再拥有界面，安静退出。
      if (!aliveRef.current || chapterIdRef.current !== ownerChapter) return null;
      const job = await api.renderJob(projectId, ownerChapter, jobId);
      if (chapterIdRef.current !== ownerChapter) return null;
      setRenderJob(job);
      if (job.status === "succeeded" || job.status === "cancelled") return job;
      if (job.status === "failed") {
        throw new Error(job.error ? `渲染失败：${jobErrorText(job)}` : "渲染失败，请重试。");
      }
      await new Promise((resolve) => setTimeout(resolve, 1200));
    }
  }

  /** 任务收尾：成功就切到新版本，被终止就只提示一句。 */
  async function settleRender(job: RenderJob | null, mode: "first" | "rerender" | "resume") {
    if (!job || !aliveRef.current) return;
    if (job.status === "cancelled") {
      setNotice("已终止渲染，本章可以重新开始渲染。");
      onChanged();
      return;
    }
    const target = await showRenderedVersion(job.chapter_version_id);
    const degraded = job.degraded
      ? `注意：有 ${job.degraded_beats.length} 拍走了本地降级文案，定稿前必须重新渲染。`
      : "";
    if (mode === "rerender") {
      setNotice(`已生成第 ${target?.version ?? "新"} 版正文，旧版本保留为历史。${degraded}`);
    } else {
      setNotice(`已渲染 ${job.word_count ?? target?.word_count ?? 0} 字。${degraded}`);
    }
    onChanged();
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

  /** 接管一个已经在跑的任务（刷新页面、切走再切回来）。 */
  async function resumeRender(job: RenderJob) {
    setBusy("render");
    setRenderJob(job);
    setNotice(`正在接续上次渲染（第 ${job.beats_done}/${job.beats_total} 拍）…`);
    try {
      const finished = await waitForRender(job.render_job_id);
      await settleRender(finished, "resume");
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
      if (resumingRef.current === job.render_job_id) resumingRef.current = null;
    }
  }

  /** 作者主动终止：释放本章渲染锁，不需要等后端超时回收。 */
  async function cancelRender() {
    const job = renderJob;
    if (!job) return;
    setBusy("cancel");
    setError("");
    try {
      await api.cancelRenderJob(projectId, chapter.id, job.render_job_id);
      setNotice("已终止渲染，本章可以重新开始渲染。");
      setRenderJob(null);
      onChanged();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  /**
   * 本章的正文来源是不是导演台的场景摘要。
   *
   * 判据是执行上下文里的 `scene_summaries`：V3 章节的正文由它一次成稿，
   * 章节本身在 `beats` 表里没有行。读失败就按旧链路走——那一条至少有明确的
   * 报错文案，比在这里静默选错路径好。
   */
  async function usesTurnScenes(): Promise<boolean> {
    try {
      const ctx = await api.getExecutionContext(projectId, chapter.id);
      return (ctx.scene_summaries?.length ?? 0) > 0;
    } catch {
      return false;
    }
  }

  async function runRender(mode: "first" | "rerender") {
    setBusy("render");
    setError("");
    setNotice("");
    try {
      // V3 章节没有 beats 行：旧的逐拍渲染只会回「chapter has no Beats to render」。
      // 这类章节的正文来自导演台的场景摘要，走「整章成稿」那一条出口。
      if (await usesTurnScenes()) {
        setNotice("正在把导演台推演出的场景一次渲染成整章正文……");
        const started = await api.renderFromScenes(projectId, chapter.id);
        const job = await waitForRender(started.render_job_id);
        const target = await showRenderedVersion(job?.chapter_version_id ?? null);
        setNotice(
          mode === "rerender"
            ? `已按 ${started.beats_total} 个场景重写出第 ${target?.version ?? "新"} 版正文，旧版本保留为历史。`
            : `已按 ${started.beats_total} 个场景成稿：第 ${target?.version ?? "新"} 版，${job?.word_count ?? target?.word_count ?? 0} 字。`,
        );
        onChanged();
        return;
      }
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
      await settleRender(job, mode);
    } catch (err) {
      setError(errorText(err));
      // 失败的任务也要留在界面上，否则作者只看到一句「请求失败」，
      // 不知道是进程挂了还是内容不合规。
      await api.latestRenderJob(projectId, chapter.id).then(
        ({ job }) => {
          if (job && aliveRef.current) setRenderJob(job);
        },
        () => undefined,
      );
    } finally {
      setBusy(null);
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
      setEditSource("manual");
      setEditProposal(null);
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

  /**
   * 统一编辑器的「AI 精修」：风格审计 → 按问题单精修，产物只进编辑框。
   *
   * 不自动保存是刻意的：建议稿要先过作者的眼睛，保存会走事实对账落新版本，
   * 那是作者的决定，不是模型的。审计干净或产物被判回时，`blocked_reason`
   * 会说明原因，编辑框保持原样。
   *
   * 会先确保执行上下文在：点开「正文与校审」通常不经过导演台，后端缓存往往是
   * 空的，不先拉一次这里就成了 409「还没有正文」——而正文其实在库里有。
   */
  async function runAiEdit() {
    setBusy("ai_edit");
    setError("");
    setNotice("");
    try {
      await api.getExecutionContext(projectId, chapter.id).catch(() => null);
      const res = await api.proposeChapterEdit(projectId, chapter.id);
      const proposal = res.edit_proposal ?? null;
      setEditProposal(proposal);
      const revised = proposal?.edit?.revised_text?.trim();
      if (revised) {
        setEditContent(revised);
        setEditSource("ai");
        setEditing(true);
        setPolishFactsCheck(null);
        setNotice("AI 已按问题单给出建议稿，放在编辑框里。核对后点「保存为新版本并对账」才生效。");
      } else {
        setNotice(proposal?.blocked_reason || "AI 没有给出建议稿，正文保持原样。");
      }
    } catch (err) {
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

  /** 心跳距今秒数：任务假死时作者得能自己看出来，而不是干等。 */
  const heartbeatAge = renderJob?.updated_at
    ? Math.max(0, Math.round((clock - new Date(renderJob.updated_at).getTime()) / 1000))
    : null;
  const staleAfter = renderJob?.stale_after_seconds ?? 300;

  return (
    <div className="manuscript-layout">
      <div className="manuscript-main">
        {/* ========================================================
            1. 本章制作中枢控制台（Header & Command Bar）
           ======================================================== */}
        <Card
          title={`第 ${chapter.chapter_no} 章 · ${chapter.title}`}
          subtitle="正文由 BeatRenderSpec 渲染；改剧情请回到导演台提交 Delta，而不是直接改正文。"
          actions={
            <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
              <Badge tone={statusTone(chapter.status)}>{STATUS_LABEL[chapter.status] ?? chapter.status}</Badge>
              {finalized && (
                <button className="ghost danger small-btn" onClick={onOpenRollback}>
                  要改剧情？去回滚
                </button>
              )}
            </div>
          }
        >
          {/* 制作流水线阶段指示器 */}
          <div className="chapter-stepper">
            {PIPELINE_STAGES.map((s, idx) => {
              const currentStep = getPipelineStep(chapter.status);
              const isDone = s.step < currentStep;
              const isActive = s.step === currentStep;
              return (
                <div key={s.step} style={{ display: "flex", alignItems: "center", gap: "6px" }}>
                  <div className={`stepper-step ${isDone ? "step-done" : isActive ? "step-active" : ""}`} title={s.desc}>
                    <div className="stepper-dot">
                      {isDone ? "✓" : s.step}
                    </div>
                    <span>{s.label}</span>
                  </div>
                  {idx < PIPELINE_STAGES.length - 1 && <span className="stepper-arrow">→</span>}
                </div>
              );
            })}
          </div>

          {/* 核心指标状态胶囊组 */}
          <div style={{ display: "flex", flexWrap: "wrap", gap: "8px", marginBottom: "14px" }}>
            <span className="stat-capsule">
              <span className="muted">当前版本:</span> <b>{chapter.latest_version ?? "—"}</b>
            </span>
            <span className="stat-capsule">
              <span className="muted">正文字数:</span> <b>{chapter.word_count.toLocaleString()} 字</b>
            </span>
            <span className="stat-capsule">
              <span className="muted">状态版本:</span> <b>v{chapter.state_version_after ?? "—"}</b>
            </span>
            <span className="stat-capsule">
              <span className="muted">目标推进:</span> <b>{chapter.goal_reached_at ? "已达成" : "未达成"}</b>
            </span>
            {chapter.hook_type && (
              <span className="stat-capsule">
                <span className="muted">章末钩子:</span> <b>{hookLabels[chapter.hook_type] ?? chapter.hook_type}</b>
              </span>
            )}
            {chapter.promised_payoff && (
              <span className="stat-capsule">
                <span className="muted">规划爽点:</span> <b>{chapter.promised_payoff}</b>
              </span>
            )}
          </div>

          {/* 统一主控动作栏 */}
          <div className="action-bar" style={{ marginTop: 0, paddingBottom: "10px", borderBottom: "1px solid var(--line-soft)" }}>
            <button
              className="primary"
              onClick={current ? rerender : render}
              disabled={busy !== null || immutable || renderBlocked}
              title={renderBlocked ? "需先在导演台完成多轮推进并收束会话后方可渲染" : undefined}
            >
              {busy === "render" || busy === "rerender" ? (
                <Spinner label="渲染中…" />
              ) : current ? (
                "🔄 重新渲染正文"
              ) : (
                "✨ 开始渲染正文"
              )}
            </button>

            <button
              className="ghost"
              onClick={async () => {
                if (!latestReview) {
                  await review();
                }
                setActiveTab("review");
              }}
              disabled={busy !== null || !current || immutable}
            >
              {busy === "review" ? (
                <Spinner label="校审中…" />
              ) : latestReview ? (
                `🔍 全章校审诊断 (${Number(latestReview.report.total_score).toFixed(1)}分)`
              ) : (
                "🔍 触发全章校审"
              )}
            </button>

            <button
              className={latestReview?.report.passed ? "primary" : "ghost"}
              onClick={finalize}
              disabled={busy !== null || !current || immutable || !latestReview?.report.passed}
              title={!latestReview?.report.passed ? "需通过校审且硬校验无违背方可定稿" : undefined}
            >
              {busy === "finalize" ? <Spinner label="定稿中…" /> : finalized ? "🔒 已锁定定稿" : "🏆 定稿并入库"}
            </button>
          </div>

          {/* 异常与状态提示栏 */}
          {error && <p className="error-box" style={{ marginTop: "12px" }}>{error}</p>}
          {notice && <p className="notice-box" style={{ marginTop: "12px" }}>{notice}</p>}

          {invalidated && (
            <div className="check-banner check-bad" style={{ marginTop: "12px" }}>
              <b>这一章已被回滚失效</b>
              <span>正文版本仍可查看，但当前分支不再引用它。需要重新导演并渲染。</span>
            </div>
          )}

          {renderBlocked && (
            <div className="check-banner check-bad" style={{ marginTop: "12px" }}>
              <b>⚠️ 渲染闸门未放行</b>
              <span>
                本章大纲推进尚未收束（当前状态: {STATUS_LABEL[chapter.status] ?? chapter.status}）。
                按规范，必须在导演台走完多轮共创推进达成目标（或由作者显式收束）后方可解锁渲染，
                杜绝「正文先行、状态追认」。
              </span>
              {gate && gate.missing.length > 0 && (
                <ul className="gate-missing" style={{ marginTop: "6px" }}>
                  {gate.missing.map((item, index) => (
                    <li key={index}>{gateMissingText(item)}</li>
                  ))}
                </ul>
              )}
              {gate && (
                <div className="muted small" style={{ marginTop: "6px" }}>
                  结构完成度 {(gate.completion * 100).toFixed(0)}% · 关键事件{" "}
                  {gate.must_happen.covered}/{gate.must_happen.total} · 章末钩子{" "}
                  {gate.hook_planned ? "已规划" : "未规划"}
                </div>
              )}
            </div>
          )}

          {gate?.manual_conclude && (
            <p className="notice-box small" style={{ marginTop: "12px" }}>
              本章由作者显式收束（完成度保留真实值 {(gate.completion * 100).toFixed(0)}%），
              闸门按「显式越权」放行。
            </p>
          )}

          {/* 渲染任务执行状态卡 */}
          {renderJob && (
            <div className={`render-job ${jobActive ? "render-job-live" : ""}`} style={{ marginTop: "14px" }}>
              <div className="render-job-head">
                <Badge tone={jobTone(renderJob.status)}>
                  {JOB_STATUS_LABEL[renderJob.status] ?? renderJob.status}
                </Badge>
                <span className="small">
                  第 {renderJob.beats_done}/{renderJob.beats_total} 拍
                  {renderJob.word_count ? ` · ${renderJob.word_count.toLocaleString()} 字` : ""}
                </span>
                <span className="muted small render-job-meta">
                  {renderJob.updated_at
                    ? `上次心跳 ${heartbeatAge ?? 0} 秒前`
                    : `创建于 ${formatTime(renderJob.created_at)}`}
                </span>
                {jobActive ? (
                  <button
                    className="ghost danger small-btn"
                    onClick={cancelRender}
                    disabled={busy === "cancel"}
                    title="取消后台任务并立刻释放本章渲染锁"
                  >
                    {busy === "cancel" ? <Spinner label="终止中…" /> : "终止渲染"}
                  </button>
                ) : (
                  <button
                    className="ghost small-btn"
                    onClick={() => setRenderJob(null)}
                    title="收起这条任务记录"
                  >
                    知道了
                  </button>
                )}
              </div>

              {jobActive && renderJob.beats_total > 0 && (
                <Progress value={(renderJob.beats_done / renderJob.beats_total) * 100} />
              )}

              {jobActive && (
                <p className="muted small render-job-note">
                  正在渲染第 {Math.min(renderJob.beats_done + 1, renderJob.beats_total)} /{" "}
                  {renderJob.beats_total} 拍…
                  {heartbeatAge !== null && heartbeatAge > staleAfter / 2
                    ? ` 已经 ${heartbeatAge} 秒没有心跳；超过 ${staleAfter} 秒会被自动回收并释放渲染锁。`
                    : ""}
                </p>
              )}

              {renderJob.status === "failed" && (
                <p className="small render-job-error">{jobErrorText(renderJob)}</p>
              )}

              {renderJob.status === "succeeded" && (
                <p className="muted small render-job-note">
                  已生成 {renderJob.word_count?.toLocaleString() ?? "—"} 字
                  {renderJob.degraded
                    ? ` · ${renderJob.degraded_beats?.length ?? 0} 拍走了本地降级文案，定稿前需重渲染`
                    : ""}
                  {renderJob.finished_at ? ` · ${formatTime(renderJob.finished_at)}` : ""}
                </p>
              )}

              {renderJob.status === "cancelled" && (
                <p className="muted small render-job-note">
                  本次渲染已终止，本章渲染锁已释放，可以重新开始渲染。
                </p>
              )}
            </div>
          )}
        </Card>

        {/* ========================================================
            2. 工作流核心功能分段切换栏（Tabbed Workflow Navigation）
           ======================================================== */}
        <div className="workflow-nav-bar" style={{ marginTop: "18px" }}>
          <button
            className={`workflow-nav-tab ${activeTab === "prose" ? "workflow-tab-active" : ""}`}
            onClick={() => {
              setActiveTab("prose");
              setEditing(false);
            }}
          >
            <span>📖 章节正文阅读与润色</span>
            {current && (
              <span className="muted small" style={{ fontSize: "11px" }}>
                ({current.word_count.toLocaleString()} 字)
              </span>
            )}
          </button>

          <button
            className={`workflow-nav-tab ${activeTab === "review" ? "workflow-tab-active" : ""}`}
            onClick={() => setActiveTab("review")}
          >
            <span>🩺 全章质量校审诊断报告</span>
            {latestReview ? (
              <Badge tone={latestReview.report.passed ? "good" : "warn"}>
                {Number(latestReview.report.total_score).toFixed(1)}分 · {latestReview.report.passed ? "合格" : "需修复"}
              </Badge>
            ) : (
              <span className="muted small" style={{ fontSize: "11px" }}>(未校审)</span>
            )}
          </button>

          <button
            className={`workflow-nav-tab ${activeTab === "beat_studio" ? "workflow-tab-active" : ""}`}
            onClick={() => {
              setActiveTab("beat_studio");
              setEditing(false);
            }}
          >
            <span>🎬 拍子工坊与微调 (Beat Studio)</span>
          </button>
        </div>

        {/* ========================================================
            3. TAB 1: 章节正文阅读与润色
           ======================================================== */}
        {activeTab === "prose" && (
          <Card
            title={selected ? `第 v${selected.version} 版正文` : "正文阅读"}
            subtitle={
              selected?.is_current
                ? "当前主分支渲染版本 · 创作者可直接润色改字"
                : selected
                ? `历史只读版本（当前版本为 v${current?.version ?? "—"}）`
                : "还没有正文版本"
            }
            actions={
              <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
                {current && !immutable && (
                  <button
                    className={editing ? "primary small-btn" : "ghost small-btn"}
                    onClick={() => {
                      if (editing) {
                        setEditing(false);
                      } else {
                        setEditContent(content);
                        setEditing(true);
                        setEditSource("manual");
                        setPolishFactsCheck(null);
                      }
                    }}
                  >
                    {editing ? "👁️ 退出编辑模式" : "✏️ 润色/直改 (Polish)"}
                  </button>
                )}
                {current && !immutable && (
                  <button
                    className="ghost small-btn"
                    onClick={runAiEdit}
                    disabled={busy !== null}
                    title="风格审计 → 按问题单精修，产物只放进编辑框，保存仍由你决定"
                  >
                    {busy === "ai_edit" ? <Spinner label="AI 精修中…" /> : "✨ AI 精修"}
                  </button>
                )}
              </div>
            }
          >
            {editProposal && editProposal.audit.status !== "clean" && (
              <div
                className="check-banner"
                style={{
                  marginBottom: "16px",
                  background: "var(--bg)",
                  border: "1px solid var(--line)",
                  padding: "10px 12px",
                }}
              >
                <b>🔍 风格问题单</b>
                <span className="muted small" style={{ marginLeft: 8 }}>
                  {editProposal.audit.summary
                    ? `critical ${editProposal.audit.summary.critical_count} / major ${editProposal.audit.summary.major_count} / minor ${editProposal.audit.summary.minor_count}`
                    : `${editProposal.audit.issues.length} 项`}
                  {editProposal.blocked_reason ? ` · ${editProposal.blocked_reason}` : ""}
                </span>
                <ul style={{ margin: "6px 0 0 18px", padding: 0, fontSize: "12px" }}>
                  {editProposal.audit.issues
                    .filter((i) => i.severity !== "minor")
                    .map((issue) => (
                      <li key={issue.issue_id}>
                        <Badge tone={issue.severity === "critical" ? "bad" : "warn"}>
                          {STYLE_ISSUE_LABEL[issue.issue_type] ?? issue.issue_type}
                        </Badge>{" "}
                        <span className="muted">「{issue.location.start_quote}」</span>
                        {issue.diagnosis ? ` ${issue.diagnosis}` : ""}
                        {issue.recommended_action ? (
                          <span className="muted"> → {issue.recommended_action}</span>
                        ) : null}
                      </li>
                    ))}
                </ul>
              </div>
            )}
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
                      {item.needle ?? describeDeltaValue(item.to_value)}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {editing ? (
              <div style={{ display: "flex", flexDirection: "column", gap: "12px" }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span className="muted small">
                    💡 创作者正文直改通道：修改后将自动保存为全新正文版本，并执行第二层事实对账（Facts Check）。已定稿后严格只读。
                  </span>
                  <span className="muted small">
                    {editSource === "ai" ? (
                      <Badge tone="accent">AI 建议稿 · 未保存</Badge>
                    ) : (
                      "手改"
                    )}
                    {" · "}当前字数: <b>{editContent.length}</b> 字
                  </span>
                </div>
                <textarea
                  rows={20}
                  value={editContent}
                  onChange={(e) => {
                    setEditContent(e.target.value);
                    // 作者一旦动手，「AI 建议稿」这个标签就不再成立：后面保存的
                    // 是他改过的稿子。标签不跟着变，作者会以为自己存的是 AI 原稿。
                    setEditSource("manual");
                  }}
                  style={{
                    width: "100%",
                    padding: "16px",
                    backgroundColor: "var(--bg)",
                    border: "1px solid var(--line)",
                    borderRadius: "6px",
                    color: "var(--text)",
                    fontFamily: "monospace",
                    fontSize: "14px",
                    lineHeight: 1.7,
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
              <div>
                {selected && !selected.is_current && (
                  <div className="check-banner" style={{ marginBottom: "16px" }}>
                    <b>正在查看历史版本 v{selected.version}</b>
                    <span>当前版本是 v{current?.version ?? "—"}。历史正文只读。</span>
                  </div>
                )}

                <div className="prose-reading-desk">
                  <article className="prose">
                    {content ? (
                      content
                        .split(/\n{2,}/)
                        .filter((paragraph) => paragraph.trim())
                        .map((paragraph, index) => <p key={index}>{paragraph}</p>)
                    ) : (
                      <div style={{ textAlign: "center", padding: "40px 0" }}>
                        <Empty>还没有正文。点击上方【开始渲染正文】生成第 1 版。</Empty>
                      </div>
                    )}
                  </article>
                </div>

                {content && (
                  <div
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      marginTop: "20px",
                      padding: "14px 18px",
                      background: "rgba(255, 255, 255, 0.02)",
                      border: "1px solid var(--line-soft)",
                      borderRadius: "8px",
                      flexWrap: "wrap",
                      gap: "10px",
                    }}
                  >
                    <div>
                      <span className="small" style={{ fontWeight: 500 }}>
                        本章正文阅读完毕
                      </span>
                      <p className="muted small" style={{ margin: "2px 0 0" }}>
                        最后更新于 {formatTime(selected?.created_at)} · 基于状态 v{selected?.state_version ?? "—"}
                      </p>
                    </div>

                    <div style={{ display: "flex", gap: "10px", alignItems: "center" }}>
                      {latestReview ? (
                        <button
                          className="primary small-btn"
                          onClick={() => setActiveTab("review")}
                        >
                          👉 查看全章质量校审诊断报告 ({Number(latestReview.report.total_score).toFixed(1)}分 · {latestReview.report.passed ? "合格" : "待改"})
                        </button>
                      ) : (
                        <button
                          className="primary small-btn"
                          onClick={async () => {
                            await review();
                            setActiveTab("review");
                          }}
                          disabled={busy !== null || !current || immutable}
                        >
                          {busy === "review" ? <Spinner label="全章校审中…" /> : "🔍 立即执行全章质量校审"}
                        </button>
                      )}
                    </div>
                  </div>
                )}
              </div>
            )}
          </Card>
        )}

        {/* ========================================================
            4. TAB 2: 全章质量校审诊断报告
           ======================================================== */}
        {activeTab === "review" && (
          <Card
            title="全章质量校审诊断报告"
            subtitle="创作契约与定稿硬门禁 · 文本病灶与定向问题单 · 商业网文多维量表评分"
          >
            {!latestReview ? (
              <div style={{ textAlign: "center", padding: "36px 20px" }}>
                <Empty>当前版本尚未执行全章质量校审。</Empty>
                <p className="muted small" style={{ marginTop: "8px", marginBottom: "16px" }}>
                  校审将对正文字数门禁、规划钩子兑现、防OOC、节奏去水与爽点量表进行深度商业质检。
                </p>
                {current && !immutable && (
                  <button className="primary" onClick={review} disabled={busy !== null}>
                    {busy === "review" ? <Spinner label="全章校审中…" /> : "🔍 立即执行全章质量校审"}
                  </button>
                )}
              </div>
            ) : (
              <div>
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    paddingBottom: "14px",
                    borderBottom: "1px solid var(--line-soft)",
                    flexWrap: "wrap",
                    gap: "12px",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: "16px" }}>
                    <div className={`score-ring ${latestReview.report.passed ? "ring-good" : "ring-bad"}`}>
                      <b>{Number(latestReview.report.total_score).toFixed(1)}</b>
                      <span>第 {latestReview.report.round} 轮</span>
                    </div>
                    <div>
                      <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                        <h4 style={{ margin: 0, fontSize: "16px" }}>
                          {latestReview.report.passed ? "校审合格，放行定稿" : "校审未达标，定稿拦截"}
                        </h4>
                        <Badge tone={latestReview.report.passed ? "good" : "warn"}>
                          {latestReview.report.passed ? "通过" : "需修复"}
                        </Badge>
                      </div>
                      <p className="muted small" style={{ margin: "4px 0 0" }}>
                        硬指标门禁：{latestReview.report.hard_passed ? "✅ 全部合格" : "❌ 存在违背"} ·{" "}
                        校审时间：{formatTime(latestReview.report.created_at)}
                        {reviews.length > 1 ? ` · 累计 ${reviews.length} 轮记录` : ""}
                      </p>
                    </div>
                  </div>

                  <div style={{ display: "flex", gap: "10px", alignItems: "center" }}>
                    <button
                      className="ghost small-btn"
                      onClick={() => {
                        setActiveTab("prose");
                        setEditing(true);
                      }}
                    >
                      ✏️ 切换到正文润色修病灶
                    </button>
                    {current && !immutable && (
                      <button className="ghost small-btn" onClick={review} disabled={busy !== null}>
                        {busy === "review" ? <Spinner label="重新校审中…" /> : "🔄 重新全章校审"}
                      </button>
                    )}
                    {latestReview.report.passed && !immutable && (
                      <button className="primary small-btn" onClick={finalize} disabled={busy !== null}>
                        {busy === "finalize" ? <Spinner label="定稿中…" /> : "🏆 定稿并入库"}
                      </button>
                    )}
                  </div>
                </div>

                {!latestReview.report.passed && (
                  <div className="check-banner check-bad" style={{ marginTop: "14px", marginBottom: "0" }}>
                    <b>⚠️ 定稿门禁拦截中</b>
                    <span>
                      当前版本未达到发布标准。请根据下方「创作契约硬校验」与「文本病灶问题单」点击上方【✏️ 切换到正文润色修病灶】修复正文，或在导演台重新规划后再次校审。
                    </span>
                  </div>
                )}

                <div className="review-three-pillars">
                  {/* ① 创作契约与硬校验门禁 */}
                  <div className="review-pillar">
                    <div className="review-pillar-head">
                      <h5 className="review-pillar-title">
                        <span>🛡️ 创作契约与硬校验</span>
                      </h5>
                      <Badge tone={latestReview.report.hard_passed ? "good" : "bad"}>
                        {latestReview.report.hard_passed ? "全部合格" : "存在拦截项"}
                      </Badge>
                    </div>

                    <p className="muted small" style={{ margin: 0 }}>
                      硬校验未通过将绝对拦截定稿入库，确保正文字数与核心基线符合预期。
                    </p>

                    <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
                      {Object.entries(latestReview.report.hard_checks).map(([key, value]) => {
                        const detail =
                          value && typeof value === "object"
                            ? (value as Record<string, unknown>)
                            : null;
                        const isHard = detail ? detail.hard !== false : true;
                        const ok = detail
                          ? isHard
                            ? detail.in_range !== false
                            : true
                          : Boolean(value);

                        return (
                          <div
                            key={key}
                            className={`hard-check-card ${ok ? "check-passed" : "check-failed"}`}
                          >
                            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                              <span style={{ fontWeight: 500, fontSize: "13px" }}>
                                {ok ? "✅" : "❌"} {HARD_CHECK_LABEL[key] ?? key}
                              </span>
                              <Badge tone={isHard ? (ok ? "good" : "bad") : "neutral"}>
                                {isHard ? "强制门禁" : "参考指标"}
                              </Badge>
                            </div>

                            {key === "chapter_length" && detail && (
                              <div className="muted small" style={{ fontSize: "11px", lineHeight: 1.5, marginTop: "2px" }}>
                                实际: <b>{String(detail.words)}</b> 字 · 目标: {String(detail.target_words)} 字
                                <br />
                                可接受区间: [
                                {String(detail.accept_min ?? detail.range_min)} ~{" "}
                                {String(detail.accept_max ?? detail.range_max)}] 字
                                {detail.range_min !== undefined && (
                                  <span className="muted">
                                    （平台 {String(detail.range_min)}~{String(detail.range_max)}）
                                  </span>
                                )}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </div>

                  {/* ② 文本病灶与待修问题单 */}
                  <div className="review-pillar">
                    <div className="review-pillar-head">
                      <h5 className="review-pillar-title">
                        <span>🩺 文本病灶与问题单</span>
                      </h5>
                      <Badge tone={latestReview.issues.length === 0 ? "good" : "warn"}>
                        {latestReview.issues.length === 0 ? "无病灶" : `${latestReview.issues.length} 项待修`}
                      </Badge>
                    </div>

                    {/* 规划钩子兑现卡片 */}
                    {Boolean(latestReview.report.text_checks?.hook_payoff) &&
                      typeof latestReview.report.text_checks?.hook_payoff === "object" && (
                        (() => {
                          const check = latestReview.report.text_checks.hook_payoff as {
                            planned_hook?: string;
                            present?: boolean;
                            evidence?: string;
                            note?: string;
                          };
                          return (
                            <div
                              style={{
                                background: "rgba(255, 255, 255, 0.02)",
                                border: `1px solid ${check.present ? "rgba(116, 191, 156, 0.3)" : "rgba(217, 124, 109, 0.3)"}`,
                                borderRadius: "6px",
                                padding: "10px",
                              }}
                            >
                              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "4px" }}>
                                <span style={{ fontWeight: 500, fontSize: "12px" }}>
                                  {check.present ? "🪝 规划钩子已兑现" : "⚠️ 规划钩子未兑现"}
                                </span>
                                <Badge tone={check.present ? "good" : "bad"}>{check.present ? "有效" : "脱节"}</Badge>
                              </div>
                              {check.planned_hook && (
                                <div className="muted small" style={{ fontSize: "11px", marginBottom: "2px" }}>
                                  <b>规划目标：</b>{check.planned_hook}
                                </div>
                              )}
                              {check.evidence && (
                                <div className="muted small" style={{ fontSize: "11px", marginBottom: "2px" }}>
                                  <b>章末实写：</b>…{check.evidence}
                                </div>
                              )}
                              {check.note && (
                                <div className="muted small" style={{ fontSize: "11px", color: check.present ? "var(--good)" : "var(--bad)" }}>
                                  {check.note}
                                </div>
                              )}
                            </div>
                          );
                        })()
                      )}

                    {/* 其它文本校验状态标签 */}
                    <div style={{ display: "flex", flexWrap: "wrap", gap: "6px" }}>
                      {Object.entries(latestReview.report.text_checks).map(([key, value]) => {
                        if (key === "hook_payoff") return null;
                        const ok = Boolean(value);
                        return (
                          <div
                            key={key}
                            style={{
                              display: "inline-flex",
                              alignItems: "center",
                              gap: "4px",
                              fontSize: "11px",
                              padding: "3px 8px",
                              background: ok ? "rgba(116, 191, 156, 0.08)" : "rgba(217, 124, 109, 0.08)",
                              borderRadius: "4px",
                              border: `1px solid ${ok ? "rgba(116, 191, 156, 0.25)" : "rgba(217, 124, 109, 0.25)"}`,
                            }}
                          >
                            <span>{ok ? "✅" : "❌"}</span>
                            <span>{DIMENSION_LABEL[key] ?? TEXT_CHECK_LABEL[key] ?? key}</span>
                          </div>
                        );
                      })}
                    </div>

                    {/* 问题单列表 */}
                    {latestReview.issues.length === 0 ? (
                      <div
                        style={{
                          textAlign: "center",
                          padding: "16px 8px",
                          background: "rgba(116, 191, 156, 0.03)",
                          borderRadius: "6px",
                          border: "1px dashed rgba(116, 191, 156, 0.2)",
                        }}
                      >
                        <span className="small" style={{ color: "var(--good)" }}>
                          ✨ 本章正文暂无结构性病灶，品质优良
                        </span>
                      </div>
                    ) : (
                      <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
                        {latestReview.issues.map((issue) => (
                          <div
                            key={issue.id}
                            className={`issue-card ${issue.severity === "high" ? "issue-card-high" : "issue-card-warn"}`}
                          >
                            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                              <Badge tone={issue.severity === "high" ? "bad" : "warn"}>
                                {DIMENSION_LABEL[issue.dimension] ?? issue.dimension} · {issue.severity === "high" ? "高危病灶" : "优化项"}
                              </Badge>
                            </div>
                            <p style={{ margin: 0, fontSize: "12px", lineHeight: 1.5, color: "var(--text)" }}>
                              {issue.fix_instruction || issue.evidence}
                            </p>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>

                  {/* ③ 商业网文多维量表评分 */}
                  <div className="review-pillar">
                    <div className="review-pillar-head">
                      <h5 className="review-pillar-title">
                        <span>📊 七维量表评分</span>
                      </h5>
                      <span className="muted small">
                        总分 <b>{Number(latestReview.report.total_score).toFixed(1)}</b>
                      </span>
                    </div>

                    <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
                      {Object.entries(latestReview.report.dimensions).map(([key, value]) => {
                        const scale = DIMENSION_SCALE[key] ?? { max: 100, hint: "" };
                        const numVal = Number(value);
                        const pct = Math.min(100, Math.max(0, (numVal / scale.max) * 100));
                        const isPassing = scale.max === 10 ? numVal >= 7 : numVal >= 70;

                        return (
                          <div key={key} title={scale.hint}>
                            <div
                              style={{
                                display: "flex",
                                justifyContent: "space-between",
                                alignItems: "baseline",
                                marginBottom: "3px",
                              }}
                            >
                              <span className="small" style={{ fontWeight: 500 }}>
                                {DIMENSION_LABEL[key] ?? key}
                              </span>
                              <span className="small">
                                <b style={{ color: isPassing ? "var(--good)" : "var(--warn)" }}>
                                  {numVal.toFixed(1)}
                                </b>
                                <span className="muted small"> / {scale.max}</span>
                              </span>
                            </div>
                            <Progress value={pct} />
                          </div>
                        );
                      })}
                    </div>

                    <p className="muted small" style={{ margin: "4px 0 0", fontSize: "11px", lineHeight: 1.4 }}>
                      💡 提示：及格标准取自平台配置规范；章末钩子为 0~10 量表（≥7 及格），其余各维度均为 0~100 量表（≥70 及格）。
                    </p>
                  </div>
                </div>
              </div>
            )}
          </Card>
        )}

        {/* ========================================================
            5. TAB 3: 拍子工坊与微调 (Beat Studio)
           ======================================================== */}
        {activeTab === "beat_studio" && (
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
      </div>

      {/* ========================================================
          右侧随身看板（Context Inspector 320px）
         ======================================================== */}
      <aside className="manuscript-side">
        {/* 本章创作契约（不再有路标：蓝图只给要素与钩子） */}
        <Card title="本章创作契约" subtitle="大纲规划的核心交付目标与约束。">
          <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
            <div className="review-gate-metric">
              <span className="muted">本章规划爽点</span>
              <span className="small" style={{ fontWeight: 500, textAlign: "right" }}>
                {chapter.promised_payoff ?? "未设定"}
              </span>
            </div>

            <div className="review-gate-metric">
              <span className="muted">章末钩子</span>
              <span className="small" style={{ fontWeight: 500, textAlign: "right" }}>
                {chapter.hook_type ? (hookLabels[chapter.hook_type] ?? chapter.hook_type) : "未规划"}
              </span>
            </div>

            <div className="review-gate-metric">
              <span className="muted">状态目标</span>
              <span className="small" style={{ fontWeight: 500 }}>
                v{chapter.state_version_after ?? "—"}
              </span>
            </div>

            {gate && (
              <div className="review-gate-metric">
                <span className="muted">结构完成度</span>
                <span className="small" style={{ fontWeight: 500 }}>
                  {(gate.completion * 100).toFixed(0)}%
                </span>
              </div>
            )}
          </div>
        </Card>

        {/* 质检门禁速览 */}
        <Card title="校审门禁速览" subtitle="定稿前必须通过硬指标与质量门禁。">
          {!latestReview ? (
            <div style={{ textAlign: "center", padding: "16px 0" }}>
              <Empty>还没有校审记录。</Empty>
              {current && !immutable && (
                <button
                  className="primary small-btn"
                  onClick={async () => {
                    await review();
                    setActiveTab("review");
                  }}
                  disabled={busy !== null}
                  style={{ marginTop: "12px", width: "100%" }}
                >
                  {busy === "review" ? <Spinner label="校审中…" /> : "🔍 立即执行校审"}
                </button>
              )}
            </div>
          ) : (
            <div className="review-gate-overview">
              <div className="review-head" style={{ marginBottom: "6px" }}>
                <div className={`score-ring ${latestReview.report.passed ? "ring-good" : "ring-bad"}`}>
                  <b>{Number(latestReview.report.total_score).toFixed(1)}</b>
                  <span>第 {latestReview.report.round} 轮</span>
                </div>
                <div>
                  <Badge tone={latestReview.report.passed ? "good" : "warn"}>
                    {latestReview.report.passed ? "✅ 检验合格" : "⚠️ 未达标拦截"}
                  </Badge>
                  <p className="muted small" style={{ margin: "4px 0 0" }}>
                    {formatTime(latestReview.report.created_at)}
                  </p>
                </div>
              </div>

              <div className="review-gate-metric">
                <span className="muted">硬性门禁指标</span>
                <b style={{ color: latestReview.report.hard_passed ? "var(--good)" : "var(--bad)" }}>
                  {latestReview.report.hard_passed ? "✅ 全部达标" : "❌ 存在违背"}
                </b>
              </div>

              {/* 把「被什么卡住」写出来。只说「存在违背」时，作者只能去翻长报告，
                  而最常见的两种卡点（字数额度、模型故障降级）其实一句话就能点明。 */}
              {(() => {
                const checks = (latestReview.report.hard_checks ?? {}) as Record<string, any>;
                const notes: string[] = [];
                if (checks.model_degraded) {
                  notes.push("本次审稿模型调用失败，用的是兜底分数——判定不可信，请重新校审");
                }
                const lengthCheck = checks.chapter_length;
                if (lengthCheck && lengthCheck.in_range === false) {
                  notes.push(
                    `正文字数 ${lengthCheck.words} 字，不在 ${lengthCheck.accept_min}~${lengthCheck.accept_max} 字区间` +
                      `（目标 ${lengthCheck.target_words ?? "—"} 字）`
                  );
                }
                if (notes.length === 0) return null;
                return (
                  <ul className="plain-list small" style={{ margin: "2px 0 0", color: "var(--warn)" }}>
                    {notes.map((note) => (
                      <li key={note}>⚠️ {note}</li>
                    ))}
                  </ul>
                );
              })()}

              <div className="review-gate-metric">
                <span className="muted">待修病灶项</span>
                <b style={{ color: latestReview.issues.length === 0 ? "var(--good)" : "var(--warn)" }}>
                  {latestReview.issues.length === 0 ? "0 项（优秀）" : `${latestReview.issues.length} 项待改`}
                </b>
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: "8px", marginTop: "4px" }}>
                <button
                  className="ghost small-btn"
                  onClick={() => setActiveTab("review")}
                  style={{ width: "100%" }}
                >
                  👉 查看详细诊断报告 Tab
                </button>

                {latestReview.report.passed && !immutable && (
                  <button
                    className="primary small-btn"
                    onClick={finalize}
                    disabled={busy !== null}
                    style={{ width: "100%" }}
                  >
                    {busy === "finalize" ? <Spinner label="定稿中…" /> : "🏆 定稿并入库"}
                  </button>
                )}
              </div>
            </div>
          )}
        </Card>

        {/* 版本历史 */}
        <Card title="版本历史" subtitle="每次渲染均落盘存证；仅一个当前主版本。">
          {versions.length === 0 ? (
            <Empty>还没有渲染版本。</Empty>
          ) : (
            <ul className="version-list">
              {versions.map((version) => (
                <li key={version.id}>
                  <button
                    className={`version ${version.id === selectedId ? "version-active" : ""}`}
                    onClick={() => {
                      selectVersion(version);
                      setActiveTab("prose");
                    }}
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

        {/* 渲染规则与防坏红线 */}
        <Card title="系统规则">
          <ul className="plain-list small">
            <li>改剧情请回到导演台提交 Delta，而不是直接在正文改写核心事实。</li>
            <li>正文润色（Polish）将执行事实对账门禁（Facts Check），严禁删改已定事实。</li>
            <li>定稿入库后章节完全冻结；如需调整剧情需执行快照回滚。</li>
          </ul>
        </Card>

        {/* 校验历史从「创作流水线」迁来：那一栏删掉后，blocking 记录不能跟着
            消失——校审台正是作者找「这一章为什么被拦」的地方。 */}
        <ValidationHistoryPanel projectId={projectId} />
      </aside>
    </div>
  );
}
