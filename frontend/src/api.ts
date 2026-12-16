const BASE = (import.meta.env.VITE_API_BASE as string | undefined) ?? "";

function idempotency(prefix: string): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

/**
 * 请求关联 id。
 *
 * 带上 `X-Task-Id`，服务端就能把这次请求里发出的**每一次模型调用**登记成
 * 独立任务（右下角面板显示「现在在跑什么、跑了多久」，任务日志里能逐条终止），
 * 并在作者终止任意一条之后拦住同一请求里后续的调用。
 *
 * 由 `request()` 给**所有写操作**统一加，而不是各个方法自己加——手写会漏，
 * 而漏掉的那个恰好是自动巡航这种最该能停的（它一次请求连发 N 次调用）。
 *
 * 只传 id、不传标题：HTTP 头必须是 ASCII，而任务名是中文。标题由后端用网关里的
 * `task_name` 填——那本来就是「制定单元剧情弧与局面卡」这种给人看的名字，
 * 比前端猜一个准。
 */
function taskHeaders(): Record<string, string> {
  // 先叫醒任务面板，再发请求。否则作者点完按钮，面板要等下一个轮询周期
  // （空闲时 10 秒）才出现，观感上就是「点了没反应」。
  for (const listener of taskStartListeners) listener();
  return {
    "X-Task-Id": `t-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`,
  };
}

type TaskStartListener = () => void;

const taskStartListeners = new Set<TaskStartListener>();

/**
 * 订阅「有长任务开始了」。返回取消订阅的函数。
 *
 * 只解决一件事：把「点了按钮」和「面板出现」之间的延迟压到一次请求的时间。
 * 光靠轮询做不到——空闲时的轮询间隔是 10 秒，而任务通常 20 秒就跑完了。
 */
