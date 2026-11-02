const BASE = (import.meta.env.VITE_API_BASE as string | undefined) ?? "";

function idempotency(prefix: string): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

export class ApiError extends Error {
  status: number;
  code?: string;
  details?: unknown;

  constructor(status: number, message: string, code?: string, details?: unknown) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

type ErrorEnvelope = {
  code?: string;
  message?: string;
  details?: unknown;
};

function parseError(body: unknown): ErrorEnvelope | undefined {
  if (!body || typeof body !== "object") return undefined;
  // M1 §11: {"error": {code, message, details}}. Older builds answered with
  // FastAPI's {"detail": ...}; keep reading it so a stale deploy still renders.
  const envelope = body as { error?: ErrorEnvelope; detail?: ErrorEnvelope | string };
  if (envelope.error && typeof envelope.error === "object") return envelope.error;
  if (envelope.detail && typeof envelope.detail === "object") return envelope.detail;
  return undefined;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(`${BASE}${path}`, { ...init, headers });
  if (response.status === 204) {
    return undefined as T;
  }
  const text = await response.text();
  let body: unknown = null;
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = text;
    }
  }
  if (!response.ok) {
    const parsed = parseError(body);
    throw new ApiError(
      response.status,
      parsed?.message ?? `请求失败（${response.status}）`,
      parsed?.code,
      parsed?.details ?? body,
    );
  }
  return body as T;
}