export function onTaskStarted(listener: TaskStartListener): () => void {
  taskStartListeners.add(listener);
  return () => {
    taskStartListeners.delete(listener);
  };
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

// ---------------------------------------------------------------------------
// Request Deduplication & SWR / Short-TTL Cache
// ---------------------------------------------------------------------------

interface RequestOptions extends RequestInit {
  bypassCache?: boolean;
}

let cacheEpoch = 0;
const inFlightGetRequests = new Map<string, Promise<unknown>>();
const shortTtlGetCache = new Map<string, { data: unknown; timestamp: number }>();

// 默认 1500ms 缓存：吸收 React 18 StrictMode 两次挂载与多子组件同屏并发 GET，
// 同时保证切换页面时即时呈现且后台无重复双发。
const DEFAULT_GET_CACHE_TTL_MS = 1500;

// 不走缓存的实时轮询接口
const NO_CACHE_PREFIXES = ["/api/logs/", "/api/tasks"];

/**
 * 清除 GET 缓存与在途请求。所有 POST/PUT/DELETE 写操作成功前后会自动清空，
 * 也可以在需要强制刷新数据时手动调用。
 */
export function clearApiCache(pathPrefix?: string): void {
  cacheEpoch++;
  inFlightGetRequests.clear();
  if (!pathPrefix) {
    shortTtlGetCache.clear();
    return;
  }
  for (const key of shortTtlGetCache.keys()) {
    if (key.includes(pathPrefix)) {
      shortTtlGetCache.delete(key);
    }
  }
}

async function doFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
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

async function request<T>(path: string, init: RequestOptions = {}): Promise<T> {
  const method = (init.method || "GET").toUpperCase();

  // 所有非 GET 的变更操作（POST/PUT/DELETE/PATCH）：
  // 1. 绝不缓存，不走合流去重
  // 2. 发起前及完成后双重清理，防止在途 GET 脏数据回填导致读到写前旧状态
  // 3. 一律带上请求关联 id：后端据此在作者终止后拦住同一请求里**后续**的模型
  //    调用。不在这里统一加的话，只有零星几个方法带票，自动巡航那种连发
  //    多次调用的动作会「停一拍、下一拍接着跑」。
  if (method !== "GET") {
    const headers = new Headers(init.headers as HeadersInit | undefined);
    for (const [key, value] of Object.entries(taskHeaders())) {
      headers.set(key, value);
    }
    clearApiCache();
    try {
      return await doFetch<T>(path, { ...init, headers });
    } finally {
      clearApiCache();
    }
  }

  const isNoCache = init.bypassCache || NO_CACHE_PREFIXES.some((p) => path.startsWith(p));
  const cacheKey = path;

  // 1. 若在短 TTL 缓存期内且未要求绕过，返回深拷贝数据（保障不可变性）
  if (!isNoCache && shortTtlGetCache.has(cacheKey)) {
    const cached = shortTtlGetCache.get(cacheKey)!;
    if (Date.now() - cached.timestamp < DEFAULT_GET_CACHE_TTL_MS) {
      return (typeof cached.data === "object" && cached.data !== null
        ? structuredClone(cached.data)
        : cached.data) as T;
    }
    shortTtlGetCache.delete(cacheKey);
  }

  // 2. 若当前有相同路径的 GET 请求正在飞行中且允许缓存，合流复用同一个 Promise
  if (!isNoCache && inFlightGetRequests.has(cacheKey)) {
    return inFlightGetRequests.get(cacheKey) as Promise<T>;
  }

  // 3. 发起真实请求并登记在飞行映射中
  const currentEpoch = cacheEpoch;
  const fetchPromise = (async () => {
    try {
      const data = await doFetch<T>(path, init);
      // 仅在飞行期间未发生过 mutation 写操作时才沉淀入缓存
      if (!isNoCache && currentEpoch === cacheEpoch) {
        if (shortTtlGetCache.size > 50) {
          const now = Date.now();
          for (const [k, v] of shortTtlGetCache.entries()) {
            if (now - v.timestamp >= DEFAULT_GET_CACHE_TTL_MS) {
              shortTtlGetCache.delete(k);
            }
          }
        }
        shortTtlGetCache.set(cacheKey, { data, timestamp: Date.now() });
      }
      return data;
    } finally {
      if (!isNoCache) {
        inFlightGetRequests.delete(cacheKey);
      }
    }
  })();

  if (!isNoCache) {
    inFlightGetRequests.set(cacheKey, fetchPromise);
  }
  return fetchPromise;
}

export const api = {
  clearCache: (pathPrefix?: string) => clearApiCache(pathPrefix),
  invalidate: (pathPrefix?: string) => clearApiCache(pathPrefix),
  health: () => request<Record<string, unknown>>("/health"),

  /** 当前进程里登记的长任务（含刚结束几秒的，好让「已终止」看得见）。 */
  listTasks: (includeFinished = true) =>
    request<import("./types").TaskListResponse>(
      `/api/tasks?include_finished=${includeFinished ? "true" : "false"}`,
      { bypassCache: true },
    ),
  /** 终止一个任务：只掐这次请求里的模型调用，不撕开写库事务。 */
  cancelTask: (taskId: string) =>
    request<{ task: import("./types").TaskView }>(
      `/api/tasks/${encodeURIComponent(taskId)}/cancel`,
      { method: "POST" },
    ),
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
  /**
   * 一键彻底清除全部**已归档**的小说。
   *
   * 用户必须手动输入「确认删除全部书籍」放行。
   */
  purgeAllArchivedProjects: (confirmText: string) =>
    request<import("./types").PurgeAllArchivedResult>(
      `/api/projects/archived/purge-all`,
      {
        method: "POST",
        body: JSON.stringify({ confirm_text: confirmText }),
      },
    ),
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
    pov_mode?: import("./types").POVMode;
    story_scale?: import("./types").StoryScale;
    chapter_word_target?: number;
    word_count_target?: number;
    opening_style?: import("./types").OpeningStyle;
  }) =>
    request<import("./types").ShelfBook>("/api/onboarding/drafts", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  /**
   * 第 1 步的产物：主角最小人物行（设计文档 §4.1）。
   *
   * 先落库是因为第 2 步内核的 `protagonist_id` 是必填 UUID——内核排在建圣经
   * 之前，不能等到有完整人物卡才定身份。
   */
  saveProtagonist: (
    id: string,
    payload: { name: string; positioning?: string },
  ) =>
    request<{ id: string; name: string; role: string; positioning: string }>(
      `/api/projects/${id}/setup/protagonist`,
      { method: "POST", body: JSON.stringify(payload) },
    ),

  /**
   * 补写运行时的初始快照（`POST /genesis`，幂等）。
   *
   * 与第 6 步的 `generateGenesis` 不是一件事：这个接口不生成文档，它只是把
   * 「现在」写成 `state_snapshots(kind='initial')`，给「书建好了但原点缺失」的
   * 老项目补一张底片。新流程在建书事务里已经写过了。
   */
  ensureGenesis: (id: string) =>
    request<Record<string, unknown>>(`/api/projects/${id}/genesis`, {
      method: "POST",
    }),

  getState: (id: string) => request<import("./types").StateView>(`/api/projects/${id}/state`),
  /** 当前分支最新一份可还原快照（T=0 为 v0，之后每章定稿推进）。 */
  getCurrentState: (id: string) =>
    request<import("./types").CurrentStateView>(`/api/projects/${id}/state/current`),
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
      {
        method: "POST",
        headers: { "X-Idempotency-Key": idempotency("options") },
      },
    ),
  rerollOptions: (projectId: string, sessionId: string) =>
    request<import("./types").DirectorOptionBatch>(
      `/api/projects/${projectId}/sessions/${sessionId}/reroll`,
      {
        method: "POST",
        headers: { "X-Idempotency-Key": idempotency("reroll") },
      },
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
    ), getVersion: (projectId: string, chapterId: string, versionId: string) =>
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
  /**
   * V3 章节的整章成稿：排一个任务，再把旧链路的轮询接口用起来。
   *
   * 这类章节在 `beats` 表里没有行，逐拍渲染无从下手；成稿本身要跑 30~60 秒，
   * 所以走同一个 `render_jobs` 队列，进度、失败原因、终止都不用另做一套。
   */
  renderFromScenes: (
    projectId: string,
    chapterId: string,
    options?: {
      target_word_count?: number;
      render_mode?: "polish" | "verbatim_light";
    },
  ) =>
    request<{
      queued: boolean;
      render_job_id: string;
      beats_total: number;
    }>(`/api/projects/${projectId}/chapters/${chapterId}/execution/render-from-scenes`, {
      method: "POST",
      body: options ? JSON.stringify(options) : undefined,
    }),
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
  /**
   * 第 3 步（Stage 3 方案）：按**已确认的内核**生成 Novel Bible v0。不落库。
   *
   * 不传金手指：它属于第 2 步的身份，不在这一步重新创作。
   * 不传 seed_idea / 书名：圣经按内核长出来，冲突时改设定不改内核。
   */
  proposeBible: (
    projectId: string,
    payload: {
      kernel?: Record<string, unknown> | null;
      user_confirmed_decisions?: string[];
      additional_user_settings?: string;
      blueprint_only?: boolean;
    } = {},
  ) =>
    request<import("./types").BibleProposalResponse>(
      `/api/onboarding/bible?project_id=${projectId}`,
      { method: "POST", body: JSON.stringify(payload) },
    ),

  /**
   * 只补扩写：在已有骨架上跑指定波次。
   *
   * 与 `proposeBible` 分开是刻意的：那个会新建一版（骨架 + 扩写）。某一路偶发
   * 格式错就整份重抽，等于把已经扩写好的模块再赌一次，所以重试走这个。
   * `waves` 空 = 全部；可选 `wave1` / `wave2a` / `wave2b` / `wave2c`。
   */
  expandBible: (
    projectId: string,
    payload: {
      waves?: string[];
      kernel?: Record<string, unknown> | null;
      genesis?: Record<string, unknown> | null;
      opening_conditions?: Record<string, unknown> | null;
      user_confirmed_decisions?: string[];
      additional_user_settings?: string;
    } = {},
  ) =>
    request<import("./types").BibleProposalResponse>(
      `/api/onboarding/bible/expand?project_id=${projectId}`,
      { method: "POST", body: JSON.stringify(payload) },
    ),

  /** 打开「下一条要写的章」：没有章就现场排一张局面卡再建章。 */
  openNextChapter: (projectId: string) =>
    request<{
      created: boolean;
      chapter_id: string | null;
      chapter_no: number | null;
      source: string;
      title?: string;
      error?: string;
    }>(`/api/projects/${projectId}/execution/open`, { method: "POST" }),
  /**
   * 卷结构与第一卷章节骨架。只吃已确认的架构与已有细纲——
   * 卷划分的依据必须是弧，而不是模型对创意的二次想象。
   */
  generateVolumePlan: (payload: {
    architecture: Record<string, unknown>;
    planned_chapters?: Array<Record<string, unknown>>;
    story_scale?: string;
    word_count_target?: number;
    chapter_word_target?: number;
    project_id?: string | null;
  }) =>
    request<import("./types").VolumePlanDocument>("/api/onboarding/volume-plan", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  completeOnboarding: (payload: {
    /** 书名。可有可无：第 1 步不再让作者确认书名，缺省时服务端用「未命名」占位。 */
    title?: string;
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
    /** 故事内核：给了就按它派生契约，契约与章节在同一事务里落库。 */
    kernel?: import("./types").StoryKernel | null;
    /**
     * 第 4 步作者确认过的 Baseline Contract v0 文档。
     *
     * 不给就是「这本书没编译过契约」——服务端把 `world_bibles.contract`
     * 留 NULL，而不是写一份空文档：空文档和没文档在读取方看来完全一样，
     * 却会让作者以为这一步做过了。
     */
    contract?: import("./types").ContractDocument | null;
    /**
     * 第 3 步选定的开局选择（`OpeningSelection`）。
     *
     * 必须带选中的卡且 `confirmed=true`——服务端会用 `validate_selection` 挡下来：
     * Genesis 不可重写，不能在「不知道从哪一刻开始」的情况下冻结它。
     */
    opening_conditions?: import("./types").OpeningSelection | null;
    /**
     * 第 6 步确认过的 Genesis 文档。
     *
     * `lifecycle_status` 必须是 `confirmed`——服务端会用 `enforce_confirmed`
     * 挡下来：它是 L0 资产，写进快照就冻结，不能拿一份没人看过的初始状态开书。
     */
    genesis?: import("./types").GenesisDocument | null;
    /**
     * 第 7 步确认过的叙事架构文档。
     *
     * `design_status` 必须是 `confirmed`——服务端会用 `enforce_confirmed`
     * 挡下来：细纲是照着它写的，不能拿一份没人看过的设计当既定事实。
     */
    architecture?: import("./types").ArchitectureDocument | null;
    /**
     * 卷结构与第一卷章节骨架。给了就按它逐卷写 `goals`（volume 行），
     * 不给则退回「一卷 + plan.volume_goal」的老行为。
     */
    volume_plan?: import("./types").VolumePlanDocument | null;
    pov_mode?: import("./types").POVMode;
    story_scale?: import("./types").StoryScale;
    chapter_word_target?: number;
    word_count_target?: number;
    opening_style?: import("./types").OpeningStyle;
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
        /** 平台档案区间（只作参考展示） */
        range_min: number;
        range_max: number;
        /** 验收区间：目标 ±10% */
        accept_min: number;
        accept_max: number;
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

  // ---- Story Kernel (故事身份；契约由它派生) --------------------------------
  getKernel: (projectId: string) =>
    request<import("./types").KernelView>(`/api/projects/${projectId}/kernel`),

  /**
   * 让模型生成 Story Kernel（Stage 1 方案）。不落库，作者改完再 saveKernel。
   *
   * 入参就是 USER PROMPT 的全部占位符。缺省时服务端按
   * `setup_state.drafts` → `projects` 的列 → 平台默认值依次回退，
   * 所以第一屏没改过的项也可以不传。
   */
  proposeKernel: (
    projectId: string,
    payload: {
      raw_idea?: string;
      /** 兼容旧调用方：等价于 raw_idea。 */
      original_idea?: string;
      seed_idea?: string;
      constraints?: string;
      selected_genre?: string;
      tone_tags?: string[];
      avoid_tags?: string[];
      platform_id?: string;
      volume_tier?: string;
      target_total_words?: number;
      target_chapter_words?: number;
      pov_mode?: string;
      opening_preference?: string;
      /** 兼容旧调用方：题材 / 平台曾塞在这里。 */
      user_preferences?: unknown;
      user_constraints?: string;
    } = {},
  ) =>
    request<import("./types").KernelProposal>(
      `/api/projects/${projectId}/kernel/propose`,
      { method: "POST", body: JSON.stringify(payload) },
    ),

  /**
   * 第 4 步：把 Kernel + Bible 编译成 Baseline Contract v0（走模型）。
   *
   * 这里**没有**对应的「本地派生」版本可选：`/kernel/derive` 是纯函数把内核
   * 字段翻译成条款，模型没有参与，产出的不是契约而是内核的影子。第 4 步要的
   * 是「哪条设定值得变成硬约束」这个判断，只能由模型给。不落库——产物是草案。
   */
  compileContract: (
    projectId: string,
    payload: {
      kernel?: Record<string, unknown> | null;
      bible?: Record<string, unknown> | null;
      confirmed_decisions?: string[];
    },
  ) =>
    request<import("./types").ContractCompileResult>(
      `/api/projects/${projectId}/contract/baseline`,
      { method: "POST", body: JSON.stringify(payload) },
    ),

  /**
   * 读这本书**已确认**的契约文档（作者视角的那一份）。
   *
   * 与 `/contract/baseline` 的区别不是新旧，而是「草案 / 已落库」：
   * 编译接口每次都会重跑模型、不写库；这里读的是建书时随事务写进去的那一份。
   * 所以建书后作者回来看到的，和他在第 4 步点头的是同一份东西。
   */
  getContractDocument: (projectId: string) =>
    request<import("./types").ContractDocumentView>(
      `/api/projects/${projectId}/contract/document`,
    ),

  /**
   * 给旧契约补上缺失的文风护栏。
   *
   * 只从已确认内核的叙事基调派生 `style_and_tone_guard`，不改任何一条规则；
   * 幂等，护栏已齐备时原样返回。用于修复 2026-12-15 之前编译的旧契约。
   */
  repairContractGuard: (projectId: string) =>
    request<import("./types").ContractDocumentView>(
      `/api/projects/${projectId}/contract/document/repair-guard`,
      { method: "POST" },
    ),

  /**
   * 第 3 步：生成 3 个平行的 t=0 开局候选（OpeningProposal）。
   *
   * 这一步在 Bible **之前**：此刻还没有角色名与地点名，正是靠开局卡把它们定下来。
   * 所以只吃内核与作者偏好，不吃 Bible / 契约。
   *
   * **不落库**——候选是作者要挑的草案。作者选定后走 `generateOpeningPack`，
   * 一次生成 Bible 骨架 + Genesis。
   *
   * - 不满意可带 `avoid`（已否决的舞台 / 冲突模式）重新生成；
   * - 自己有想法就传 `manual_opening`：服务端把它实例化成 1 张卡，不生成候选。
   */
  proposeOpeningOptions: (
    projectId: string,
    payload: {
      kernel?: Record<string, unknown> | null;
      /** 作者补充的开局要求，逐条。 */
      preferences?: string[];
      /** 已经否决过的舞台 / 冲突模式，重新生成时累积传回。 */
      avoid?: string[];
      /** 开局强度偏好（`auto` / `in_medias_res` ...）。缺省读项目设置。 */
      opening_style?: string | null;
      /** 作者自己写的开局：给了就只产 1 张卡。 */
      manual_opening?: string | null;
    },
  ) =>
    request<import("./types").OpeningProposalResponse>(
      `/api/projects/${projectId}/opening/options`,
      { method: "POST", body: JSON.stringify(payload) },
    ),

  /**
   * 选定一张 t=0 卡后，一次生成开局包：最小 Bible 骨架 + Genesis。
   *
   * 对作者是一个动作；对服务端也是**一次**模型调用（同一份 JSON 里先写
   * bible、再写 genesis，Genesis 直接引用它刚写下的 ID）。三份产物一起落库：
   * Bible → `bibles` / `bible_*`；Genesis → `projects.genesis`；
   * 选中的卡 → `projects.opening_conditions`。
   *
   * `option` 与 `manual_opening` 二选一：传手写开局时服务端会先把它实例化成
   * 1 张卡，再走完全相同的流程。
   */
  generateOpeningPack: (
    projectId: string,
    payload: {
      option?: import("./types").OpeningShot | null;
      manual_opening?: string | null;
      kernel?: Record<string, unknown> | null;
      opening_style?: string | null;
      variation_axis?: string;
      force?: boolean;
    },
  ) =>
    request<import("./types").OpeningPackResult>(
      `/api/projects/${projectId}/opening/pack`,
      { method: "POST", body: JSON.stringify(payload) },
    ),

  /**
   * 读这本书**已选定**的开局卡。
   *
   * 与 `proposeOpeningOptions` 的区别不是新旧，而是「草案 / 已落库」。
   */
  getOpening: (projectId: string) =>
    request<import("./types").OpeningView>(`/api/projects/${projectId}/opening`),

  /**
   * 第 6 步：生成 Genesis 初始世界状态（Stage 6）。
   *
   * 这一步**必须走模型**：从已确认的内核/设定/契约/开局条件推出「那一刻世界
   * 客观上是什么样」，是判断，不是模板能填的。
   *
   * 服务端不落库——产物是作者要确认的草案。确认走 `confirmGenesis`，建书时
   * 再带 `genesis` 一起落库并随快照冻结。
   *
   * 刻意不传 Plan：Plan 要建立在 Genesis 之上（这一刻之后怎么演），反过来
   * 会让模型拿一份已经写死的细纲倒推初始状态。
   */
  generateGenesis: (
    projectId: string,
    payload: {
      kernel?: Record<string, unknown> | null;
      bible?: Record<string, unknown> | null;
      contract?: Record<string, unknown> | null;
      opening_conditions?: Record<string, unknown> | null;
    },
  ) =>
    request<import("./types").GenesisGenerateResult>(
      `/api/projects/${projectId}/genesis/generate`,
      { method: "POST", body: JSON.stringify(payload) },
    ),

  /**
   * 确认 Genesis：草案 → 已确认，并落库。
   *
   * 确认之后不可覆盖：要改初始状态只能开修订版本并重放。所以这里必须把
   * **作者眼前那一份**原样回传，不能让服务端另算一份。
   */
  confirmGenesis: (
    projectId: string,
    payload: {
      document: import("./types").GenesisDocument;
      opening_conditions?: Record<string, unknown> | null;
    },
  ) =>
    request<import("./types").GenesisView>(`/api/projects/${projectId}/genesis/confirm`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  /** 读这本书已落库的 Genesis（成书后的只读页）。 */
  getGenesis: (projectId: string) =>
    request<import("./types").GenesisView>(`/api/projects/${projectId}/genesis`),

  /**
   * 第 7 步：生成 Narrative Architecture（Stage 7）。
   *
   * 五份输入全是已确认的上游。服务端不落库——产物是作者要确认的设计草案。
   * 确认走 `confirmArchitecture`，建书时再带 `architecture` 一起落库。
   *
   * 刻意不传 Plan：架构要回答「故事怎么走完」，细纲是照着它写的。反过来拿
   * 一份已经写死的三章细纲倒推全书结构，等于让局部决定整体。
   */
  generateArchitecture: (
    projectId: string,
    payload: {
      kernel?: Record<string, unknown> | null;
      bible?: Record<string, unknown> | null;
      contract?: Record<string, unknown> | null;
      opening_conditions?: Record<string, unknown> | null;
      genesis?: Record<string, unknown> | null;
    },
  ) =>
    request<import("./types").ArchitectureGenerateResult>(
      `/api/projects/${projectId}/architecture/generate`,
      { method: "POST", body: JSON.stringify(payload) },
    ),

  /**
   * 确认叙事架构：草案 → 已确认，并落库。
   *
   * 确认之后不可被草案覆盖：下游 Planning 已经照着它写了细纲。所以这里必须
   * 把**作者眼前那一份**原样回传，不能让服务端另算一份。
   */
  confirmArchitecture: (
    projectId: string,
    payload: {
      document: import("./types").ArchitectureDocument;
      bible?: Record<string, unknown> | null;
      contract?: Record<string, unknown> | null;
      opening_conditions?: Record<string, unknown> | null;
    },
  ) =>
    request<import("./types").ArchitectureView>(
      `/api/projects/${projectId}/architecture/confirm`,
      { method: "POST", body: JSON.stringify(payload) },
    ),

  /**
   * 把已确认的叙事架构退回草案，允许重新生成。
   *
   * 只在还没有章节、没有正式规划版本时可用；建书后服务端会拒绝并说明原因。
   * 退回只改状态、不动内容：作者眼前还是那一份，改不改由他决定。
   */
  reopenArchitecture: (projectId: string) =>
    request<import("./types").ArchitectureView>(
      `/api/projects/${projectId}/architecture/reopen`,
      { method: "POST" },
    ),

  /** 读这本书已落库的叙事架构（成书后的只读页）。 */
  /** 当前分支正在进行的舞台；`sandbox=null` 表示旧项目，按章节目标推演。 */  getSandbox: (projectId: string) =>
    request<import("./types").SandboxView>(`/api/projects/${projectId}/sandbox/current`),
  /** 设计一个舞台草案。**不落库**：作者确认后走 `confirmSandbox`。 */
  designSandbox: (projectId: string, payload: Record<string, unknown> = {}) =>
    request<import("./types").SandboxDesignResult>(
      `/api/projects/${projectId}/sandbox/design`,
      { method: "POST", body: JSON.stringify(payload) },
    ),
  /** 确认舞台：换舞台时旧舞台标 exited，历史保留。 */
  confirmSandbox: (
    projectId: string,
    payload: { sandbox: import("./types").Sandbox; replace_current?: boolean },
  ) =>
    request<{ sandbox: import("./types").Sandbox; source: string }>(
      `/api/projects/${projectId}/sandbox/confirm`,
      { method: "POST", body: JSON.stringify(payload) },
    ),
  getArchitecture: (projectId: string) =>
    request<import("./types").ArchitectureView>(`/api/projects/${projectId}/architecture`),

  saveKernel: (
    projectId: string,
    kernel: import("./types").StoryKernel,
    protagonistId?: string | null,
  ) =>
    request<import("./types").KernelDerivation & {
      kernel: import("./types").StoryKernel;
    }>(`/api/projects/${projectId}/kernel`, {
      method: "POST",
      body: JSON.stringify({ kernel, protagonist_id: protagonistId }),
    }),

  /** 确认内核 = 同时落一份由它派生的契约（同一事务）。 */
  confirmKernel: (projectId: string, version: number, confirmContract = true) =>
    request<{
      kernel: import("./types").StoryKernel;
      contract: Record<string, unknown>;
      clauses: import("./types").KernelClause[];
    }>(
      `/api/projects/${projectId}/kernel/${version}/confirm?confirm_contract=${confirmContract}`,
      { method: "POST" },
    ),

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

  // ---- Dual-Track & Working State & Narrative Arcs ---------------------------
  getWorkingState: (projectId: string, chapterId: string) =>
    request<import("./types").WorkingStateResponse>(
      `/api/projects/${projectId}/chapters/${chapterId}/working-state`
    ),

  finalizeChapterAtomic: (
    projectId: string,
    chapterId: string,
    payload?: { prose?: string; note?: string }
  ) =>
    request<{
      finalized: boolean;
      chapter_id: string;
      committed_deltas: unknown[];
    }>(`/api/projects/${projectId}/chapters/${chapterId}/finalize-atomic`, {
      method: "POST",
      body: JSON.stringify(payload ?? {}),
    }),

  listArcs: (projectId: string, status?: string) =>
    request<import("./types").NarrativeArc[]>(
      `/api/projects/${projectId}/arcs${status ? `?status=${encodeURIComponent(status)}` : ""}`
    ),

  createArc: (
    projectId: string,
    payload: {
      name: string;
      core_promise: string;
      arc_type?: string;
      target_chapters?: number[];
      milestones?: Array<{ id: string; name: string; target_chapter?: number }>;
    }
  ) =>
    request<import("./types").NarrativeArc>(`/api/projects/${projectId}/arcs`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getRollingPlan: (projectId: string, currentChapterNo: number, horizon = 3) =>
    request<import("./types").RollingPlan>(
      `/api/projects/${projectId}/rolling-plan?current_chapter_no=${currentChapterNo}&horizon=${horizon}`
    ),

  replanHorizon: (
    projectId: string,
    fromChapterNo: number,
    horizon: number,
    chapterUpdates: unknown[]
  ) =>
    request<{
      project_id: string;
      replanned_horizon: number;
      updated_chapters: number;
    }>(`/api/projects/${projectId}/rolling-plan/replan`, {
      method: "POST",
      body: JSON.stringify({
        from_chapter_no: fromChapterNo,
        horizon,
        chapter_updates: chapterUpdates,
      }),
    }),

  getBaselineContractV0: (projectId: string) =>
    request<Record<string, unknown>>(`/api/projects/${projectId}/contract/baseline-v0`),

  getCompiledContractV1: (projectId: string) =>
    request<Record<string, unknown>>(`/api/projects/${projectId}/contract/compiled-v1`),

  // -------------------------------------------------------------------------
  // Architecture v2：四道开书门 + 章节流水线 + 事实/派生层
  // -------------------------------------------------------------------------
  // 全部挂在 `/api/projects/{id}/architecture` 下：这些对象都属于「这本书」，
  // 前端不需要记第二个前缀。

  getAuthorityMap: (projectId: string) =>
    request<import("./types").AuthorityMap>(
      `/api/projects/${projectId}/architecture/authority`,
    ),

  getConflictMatrix: (projectId: string) =>
    request<import("./types").ConflictMatrix>(
      `/api/projects/${projectId}/architecture/conflicts`,
    ),

  getArchitectureOnboarding: (projectId: string) =>
    request<import("./types").ArchitectureOnboardingState>(
      `/api/projects/${projectId}/architecture/onboarding`,
    ),

  confirmArchitectureKernel: (
    projectId: string,
    payload: { kernel?: Record<string, unknown> | null; version?: number | null } = {},
  ) =>
    request<Record<string, unknown>>(
      `/api/projects/${projectId}/architecture/onboarding/kernel/confirm`,
      { method: "POST", body: JSON.stringify(payload) },
    ),

  confirmArchitectureBible: (
    projectId: string,
    document: Record<string, unknown>,
    changeReason?: string,
    /**
     * 明知有缺口仍要确认。默认 fail-closed：扩写期字段（硬边界 / 揭示保护 /
     * 道具外观 / 人物外貌）没补齐会返回 422 `bible_closure`。
     */
    force = false,
  ) =>
    request<Record<string, unknown>>(
      `/api/projects/${projectId}/architecture/onboarding/bible/confirm`,
      {
        method: "POST",
        body: JSON.stringify({ document, change_reason: changeReason, force }),
      },
    ),

  confirmArchitectureGenesis: (
    projectId: string,
    genesis: Record<string, unknown>,
    openingConditions?: Record<string, unknown> | null,
  ) =>
    request<Record<string, unknown>>(
      `/api/projects/${projectId}/architecture/onboarding/genesis/confirm`,
      {
        method: "POST",
        body: JSON.stringify({
          genesis,
          opening_conditions: openingConditions ?? null,
        }),
      },
    ),

  finalizeArchitectureOnboarding: (projectId: string, payload: Record<string, unknown>) =>
    request<{ project_id: string; first_chapter_id: string } & Record<string, unknown>>(
      `/api/projects/${projectId}/architecture/onboarding/finalize`,
      { method: "POST", body: JSON.stringify({ payload }) },
    ),

  compileArchitectureContract: (
    projectId: string,
    contractType: "baseline" | "structural" = "baseline",
  ) =>
    request<{ contract: import("./types").ContractDocument; problems: unknown[] }>(
      `/api/projects/${projectId}/architecture/contract/compile`,
      { method: "POST", body: JSON.stringify({ contract_type: contractType, persist: false }) },
    ),

  getArchitectureBible: (projectId: string) =>
    request<import("./types").BibleView>(
      `/api/projects/${projectId}/architecture/bible`,
    ),

  writeArchitectureBible: (
    projectId: string,
    document: Record<string, unknown>,
    changeReason?: string,
  ) =>
    request<import("./types").BibleVersionView>(
      `/api/projects/${projectId}/architecture/bible`,
      {
        method: "PUT",
        body: JSON.stringify({ document, change_reason: changeReason }),
      },
    ),

  confirmArchitectureBibleVersion: (projectId: string) =>
    request<{ id: string; version: number; status: string }>(
      `/api/projects/${projectId}/architecture/bible/confirm`,
      { method: "POST" },
    ),

  listSpecs: (projectId: string) =>
    request<{ items: Array<Record<string, unknown>> }>(
      `/api/projects/${projectId}/architecture/specs`,
    ),

  getSpec: (projectId: string, chapterId: string) =>
    request<import("./types").ChapterSpec>(
      `/api/projects/${projectId}/architecture/specs/${chapterId}`,
    ),

  compileSpec: (projectId: string, chapterId: string) =>
    request<import("./types").ChapterSpec>(
      `/api/projects/${projectId}/architecture/specs/${chapterId}/compile`,
      { method: "POST" },
    ),

  approveSpec: (projectId: string, chapterId: string) =>
    request<import("./types").ChapterSpec>(
      `/api/projects/${projectId}/architecture/specs/${chapterId}/approve`,
      { method: "POST" },
    ),

  getDeltaDraft: (projectId: string, draftId: string) =>
    request<import("./types").DeltaDraftView>(
      `/api/projects/${projectId}/architecture/drafts/${draftId}`,
    ),

  updateDeltaDraftItems: (
    projectId: string,
    draftId: string,
    items: Array<Record<string, unknown>>,
  ) =>
    request<import("./types").DeltaDraftView>(
      `/api/projects/${projectId}/architecture/drafts/${draftId}/items`,
      { method: "PUT", body: JSON.stringify({ items }) },
    ),

  approveDeltaDraft: (projectId: string, draftId: string) =>
    request<import("./types").DeltaDraftView>(
      `/api/projects/${projectId}/architecture/drafts/${draftId}/approve`,
      { method: "POST" },
    ),

  commitDeltaDraft: (
    projectId: string,
    draftId: string,
    idempotencyKey?: string,
  ) =>
    request<Record<string, unknown>>(
      `/api/projects/${projectId}/architecture/drafts/${draftId}/commit`,
      {
        method: "POST",
        body: JSON.stringify({
          idempotency_key: idempotencyKey ?? idempotency("delta-commit"),
        }),
      },
    ),

  listValidations: (projectId: string, limit = 20) =>
    request<{ items: import("./types").ValidationSummary[] }>(
      `/api/projects/${projectId}/architecture/validations?limit=${limit}`,
    ),

  getValidation: (projectId: string, runId: string) =>
    request<import("./types").ValidationRun>(
      `/api/projects/${projectId}/architecture/validations/${runId}`,
    ),

  getPendingChapters: (projectId: string) =>
    request<{ items: import("./types").PendingChapter[] }>(
      `/api/projects/${projectId}/architecture/pipeline/pending`,
    ),

  getPipelineStatus: (projectId: string, chapterId: string) =>
    request<import("./types").PipelineStatus>(
      `/api/projects/${projectId}/architecture/pipeline/${chapterId}`,
    ),

  runPipeline: (
    projectId: string,
    payload: {
      chapter_id: string;
      stop_after?: "spec" | "draft" | "render" | "commit";
      idempotency_key?: string;
    },
  ) =>
    request<import("./types").PipelineRunResult>(
      `/api/projects/${projectId}/architecture/pipeline/run`,
      {
        method: "POST",
        body: JSON.stringify({
          ...payload,
          idempotency_key: payload.idempotency_key ?? idempotency("pipeline"),
        }),
      },
    ),

  listCanonEvents: (projectId: string, limit = 100) =>
    request<{ items: import("./types").CanonEvent[]; count: number }>(
      `/api/projects/${projectId}/architecture/canon/events?limit=${limit}`,
    ),

  getProvenance: (projectId: string, status = "stale") =>
    request<{
      edges: import("./types").DependencyEdge[];
      stale: import("./types").StaleTarget[];
    }>(`/api/projects/${projectId}/architecture/provenance?status=${status}`),

  listUnknown: (projectId: string, status: string | null = "open") =>
    request<{ items: import("./types").UnknownItem[] }>(
      `/api/projects/${projectId}/architecture/unknown${status ? `?status=${status}` : ""
      }`,
    ),

  refreshUnknown: (projectId: string) =>
    request<{ open: number; resolved: number }>(
      `/api/projects/${projectId}/architecture/unknown/refresh`,
      { method: "POST" },
    ),

  resolveUnknown: (
    projectId: string,
    unknownId: string,
    payload: { status: "open" | "resolved" | "deferred" | "rejected"; resolved_by_object_id?: string },
  ) =>
    request<Record<string, unknown>>(
      `/api/projects/${projectId}/architecture/unknown/${unknownId}/resolve`,
      { method: "POST", body: JSON.stringify(payload) },
    ),

  getNarrativeSnapshot: (projectId: string) =>
    request<import("./types").NarrativeSnapshot>(
      `/api/projects/${projectId}/architecture/narrative`,
    ),

  recomputeNarrative: (projectId: string) =>
    request<{ signals: Record<string, import("./types").NarrativeSignal[]> }>(
      `/api/projects/${projectId}/architecture/narrative/recompute`,
      { method: "POST" },
    ),

  listForeshadowsV2: (projectId: string) =>
    request<{ items: import("./types").ForeshadowV2[] }>(
      `/api/projects/${projectId}/architecture/foreshadows`,
    ),

  planForeshadowV2: (
    projectId: string,
    payload: {
      content: string;
      importance?: number;
      foreshadow_type?: string;
      target_window?: Record<string, unknown>;
      source_refs?: unknown[];
    },
  ) =>
    request<import("./types").ForeshadowV2>(
      `/api/projects/${projectId}/architecture/foreshadows`,
      { method: "POST", body: JSON.stringify(payload) },
    ),

  advanceForeshadow: (
    projectId: string,
    foreshadowId: string,
    payload: {
      event_type: "setup" | "reinforce" | "misdirect" | "reveal" | "payoff" | "abandon";
      chapter_id?: string | null;
      canon_event_id?: string | null;
      evidence_ref?: string | null;
      description?: string | null;
    },
  ) =>
    request<Record<string, unknown>>(
      `/api/projects/${projectId}/architecture/foreshadows/${foreshadowId}/advance`,
      { method: "POST", body: JSON.stringify(payload) },
    ),

  getForeshadowEvidence: (projectId: string, foreshadowId: string) =>
    request<{ items: import("./types").ForeshadowEvidence[] }>(
      `/api/projects/${projectId}/architecture/foreshadows/${foreshadowId}/evidence`,
    ),

  compileContractBaselineV2: (
    projectId: string,
    payload: {
      kernel?: Record<string, unknown> | null;
      bible?: Record<string, unknown> | null;
      genesis?: Record<string, unknown> | null;
      opening?: Record<string, unknown> | null;
    } = {},
  ) =>
    request<import("./types").ContractCompileResult>(
      `/api/projects/${projectId}/contract/v2/compile-baseline`,
      { method: "POST", body: JSON.stringify(payload) },
    ),

  syncBible: (
    projectId: string,
    payload: {
      architecture: Record<string, unknown>;
      plan: Record<string, unknown>;
      bible?: Record<string, unknown> | null;
    },
  ) =>
    request<{
      patch: import("./types").BibleDeltaPatch;
      updated_bible: Record<string, unknown>;
      new_character_guards: import("./types").CharacterVoiceGuard[];
    }>(
      `/api/projects/${projectId}/bible/sync`,
      { method: "POST", body: JSON.stringify(payload) },
    ),

  confirmContractStep: (
    projectId: string,
    contract: Record<string, unknown>,
  ) =>
    request<{ step: string; contract: Record<string, unknown>; confirmed: boolean }>(
      `/api/projects/${projectId}/architecture/contract/confirm-step`,
      { method: "POST", body: JSON.stringify({ contract }) },
    ),

  initRuntimeStateV2: (
    projectId: string,
    payload: {
      genesis: Record<string, unknown>;
      bible: Record<string, unknown>;
      contract?: Record<string, unknown> | null;
      architecture?: Record<string, unknown> | null;
      plan?: Record<string, unknown> | null;
    },
  ) =>
    request<{ runtime_state: import("./types").RuntimeStateV2 }>(
      `/api/projects/${projectId}/runtime-state/v2/init`,
      { method: "POST", body: JSON.stringify(payload) },
    ),

  // ==================== Execution Tier v3.0 ====================

  getExecutionContext: (projectId: string, chapterId: string) =>
    request<import("./types").ChapterExecutionContextView>(
      `/api/projects/${projectId}/chapters/${chapterId}/execution/context`,
    ),

  generateExecutionTurnOptions: (
    projectId: string,
    chapterId: string,
    forceRegenerate: boolean = false,
  ) =>
    request<import("./types").DirectorOptionV3[]>(
      `/api/projects/${projectId}/chapters/${chapterId}/execution/options?force_regenerate=${forceRegenerate}`,
      { method: "POST" },
    ),

  /** 读本章策略。策略层默认关闭（见后端 `chapter_strategy_enabled`）：这个入口
   *  只会回读蓝图派生的那一组（S0），不再调模型出三套。
   *
   *  为什么不再出三套（日志 d61184d1 / d31e9d9b）：蓝图已经把 waypoints 与
   *  exit_hook 定死，三套策略的 anchor_ids 与 hook_target 全部同构，选哪套都一样；
   *  真正的分化在第一回合的行动选项里（硬闯 / 交涉 / 险中求变）。
   */
  generateChapterStrategies: (
    projectId: string,
    chapterId: string,
    force: boolean = false,
  ) =>
    request<import("./types").ChapterStrategy[]>(
      `/api/projects/${projectId}/chapters/${chapterId}/execution/strategy/options?force=${force}`,
      { method: "POST" },
    ),

  /** 选定一组策略（仅在策略层显式打开时使用；默认路径没有这一步）。 */
  selectChapterStrategy: (projectId: string, chapterId: string, strategyId: string) =>
    request<import("./types").ChapterExecutionContextView>(
      `/api/projects/${projectId}/chapters/${chapterId}/execution/strategy/select`,
      {
        method: "POST",
        body: JSON.stringify({ strategy_id: strategyId }),
      },
    ),

  selectAndRenderTurn: (
    projectId: string,
    chapterId: string,
    payload: {
      option_id?: string;
      custom_option?: import("./types").DirectorOptionV3;
      /** 乐观锁：上一次执行上下文的 `state_version`。防双击渲染两遍。 */
      expected_state_version?: number;
    },
  ) =>
    request<import("./types").ChapterExecutionContextView>(
      `/api/projects/${projectId}/chapters/${chapterId}/execution/select-and-render`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    ),

  finalizeChapterGate: (projectId: string, chapterId: string, maxEdits: number = 1) =>
    request<import("./types").ChapterExecutionContextView>(
      `/api/projects/${projectId}/chapters/${chapterId}/execution/finalize-gate?max_edits=${maxEdits}`,
      { method: "POST" },
    ),

  /**
   * AI 一键精修：把当前所有未过项交给 ChapterEditor 做一次全文精修，然后自动复检。
   *
   * 与 `finalizeChapterGate` 的区别：不看 route。结构层的缺口也会尝试在正文里补写。
   * 返回的 `full_prose` 就是精修全文，`refine_result` 是本轮报告。
   */
  refineChapterWithAI: (projectId: string, chapterId: string) =>
    request<import("./types").ChapterExecutionContextView>(
      `/api/projects/${projectId}/chapters/${chapterId}/execution/refine`,
      { method: "POST" },
    ),

  /**
   * 统一编辑器的「AI 精修」：风格审计 → 按问题单精修，返回**建议稿**，不落库。
   *
   * 与 `refineChapterWithAI` 的区别：那条会立刻复检并落库；这条只把建议稿放进
   * `edit_proposal`，作者对比、微调后自己点保存（走 `polishChapter` 的事实对账）。
   */
  proposeChapterEdit: (projectId: string, chapterId: string) =>
    request<import("./types").ChapterExecutionContextView>(
      `/api/projects/${projectId}/chapters/${chapterId}/execution/edit`,
      { method: "POST" },
    ),

  /** 人工放行未过闸的章节。没有这个入口，`needs_human` 就是死胡同。 */  overrideChapterGate: (projectId: string, chapterId: string, reason: string) =>
    request<Record<string, unknown>>(
      `/api/projects/${projectId}/chapters/${chapterId}/execution/override-gate`,
      {
        method: "POST",
        body: JSON.stringify({ reason }),
      },
    ),

  /** 重出本章 L1 压力包（对抗者/手段/代价/倒计时）。
   * 返回 `{chapter_no, pressure, persisted, options_cleared}`；选项会作废，需重新拉取。
   */
  regenerateChapterPressure: (
    projectId: string,
    chapterId: string,
    payload: { reason?: string; keep_spent?: boolean } = {},
  ) =>
    request<{
      chapter_no: number;
      pressure: Record<string, unknown>;
      persisted: boolean;
      options_cleared: boolean;
    }>(`/api/projects/${projectId}/chapters/${chapterId}/pressure/regenerate`, {
      method: "POST",
      body: JSON.stringify({
        reason: payload.reason ?? "",
        keep_spent: payload.keep_spent ?? true,
      }),
    }),

  /** 重新生成这一章的规划（单元剧情弧 + 局面卡）。
   * 后端会先判这一章涉及的 Bible 模块是否扩写完，没写完先补扩写再排卡。
   * 返回 `{ok, chapter_no, title, bible_waves, bible_error, error, warnings}`。
   */
  regenerateChapterPlan: (projectId: string, chapterId: string) =>
    request<{
      ok: boolean;
      chapter_no: number;
      title: string;
      /** 先补了哪几波 Bible 扩写（空 = 本来就齐） */
      bible_waves: string[];
      /** 同上，但换成给人看的名字（「人物与关系」），界面用这个 */
      bible_wave_labels: string[];
      /** 扩写失败原因（非空时界面要显示，但排卡照常进行） */
      bible_error: string;
      error: string;
      warnings: string[];
    }>(`/api/projects/${projectId}/chapters/${chapterId}/plan/regenerate`, {
      method: "POST",
    }),

  /** 补齐本章上场实体的演出卡（外貌 / 口吻 / 地点感官 / 道具外观）。
   * 返回 `{chapter_no, cast, filled, deferred, written, error, performance_gaps?}`；
   * 补成功后 `performance_gaps` 是补完的最新缺口（通常为空）。
   */
  prepareChapterCast: (projectId: string, chapterId: string) =>
    request<{
      chapter_no: number;
      cast: string[];
      filled: { module: string; entity_id: string; name: string; fields: string[] }[];
      deferred: string[];
      written: number;
      error: string;
      performance_gaps?: { module: string; entity_id: string; name: string; missing: string[] }[];
    }>(`/api/projects/${projectId}/chapters/${chapterId}/cast/prepare`, { method: "POST" }),

  commitAndRolloverChapter: (projectId: string, chapterId: string) =>
    request<import("./types").ChapterExecutionContextView>(
      `/api/projects/${projectId}/chapters/${chapterId}/execution/commit-rollover`,
      { method: "POST" },
    ),

  runAutopilot: (projectId: string, chapterId: string, payload: { max_edits?: number } = {}) =>
    request<import("./types").AutopilotRunResponse>(
      `/api/projects/${projectId}/chapters/${chapterId}/execution/autopilot`,
      {
        method: "POST",
        body: JSON.stringify({ max_edits: payload.max_edits ?? 1 }),
      },
    ),

  // ---- Document Envelope & Versions ----------------------------------------
  getDocumentEnvelope: (projectId: string, docType: import("./types").DocType) =>
    request<{
      pointer: import("./types").ProjectDocPointer;
      envelope: import("./types").DocumentVersionEnvelope | null;
      /** 与当前内容一致的审计缓存；过期或无缓存时为 null */
      audit: import("./types").AuditReport | null;
    }>(`/api/projects/${projectId}/docs/${docType}`),

  patchDocumentField: (
    projectId: string,
    docType: import("./types").DocType,
    fieldPath: string,
    newValue: any,
    expectedWorkingVersion: number,
  ) =>
    request<{
      pointer: import("./types").ProjectDocPointer;
      envelope: import("./types").DocumentVersionEnvelope;
      reference_hints: Array<{ field_path: string; snippet: string }>;
    }>(`/api/projects/${projectId}/docs/${docType}/field`, {
      method: "PATCH",
      body: JSON.stringify({
        field_path: fieldPath,
        new_value: newValue,
        expected_working_version: expectedWorkingVersion,
      }),
    }),

  aiReviseField: (
    projectId: string,
    docType: import("./types").DocType,
    fieldPath: string,
    userInstruction: string,
    expectedWorkingVersion: number,
  ) =>
    request<import("./types").RevisionPreview>(
      `/api/projects/${projectId}/docs/${docType}/field/ai-revise`,
      {
        method: "POST",
        body: JSON.stringify({
          field_path: fieldPath,
          user_instruction: userInstruction,
          expected_working_version: expectedWorkingVersion,
        }),
      },
    ),

  applyRevision: (
    projectId: string,
    docType: import("./types").DocType,
    previewId: string,
    expectedWorkingVersion: number,
    targetOverrideValue?: any,
    acceptedCascadePaths?: string[],
  ) =>
    request<{
      pointer: import("./types").ProjectDocPointer;
      envelope: import("./types").DocumentVersionEnvelope;
    }>(`/api/projects/${projectId}/docs/${docType}/field/apply-revision`, {
      method: "POST",
      body: JSON.stringify({
        preview_id: previewId,
        expected_working_version: expectedWorkingVersion,
        target_override_value: targetOverrideValue,
        accepted_cascade_paths: acceptedCascadePaths || [],
      }),
    }),

  /**
   * 跑一次语义审计。
   *
   * `force: true` 跳过服务端审计缓存——作者手点「运行语义审计」时必须用它，
   * 否则内容没变时后端 0ms 返回同一份缓存结论，界面上看起来就是按钮没反应。
   * 页面加载与「确认下一步」走缓存，那里不需要为同一份内容再等一次模型。
   */
  auditDocument: (
    projectId: string,
    docType: import("./types").DocType,
    options?: { force?: boolean },
  ) =>
    request<import("./types").AuditReport>(
      `/api/projects/${projectId}/docs/${docType}/audit${
        options?.force ? "?force=true" : ""
      }`,
      {
        method: "POST",
      },
    ),

  fixDocumentWarnings: (
    projectId: string,
    docType: import("./types").DocType,
    expectedWorkingVersion: number,
  ) =>
    request<{
      pointer: import("./types").ProjectDocPointer;
      envelope: import("./types").DocumentVersionEnvelope;
      fix: import("./types").WarningFixResult;
    }>(`/api/projects/${projectId}/docs/${docType}/warnings/fix`, {
      method: "POST",
      body: JSON.stringify({ expected_working_version: expectedWorkingVersion }),
    }),

  /**
   * 一键修复硬冲突。
   *
   * 和软警告走同一条后端流水线（模型给编辑清单 → 引擎逐条校验写入 → 复审），
   * 只是取的问题清单不同。硬冲突阻断确认，作者比软警告更需要这条路。
   */
  fixDocumentConflicts: (
    projectId: string,
    docType: import("./types").DocType,
    expectedWorkingVersion: number,
  ) =>
    request<{
      pointer: import("./types").ProjectDocPointer;
      envelope: import("./types").DocumentVersionEnvelope;
      fix: import("./types").WarningFixResult;
    }>(`/api/projects/${projectId}/docs/${docType}/conflicts/fix`, {
      method: "POST",
      body: JSON.stringify({ expected_working_version: expectedWorkingVersion }),
    }),

  confirmDocument: (
    projectId: string,
    docType: import("./types").DocType,
    expectedWorkingVersion: number,
    ignoreWarnings = false,
  ) =>
    request<{
      pointer: import("./types").ProjectDocPointer;
      envelope: import("./types").DocumentVersionEnvelope;
    }>(`/api/projects/${projectId}/docs/${docType}/confirm`, {
      method: "POST",
      body: JSON.stringify({
        expected_working_version: expectedWorkingVersion,
        ignore_warnings: ignoreWarnings,
      }),
    }),

  discardDocumentDraft: (projectId: string, docType: import("./types").DocType) =>
    request<{
      pointer: import("./types").ProjectDocPointer;
      envelope: import("./types").DocumentVersionEnvelope;
    }>(`/api/projects/${projectId}/docs/${docType}/discard-draft`, {
      method: "POST",
    }),

  resetDocumentDraft: (
    projectId: string,
    docType: import("./types").DocType,
    data: Record<string, any>,
    userSupplements?: string[],
  ) =>
    request<{
      pointer: import("./types").ProjectDocPointer;
      envelope: import("./types").DocumentVersionEnvelope;
    }>(`/api/projects/${projectId}/docs/${docType}/draft`, {
      method: "PUT",
      body: JSON.stringify({
        data,
        user_supplements: userSupplements,
      }),
    }),

  proposeDecision: (
    projectId: string,
    decisionKey: string,
    question?: string,
    count = 3,
  ) =>
    request<import("./types").DecisionProposeResponse>(
      `/api/projects/${projectId}/decisions/propose`,
      {
        method: "POST",
        body: JSON.stringify({
          decision_key: decisionKey,
          question: question,
          count: count,
        }),
      },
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