export const api = {
  health: () => request<Record<string, unknown>>("/health"),
  genres: () => request<import("./types").Genre[]>("/api/genres"),
  platforms: () => request<import("./types").Platform[]>("/api/platforms"),

  listProjects: (params?: import("./types").ShelfQuery) => {
    const q = new URLSearchParams();
    if (params?.status) q.set("status", params.status);
    if (params?.genre) q.set("genre", params.genre);
    if (params?.q) q.set("q", params.q);
    if (params?.sort) q.set("sort", params.sort);
    if (params?.include_archived) q.set("include_archived", "true");
    const qs = q.toString();
    return request<import("./types").ShelfBook[]>(`/api/projects${qs ? `?${qs}` : ""}`);
  },
  getProject: (id: string) => request<import("./types").ProjectDetail>(`/api/projects/${id}`),
  createProject: (payload: {
    title: string;
    seed_idea: string;
    genre_primary?: string;
    platform_id?: string;
    tone: Record<string, number>;
  }) =>
    request<{ project: import("./types").ProjectSummary; chapter_id: string }>(
      "/api/projects",
      { method: "POST", body: JSON.stringify(payload) },
    ),
  archiveProject: (id: string) =>
    request<void>(`/api/projects/${id}`, { method: "DELETE" }),
  /** Rename (title only) and/or walk the status matrix (§15.4). */
  updateProject: (
    id: string,
    payload: { title?: string; status?: import("./types").ShelfStatus },
  ) =>
    request<import("./types").ShelfBook>(`/api/projects/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  restoreProject: (id: string) =>
    request<import("./types").ShelfBook>(`/api/projects/${id}/restore`, { method: "POST" }),
  /**
   * 彻底删除一本**已归档**的小说。
   *
   * 用 POST 而不是 DELETE：要带上 `confirm_title` 让作者把书名打一遍，
   * 而带 body 的 DELETE 在各层代理里支持得并不一致。书名不匹配时后端返回
   * 422，状态不对（没归档）时返回 409——两种拒绝都不会删掉任何东西。
   */
  purgeProject: (id: string, confirmTitle: string) =>
    request<import("./types").PurgeProjectResult>(`/api/projects/${id}/purge`, {
      method: "POST",
      body: JSON.stringify({ confirm_title: confirmTitle }),
    }),
  resumeProject: (id: string) =>
    request<import("./types").ResumeTarget>(`/api/projects/${id}/resume`),
  saveSetupState: (
    id: string,
    payload: {
      step?: number;
      total_steps?: number;
      drafts?: Record<string, unknown>;
      title?: string;
    },
  ) =>
    request<{ project_id: string; setup_state: Record<string, unknown> }>(
      `/api/projects/${id}/setup`,
      { method: "PUT", body: JSON.stringify(payload) },
    ),
  createOnboardingDraft: (payload: {
    draft_id?: string;
    seed_idea: string;
    title?: string;
    genre_primary?: string;
    platform_id?: string;
    step?: number;
    drafts?: Record<string, unknown>;
  }) =>
    request<import("./types").ShelfBook>("/api/onboarding/drafts", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getState: (id: string) => request<import("./types").StateView>(`/api/projects/${id}/state`),
  getDeltas: (id: string) =>
    request<import("./types").DeltaSummary[]>(`/api/projects/${id}/deltas`),
  getChapters: (id: string) =>
    request<import("./types").Chapter[]>(`/api/projects/${id}/chapters`),
  getBible: (id: string) => request<Record<string, unknown>>(`/api/projects/${id}/bible`),
  getPlan: (id: string) => request<Record<string, unknown>>(`/api/projects/${id}/plan`),
  reconcile: (id: string) =>
    request<import("./types").ReconcileReport>(`/api/projects/${id}/state/reconcile`),

  createSession: (projectId: string, chapterId: string) =>
    request<import("./types").DirectorSession>(
      `/api/projects/${projectId}/chapters/${chapterId}/sessions`,
      { method: "POST" },
    ),
  getActiveSession: (projectId: string, chapterId: string) =>
    request<import("./types").ActiveSessionState>(
      `/api/projects/${projectId}/chapters/${chapterId}/session`,
    ),
  generateOptions: (projectId: string, sessionId: string) =>
    request<import("./types").DirectorOptionBatch>(
      `/api/projects/${projectId}/sessions/${sessionId}/options`,
      { method: "POST", headers: { "X-Idempotency-Key": idempotency("options") } },
    ),
  rerollOptions: (projectId: string, sessionId: string) =>
    request<import("./types").DirectorOptionBatch>(
      `/api/projects/${projectId}/sessions/${sessionId}/reroll`,
      { method: "POST", headers: { "X-Idempotency-Key": idempotency("reroll") } },
    ),
  /** PRD 15.6：被过滤的选项不展示，但保留「已过滤 N 项」的抽屉入口。 */
  getFilteredOptions: (projectId: string, sessionId: string) =>
    request<import("./types").FilteredOption[]>(
      `/api/projects/${projectId}/sessions/${sessionId}/filtered`,
    ),
  previewOption: (projectId: string, optionId: string) =>
    request<import("./types").DirectorPreview>(
      `/api/projects/${projectId}/options/${optionId}/preview`,
      { method: "POST" },
    ),
  selectOption: (
    projectId: string,
    sessionId: string,
    optionId: string,
    expectedStateVersion?: number | null,
  ) =>
    request<import("./types").CommitResult>(
      `/api/projects/${projectId}/sessions/${sessionId}/select`,
      {
        method: "POST",
        headers: { "X-Idempotency-Key": idempotency("select") },
        body: JSON.stringify({
          option_id: optionId,
          ...(expectedStateVersion == null
            ? {}
            : { expected_state_version: expectedStateVersion }),
        }),
      },
    ),
  /** FR-DIR-05 第一步：抽取 + 硬校验 + 人话摘要，不落状态。 */
  draftCustomInput: (projectId: string, sessionId: string, text: string) =>
    request<import("./types").CustomDraft>(
      `/api/projects/${projectId}/sessions/${sessionId}/custom/draft`,
      { method: "POST", body: JSON.stringify({ text }) },
    ),
  /** FR-DIR-05 第二步：作者确认草案后落库。 */
  commitCustomDraft: (
    projectId: string,
    sessionId: string,
    optionId: string,
    expectedStateVersion?: number | null,
  ) =>
    request<{ option: import("./types").DirectorOption; commit: import("./types").CommitResult }>(
      `/api/projects/${projectId}/sessions/${sessionId}/custom/commit`,
      {
        method: "POST",
        headers: { "X-Idempotency-Key": idempotency("custom-commit") },
        body: JSON.stringify({
          option_id: optionId,
          ...(expectedStateVersion == null
            ? {}
            : { expected_state_version: expectedStateVersion }),
        }),
      },
    ),
  customInput: (
    projectId: string,
    sessionId: string,
    text: string,
    expectedStateVersion?: number | null,
  ) =>
    request<{ option: import("./types").DirectorOption; commit: import("./types").CommitResult }>(
      `/api/projects/${projectId}/sessions/${sessionId}/custom`,
      {
        method: "POST",
        headers: { "X-Idempotency-Key": idempotency("custom") },
        body: JSON.stringify({
          text,
          ...(expectedStateVersion == null
            ? {}
            : { expected_state_version: expectedStateVersion }),
        }),
      },
    ),

  concludeSession: (projectId: string, sessionId: string) =>
    request<{
      status: string;
      session_id: string;
      chapter_status: string;
      structural_completion?: number;
      manual_conclude?: Record<string, unknown> | null;
    }>(`/api/projects/${projectId}/sessions/${sessionId}/conclude`, { method: "POST" }),

  /** 渲染闸门：未就绪时给出可执行的缺失项清单，而不是一句「未达标」。 */
  getRenderGate: (projectId: string, chapterId: string) =>
    request<import("./types").RenderGateReport>(
      `/api/projects/${projectId}/chapters/${chapterId}/render-gate`,
    ),
  /** FR-DIR-12：场景脚本卡（场景 → Beat → 主呈现的状态变化）。 */
  getScriptCards: (projectId: string, chapterId: string) =>
    request<import("./types").ScriptCardsResponse>(
      `/api/projects/${projectId}/chapters/${chapterId}/script-cards`,
    ),
  patchBeatSpec: (
    projectId: string,
    chapterId: string,
    beatId: string,
    body: { presentation_order?: string[]; must_not_include?: string[] },
  ) =>
    request<{
      beat_id: string;
      spec_id: string;
      spec_version: number;
      spec: Record<string, unknown>;
    }>(`/api/projects/${projectId}/chapters/${chapterId}/beats/${beatId}/spec`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),

  /** 钩子 / 爽点 / 拍子词表：前端标签与后端校验共用同一份定义。 */
  craftTaxonomy: () =>
    request<{
      hooks: Array<{
        code: string;
        label: string;
        guidance: string;
        strength: string;
        cooldown: number;
      }>;
      payoffs: Array<{ code: string; label: string; guidance: string }>;
      beats: Array<{ code: string; label: string; guidance: string }>;
    }>("/api/craft/taxonomy"),

  /** 滚动开卷：本卷写完后追加下一卷（章节 + 场 + 拍）。 */
  planNextVolume: (
    projectId: string,
    body: {
      title: string;
      goal: string;
      chapters: Array<{
        title: string;
        goal_text: string;
        must_happen?: string[];
        hook_type?: string | null;
        hook_text?: string | null;
        scenes: Array<{
          location_name: string;
          goal_text?: string;
          conflict?: string;
          summary?: string;
          beats: Array<{ beat_type?: string; summary: string }>;
        }>;
      }>;
      force?: boolean;
    },
  ) =>
    request<{
      plan_version_id: string;
      plan_version: number;
      volume_id: string;
      volume_ref_no: number;
      title: string;
      chapters: Array<{
        chapter_id: string;
        chapter_no: number;
        title: string;
        hook_type: string;
        status: string;
      }>;
      warnings: Array<Record<string, unknown>>;
    }>(`/api/projects/${projectId}/plan/volumes`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  listVersions: (projectId: string, chapterId: string) =>
    request<import("./types").ChapterVersion[]>(
      `/api/projects/${projectId}/chapters/${chapterId}/versions`,
    ),  getVersion: (projectId: string, chapterId: string, versionId: string) =>
    request<import("./types").ChapterVersion>(
      `/api/projects/${projectId}/chapters/${chapterId}/versions/${versionId}`,
    ),
  render: (projectId: string, chapterId: string) =>
    request<{
      chapter_version: import("./types").ChapterVersion;
      render_job: Record<string, unknown>;
      replay: boolean;
    }>(`/api/projects/${projectId}/chapters/${chapterId}/render`, {
      method: "POST",
      headers: { "X-Idempotency-Key": idempotency("render") },
    }),
  /**
   * 后台渲染：一章要跑几分钟，同步请求会撞客户端超时，前端也拿不到进度。
   * 返回的 `render_job_id` 用 `renderJob` 轮询；命中幂等键时 `queued=false`
   * 且直接带回已有的 `chapter_version`。
   */
  renderInBackground: (projectId: string, chapterId: string) =>
    request<{
      queued: boolean;
      render_job_id?: string;
      idempotency_key: string;
      status?: string;
      beats_total?: number;
      beats_done?: number;
      chapter_version?: import("./types").ChapterVersion;
      replay?: boolean;
    }>(`/api/projects/${projectId}/chapters/${chapterId}/render?background=true`, {
      method: "POST",
      headers: { "X-Idempotency-Key": idempotency("render") },
    }),
  renderJob: (projectId: string, chapterId: string, jobId: string) =>
    request<import("./types").RenderJob>(
      `/api/projects/${projectId}/chapters/${chapterId}/render-jobs/${jobId}`,
    ),
  /** 本章最近一次渲染任务：刷新页面后靠它把进度/失败原因找回来。 */
  latestRenderJob: (projectId: string, chapterId: string) =>
    request<{ job: import("./types").RenderJob | null }>(
      `/api/projects/${projectId}/chapters/${chapterId}/render-job`,
    ),
  /** 作者主动终止渲染：后台 task 会被取消，本章的渲染锁立刻释放。 */
  cancelRenderJob: (projectId: string, chapterId: string, jobId: string) =>
    request<import("./types").RenderJob>(
      `/api/projects/${projectId}/chapters/${chapterId}/render-jobs/${jobId}/cancel`,
      { method: "POST" },
    ),
  review: (projectId: string, chapterId: string) =>
    request<import("./types").ReviewBundle>(
      `/api/projects/${projectId}/chapters/${chapterId}/review`,
      { method: "POST" },
    ),
  listReviews: (projectId: string, chapterId: string) =>
    request<import("./types").ReviewBundle[]>(
      `/api/projects/${projectId}/chapters/${chapterId}/reviews`,
    ),
  finalize: (projectId: string, chapterId: string) =>
    request<{ chapter_id: string; status: string; snapshot_id: string | null }>(
      `/api/projects/${projectId}/chapters/${chapterId}/finalize`,
      { method: "POST" },
    ),

  previewRollback: (projectId: string, targetVersion: number) =>
    request<import("./types").RollbackPreview>(`/api/projects/${projectId}/rollback/preview`, {
      method: "POST",
      body: JSON.stringify({ target_version: targetVersion, note: "" }),
    }),
  rollback: (projectId: string, targetVersion: number, note: string) =>
    request<Record<string, unknown>>(`/api/projects/${projectId}/rollback`, {
      method: "POST",
      body: JSON.stringify({ target_version: targetVersion, note }),
    }),

  getModelConfig: () => request<import("./types").ModelConfig>("/api/model-config"),
  updateModelConfig: (payload: Partial<import("./types").ModelConfig>) =>
    request<import("./types").ModelConfig>("/api/model-config", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  testModelConnection: (payload?: {
    base_url?: string;
    api_key?: string;
    provider?: string;
    model?: string;
  }) =>
    request<import("./types").TestConnectionResult>("/api/model-config/test", {
      method: "POST",
      body: JSON.stringify(payload ?? {}),
    }),
  getLLMLogs: (params?: { limit?: number; node?: string; project_id?: string; status?: string }) => {
    const q = new URLSearchParams();
    if (params?.limit) q.set("limit", String(params.limit));
    if (params?.node) q.set("node", params.node);
    if (params?.project_id) q.set("project_id", params.project_id);
    if (params?.status) q.set("status", params.status);
    const qs = q.toString();
    return request<import("./types").LLMLogEntry[]>(`/api/logs/llm${qs ? `?${qs}` : ""}`);
  },
  getSystemLogs: (params?: { limit?: number; level?: string; search?: string }) => {
    const q = new URLSearchParams();
    if (params?.limit) q.set("limit", String(params.limit));
    if (params?.level) q.set("level", params.level);
    if (params?.search) q.set("search", params.search);
    const qs = q.toString();
    return request<import("./types").SystemLogEntry[]>(`/api/logs/system${qs ? `?${qs}` : ""}`);
  },
  /**
   * 一键清理所有运行日志：内存缓冲 + `logs/*.log` + `logs/llm.jsonl` + 轮转备份。
   * 不可撤销，所以显式带 `confirm=true`（服务端也会拒绝没有它的请求）。
   */
  clearLogs: () =>
    request<import("./types").ClearLogsResult>("/api/logs?confirm=true", {
      method: "DELETE",
    }),

  // ---- Onboarding Pipeline -------------------------------------------------
  getBenchmarks: (params?: { platform_id?: string; genre_primary?: string }) => {
    const q = new URLSearchParams();
    if (params?.platform_id) q.set("platform_id", params.platform_id);
    if (params?.genre_primary) q.set("genre_primary", params.genre_primary);
    const qs = q.toString();
    return request<import("./types").BenchmarkWork[]>(`/api/onboarding/benchmarks${qs ? `?${qs}` : ""}`);
  },
  analyzeIdea: (payload: { idea: string; genre_primary?: string; platform_id?: string }) =>
    request<import("./types").OnboardingAnalyzeResult>("/api/onboarding/analyze", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  evaluateMarketFit: (payload: {
    idea_summary: string;
    genre_primary: string;
    platform_id: string;
    benchmark_work_id?: string;
  }) =>
    request<import("./types").OnboardingMarketFitResult>("/api/onboarding/market-fit", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  generateWorldBible: (payload: {
    title: string;
    seed_idea: string;
    genre_primary: string;
    platform_id: string;
    golden_finger?: unknown;
    protagonist_name?: string;
  }) =>
    request<import("./types").OnboardingBibleResult>("/api/onboarding/generate-bible", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  generateStoryPlan: (payload: {
    title: string;
    genre_primary: string;
    platform_id: string;
    world_bible: unknown;
    characters: unknown[];
    /** FR-ONB-08: decides how many Beats each chapter gets. */
    length_preset?: "compact" | "standard" | "rich";
    /** FR-DIR-13: draft project whose author intent is injected into the plan. */
    project_id?: string | null;
  }) =>
    request<import("./types").OnboardingPlanResult>("/api/onboarding/generate-plan", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  completeOnboarding: (payload: {
    title: string;
    seed_idea: string;
    genre_primary: string;
    platform_id: string;
    tone?: Record<string, number>;
    world_bible: unknown;
    characters: unknown[];
    factions: unknown[];
    plan: unknown;
    /** Draft project created at step 1; reused instead of a second insert. */
    project_id?: string | null;
    selling_points?: string[];
    /** FR-ONB-08: persisted on every created chapter. */
    length_preset?: "compact" | "standard" | "rich";
  }) =>
    request<{ project_id: string; title: string; first_chapter_id: string; status: string }>(
      "/api/onboarding/complete",
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    ),

  // ---- Foreshadow Board ----------------------------------------------------
  getForeshadowBoard: (projectId: string) =>
    request<import("./types").ForeshadowBoardData>(`/api/projects/${projectId}/foreshadows/board`),

  // ---- Novel Export --------------------------------------------------------
  getExportPreview: (projectId: string) =>
    request<import("./types").ExportPreviewData>(`/api/projects/${projectId}/export/preview`),

  // ---- Multi-take Beat Rerendering -----------------------------------------
  rerenderBeat: (
    projectId: string,
    chapterId: string,
    beatId: string,
    payload: { style_preference: string; custom_instruction?: string }
  ) =>
    request<import("./types").BeatTake>(
      `/api/projects/${projectId}/chapters/${chapterId}/beats/${beatId}/rerender`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    ),
  getBeatTakes: (projectId: string, chapterId: string, beatId: string) =>
    request<import("./types").BeatTake[]>(
      `/api/projects/${projectId}/chapters/${chapterId}/beats/${beatId}/takes`
    ),
  adoptBeatTake: (projectId: string, chapterId: string, beatId: string, runId: string) =>
    request<{ status: string; run_id: string; beat_id: string }>(
      `/api/projects/${projectId}/chapters/${chapterId}/beats/${beatId}/takes/${runId}/adopt`,
      {
        method: "PUT",
      }
    ),

  // ---- Author Intent (FR-DIR-13 作者意图控制面) -----------------------------
  getIntent: (projectId: string) =>
    request<import("./types").ProjectIntent>(`/api/projects/${projectId}/intent`),

  updateIntent: (
    projectId: string,
    payload: { author_intent?: string; current_focus?: string }
  ) =>
    request<import("./types").ProjectIntent>(`/api/projects/${projectId}/intent`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  // ---- Drift Hint (FR-DIR-14 可忽略的偏航软提示) ---------------------------
  ignoreDrift: (projectId: string, chapterId: string, stateVersion: number, note = "") =>
    request<{ ignored: boolean; chapter_id: string; state_version: number }>(
      `/api/projects/${projectId}/chapters/${chapterId}/drift/ignore`,
      {
        method: "POST",
        body: JSON.stringify({ state_version: stateVersion, note }),
      }
    ),

  // ---- Chapter Settings (FR-ONB-08 篇幅档位) -------------------------------
  updateChapterSettings: (
    projectId: string,
    chapterId: string,
    lengthPreset: "compact" | "standard" | "rich"
  ) =>
    request<{
      chapter: import("./types").Chapter;
      length_plan: {
        preset: string;
        target_words: number;
        beat_count: number;
        beat_words: number;
        range_min: number;
        range_max: number;
      };
      current_word_count: number | null;
      needs_rerender: boolean;
    }>(`/api/projects/${projectId}/chapters/${chapterId}`, {
      method: "PATCH",
      body: JSON.stringify({ length_preset: lengthPreset }),
    }),

  // ---- Author Direct Text Polish (PRD Safe Channel) ------------------------
  polishChapter: (
    projectId: string,
    chapterId: string,
    payload: { content: string; reason?: string }
  ) =>
    request<{
      chapter_version: import("./types").ChapterVersion;
      facts_check: {
        total_facts: number;
        missing_count: number;
        missing_facts: Array<{ beat_id?: string; entity_type?: string; field?: string; to_value?: unknown }>;
        unverifiable_count: number;
        scope: string;
        passed: boolean;
      };
    }>(`/api/projects/${projectId}/chapters/${chapterId}/polish`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  // ---- Transition Beat (Empty-delta Atmosphere Bridge) ----------------------
  createTransitionBeat: (
    projectId: string,
    chapterId: string,
    payload: { summary: string; scene_id?: string; seq?: number }
  ) =>
    request<import("./types").PlanBeat>(
      `/api/projects/${projectId}/chapters/${chapterId}/beats/transition`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    ),
};


/**
 * 页面正在卸载时的"最后一发"：不能 await，只能 keepalive。
 *
 * 浏览器后退、关标签页都会直接销毁组件，来不及等一个普通请求回来。这里只
 * 发还没落盘的键，失败也不重试——重试没有意义，页面已经走了。
 */
export function sendSetupStateBeacon(
  id: string,
  payload: { step?: number; drafts?: Record<string, unknown>; title?: string },
): void {
  try {
    void fetch(`${BASE}/api/projects/${id}/setup`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      keepalive: true,
    });
  } catch {
    /* 尽力而为：没有别的办法了 */
  }
}
