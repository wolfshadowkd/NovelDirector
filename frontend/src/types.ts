export type PovPerson = "first_person" | "second_person" | "third_person";
export type PovFocalization = "limited" | "omniscient" | "objective";
export type PovPerspectiveMode = "single" | "multiple";

export type POVMode = "third_limited" | "first_person" | "third_multiple" | "third_omniscient";

export type StoryScale =
  | "short_1_5w"
  | "novella_5_15w"
  | "medium_15_50w"
  | "long_50w_plus"
  | "short"
  | "medium"
  | "long";

export type OpeningStyle =
  | "auto"
  | "chronological_from_zero"
  | "crisis_in_medias_res"
  | "flashback_suspense"
  | "chronological"
  | "in_medias_res"
  | "flashback";

export interface PovConfig {
  person: PovPerson;
  focalization: PovFocalization;
  perspective_mode: PovPerspectiveMode;
}

export interface ProjectCreativeConfig {
  original_idea: string;
  user_constraints: string[];
  platform_id: string;
  genre_primary?: string | null;
  pov: PovConfig;
  story_scale: StoryScale;
  target_total_chars?: number | null;
  chapter_word_target_chars: number;
  opening_style: OpeningStyle;
}

export interface ProjectSummary {
  id: string;
  title: string;
  seed_idea: string;
  genre_primary: string | null;
  platform_id: string | null;
  status: string;
  state_version: number;
  current_branch: number;
  total_words: number;
  created_at: string;
  pov_mode?: POVMode;
  story_scale?: StoryScale;
  chapter_word_target?: number;
  word_count_target?: number;
  opening_style?: OpeningStyle;
}

/** One bookshelf card (PRD v1.3 §15.4). Derived server-side. */
export interface ShelfBook extends ProjectSummary {
  genre_name: string | null;
  genre_tags: string[] | null;
  platform_name: string | null;
  status_label: string;
  current_loop: number;
  current_plan_version_id: string | null;
  setup_state: Record<string, unknown> | null;
  /** 1-based wizard step; 0 when the book is past onboarding. */
  setup_step: number;
  setup_total_steps: number;
  setup_drafts: Record<string, unknown> | null;
  /** 一句话卖点, falls back to the seed idea. */
  one_liner: string;
  current_chapter_no: number | null;
  current_chapter_title: string | null;
  current_chapter_status: string | null;
  last_chapter_no: number;
  chapter_count: number;
  /** Sum of `chapters.word_count` (projects.total_words is only a cache). */
  word_count: number;
  /** Open foreshadows whose promised reveal chapter already passed (§15.10). */
  overdue_foreshadows: number;
  updated_at: string;
  archived_at: string | null;
}

export type ShelfStatus = "planning" | "serializing" | "paused" | "finished" | "archived";
export type ShelfSort = "updated" | "created" | "words";
export type ShelfView = "cards" | "table";

/** 彻底删除的代价清单：删除前统计，删除后原样返回给界面报数。 */
export interface PurgeProjectResult {
  purged: boolean;
  project_id: string;
  title: string;
  deleted: {
    chapters: number;
    scenes: number;
    beats: number;
    versions: number;
    deltas: number;
    snapshots: number;
    characters: number;
  };
}

export interface PurgeAllArchivedResult {
  purged_count: number;
  titles: string[];
  deleted: {
    chapters?: number;
    scenes?: number;
    beats?: number;
    versions?: number;
    deltas?: number;
    snapshots?: number;
    characters?: number;
  };
}

export interface ShelfQuery {
  status?: ShelfStatus;
  genre?: string;
  q?: string;
  sort?: ShelfSort;
  include_archived?: boolean;
}

/** Where "继续写作" lands (§15.4). */
export interface ResumeTarget {
  project_id: string;
  kind: "wizard" | "workspace";
  setup_step: number | null;
  setup_total_steps: number | null;
  chapter_id: string | null;
  chapter_no: number | null;
  session_id: string | null;
}

/** Restores an unfinished Director session (§15.5 切走再回原样恢复). */
export interface ActiveSessionState {
  session: DirectorSession | null;
  options: DirectorOption[];
  options_state_version: number | null;
  turn_no: number;
  /** 作者可见的推进轮次（只有 committed/rejected 才 +1），与生成批次 turn_no 分开。 */
  round_no?: number;
  turn_id?: string | null;
  filtered_count?: number;
  /** 上一轮已提交、还没生成下一批选项时为 true。 */
  needs_options?: boolean;
  goal?: {
    id: string;
    title: string;
    description: string;
    must_happen?: string[] | string | null;
    structural_completion?: number | null;
    completion_detail?: {
      must_happen?: Array<{ item: string; covered: boolean; evidence?: string }>;
      must_happen_coverage?: number;
      scene_structure?: number;
      hook_planned?: boolean;
    } | null;
    hook_type?: string | null;
    promised_payoff?: string | null;
  } | null;
}

export interface ProjectDetail {
  project: ProjectSummary & {
    genre_tags: string[];
    tone: Record<string, number>;
    current_plan_version_id: string | null;
    setup_state?: Record<string, unknown> | null;
  };
  counts: {
    chapters: number;
    deltas: number;
    snapshots: number;
    versions: number;
  };
}

export interface Chapter {
  id: string;
  chapter_no: number;
  title: string;
  status: string;
  goal_id: string | null;
  pov_character: string | null;
  word_count: number;
  /** FR-ONB-08 章篇幅档位，决定目标字数与每拍预算（不影响已写正文）。 */
  length_preset: "compact" | "standard" | "rich";
  state_version_before: number | null;
  state_version_after: number | null;
  goal_reached_at: string | null;
  current_versions: number;
  latest_version: number | null;
  goal_title?: string | null;
  goal_description?: string | null;
  must_happen?: string[] | string | null;
  structural_completion?: number | null;
  completion_detail?: {
    must_happen?: Array<{ item: string; covered: boolean; evidence?: string }>;
    must_happen_coverage?: number;
    scene_structure?: number;
    hook_planned?: boolean;
  } | null;
  hook_type?: string | null;
  promised_payoff?: string | null;
}

export interface CharacterState {
  id: string;
  name: string;
  role: string;
  core_desire: string | null;
  core_fear: string | null;
  /** 文档 §6.4 的字段；旧账本里只有 `current_goal` / `emotion`，两列都还在。 */
  flaw?: string | null;
  speech_style?: string | null;
  current_goal: string | null;
  emotion: string | null;
  /** {label, intensity, cause}；比 `emotion`（VARCHAR(30)）多一层结构。 */
  current_emotion?: { label?: string; intensity?: number; cause?: string } | null;
  traits?: string[];
  arc?: Record<string, unknown>;
  status: string;
  power_state: Record<string, unknown>;
  plugin_data?: Record<string, unknown>;
}

/** 人物目标栈（`character_goal` 实体的行，文档 §6.10）：人物的目标不是叙事目标树。 */
export interface CharacterGoalState {
  id: string;
  character_id: string;
  horizon: string;
  content: string;
  status: string;
  priority: number;
  source?: string | null;
}

export interface RelationshipState {
  id: string;
  from_character: string;
  to_character: string;
  relation_type: string;
  affinity: number;
  trust: number;
  stance: string | null;
  secrets: unknown;
}

export interface ThreadState {
  id: string;
  name: string;
  type: string;
  state: string;
  progress: number;
  promised_payoff_chapter: number | null;
}

export interface ForeshadowState {
  id: string;
  content: string;
  state: string;
  importance: number;
  planted_chapter: number;
  reveal_window_start: number | null;
  reveal_window_end: number | null;
  revealed_chapter: number | null;
}

export interface TruthState {
  id: string;
  seq: number;
  content: string;
  revealed_level: number;
  reveal_window_start: number | null;
  reveal_window_end: number | null;
}

export interface TimelineState {
  id: string;
  story_time: string | null;
  chapter_no: number;
  summary: string;
  loop_iteration: number;
}

export interface HoldingState {
  id: string;
  item_name: string;
  holder_character: string | null;
  quantity: number;
  location_note: string | null;
}

export interface GoalState {
  id: string;
  parent_id: string | null;
  level: string;
  ref_no: number;
  title: string;
  status: string;
  progress: number;
  structural_completion: number;
}

export interface StateView {
  project_id: string;
  state_version: number;
  branch_no: number;
  characters: CharacterState[];
  relationships: RelationshipState[];
  knowledge: Array<Record<string, unknown>>;
  holdings: HoldingState[];
  threads: ThreadState[];
  foreshadows: ForeshadowState[];
  truth_fragments: TruthState[];
  timeline: TimelineState[];
  world: Record<string, unknown>;
  goal_progress: GoalState[];
  /** 人物目标栈：`character_goal` 实体投影出来的行。 */
  character_goals?: CharacterGoalState[];
}

export interface DeltaSummary {
  id: string;
  seq: number;
  branch_no: number;
  chapter_id: string | null;
  source: string;
  status: string;
  state_version: number;
  changes: { summary?: string; item_count?: number };
  item_count: number;
  created_at: string;
}

/**
 * 选项评分（PRD 7.3）：六维原始分 + risk + total，另带解释性元数据。
 *
 * 后端 `compose_scores()` 会把 `scale` / `weights` / `weights_version` /
 * `source` / `missing` 一起塞进同一个 jsonb，所以这里不能用
 * `Record<string, number>` —— 否则渲染层会把这些元数据当成分项，嵌套对象
 * 直接变成 `[object Object]`（2026-10-30 线上问题）。
 */
export interface OptionScores {
  narrative_progress?: number;
  emotion?: number;
  character_arc?: number;
  foreshadow_balance?: number;
  pacing?: number;
  novelty?: number;
  risk?: number;
  total?: number;
  /** 评分量纲：维度满分与风险满分。 */
  scale?: { dimensions?: number; risk?: number };
  /** 本批评分使用的权重，随选项落库以便解释历史排序。 */
  weights?: Record<string, number>;
  weights_version?: string;
  /** 评分来源：llm / rule_template / custom。 */
  source?: string;
  /** 模型未给出、按中性分兜底的维度。 */
  missing?: string[];
}

/**
 * 后台渲染任务。`status` 走到 succeeded/failed/cancelled 才算终态。
 *
 * `stale_after_seconds` 是后端的心跳超时：超过这个时长没有进度更新，后端会把
 * 任务判成 `worker_lost` 并回收（进程重启/崩溃时 task 会凭空消失，行却还停在
 * running，把整章锁死）。
 */
export interface RenderJob {
  render_job_id: string;
  status: "queued" | "running" | "succeeded" | "failed" | "cancelled";
  attempt: number;
  beats_total: number;
  beats_done: number;
  progress: number;
  chapter_version_id: string | null;
  word_count: number | null;
  error: string | null;
  created_at: string;
  updated_at?: string | null;
  finished_at: string | null;
  stale_after_seconds?: number;
}

export interface DirectorOption {
  id: string;
  type: string;
  title: string;
  description: string | null;
  risk_warning: string | null;
  scores: OptionScores;
  passed_filter: boolean;
  filter_reason: string | null;
  /** PRD 15.6：选项来自模型、规则模板，还是作者自定义。 */
  source?: "llm" | "rule_template" | "custom";
  /** FR-DIR-03：过滤与校验只看选项自己的契约，不从 predicted_delta 反推。 */
  action_contract?: Record<string, unknown> | null;
  /** 双轨制：戏剧冲突与潜台词意图。 */
  dramatic_intent?: {
    dramatic_goal?: string;
    emotional_shift?: string;
    information_gap?: string;
    dialogue_subtext?: string;
    forbidden_reveals?: string[];
  } | null;
  predicted_delta: {
    summary?: string;
    items?: Array<Record<string, unknown>>;
  };
}

/**
 * `/options` 与 `/reroll` 的返回体。
 *
 * 旧实现返回裸数组，前端只能拿自己的 `stateVersion` 猜这批选项基于哪个版本，
 * 于是「刚提交完就提示选项过期」（评审 P0-3）。版本必须由后端随选项一起给。
 */
export interface DirectorOptionBatch {
  options: DirectorOption[];
  /** 被硬过滤掉、没有下发的选项数量（PRD 15.6：不展示但保留入口）。 */
  filtered_count: number;
  state_version: number;
  round_no: number;
  turn_no: number;
  turn_id: string | null;
  /**
   * 这一批被丢掉的选项。`reason` 以 `filtered:` 开头的是**模型写过**、
   * 被状态规则拦下的（带 `title`/`rules`/`details`）；其余是模型层故障。
   */
  dropped?: Array<{
    title?: string;
    reason?: string;
    /** `llm_output_partial` 时的一句话说明（「只救回 1/3 套」之类）。 */
    detail?: string;
    /** 模型实际交回几条、以及本轮的期望条数。 */
    recovered?: number;
    expected?: number;
    rules?: string[];
    details?: Array<{ rule?: string; message?: string }>;
  }>;
  reroll_budget?: Record<string, unknown> | null;
}

export interface DirectorPreview {
  text: string | null;
  cached: boolean;
  /** 超时：不阻塞作者，给一句提示让他直接看状态变更。 */
  reason?: string;
  hint?: string;
  latency_ms?: number;
}

/** 「已过滤 N 项」抽屉里的条目：只读，不含 predicted_delta 全量。 */
export interface FilteredOption {
  id: string;
  turn_id: string | null;
  type: string;
  title: string;
  description: string | null;
  filter_reason: string | null;
  passed_filter: false;
  created_at: string;
}

/** FR-DIR-05：自定义推进「先预览再确认」的草案。 */
export interface CustomDraft {
  option: DirectorOption;
  draft: {
    summary?: string;
    items: Array<Record<string, unknown>>;
    option_id?: string;
  };
  preview: string;
  violations: Array<Record<string, unknown>>;
  passed_filter: boolean;
  state_version: number;
  round_no: number;
}

export interface NarrativeArc {
  id: string;
  project_id: string;
  name: string;
  arc_type: "main_plot" | "character_arc" | "relationship" | "mystery" | "promise";
  status: "active" | "resolved" | "dormant";
  scope_start_chapter: number;
  scope_end_chapter: number | null;
  target_chapters: number[];
  core_promise: string;
  milestones: Array<{ id: string; name: string; target_chapter?: number; status: string }>;
  created_at?: string;
  updated_at?: string;
}

export interface RollingPlan {
  project_id: string;
  current_chapter_no: number;
  horizon: number;
  detailed_horizon: Array<{
    chapter_no: number;
    chapter_id?: string;
    title?: string;
    target_words?: number;
    pov_character?: string;
    status?: string;
    arcs: Array<{ id: string; name: string; promise: string; arc_type: string }>;
  }>;
  distant_skeleton: Array<{
    chapter_no: number;
    chapter_id?: string;
    title?: string;
    status?: string;
    arcs: Array<{ id: string; name: string; promise: string; arc_type: string }>;
  }>;
}

export interface WorkingStateResponse {
  chapter_id: string;
  session: {
    id: string;
    chapter_id: string;
    base_state_version: number;
    status: "in_progress" | "finalized" | "abandoned";
    working_deltas_count: number;
  } | null;
  deltas_count: number;
  deltas: Array<{
    id: string;
    seq: number;
    summary?: string;
    items?: Array<Record<string, unknown>>;
    created_at: string;
  }>;
  working_state_projection: Record<string, unknown>;
}

/** 渲染闸门：ready=false 时把 missing 逐条列给作者，而不是只说「未达标」。 */
export interface RenderGateReport {
  chapter_id: string;
  ready: boolean;
  missing: string[];
  completion: number;
  must_happen: { covered: number; total: number; coverage: number };
  hook_planned: boolean;
  manual_conclude: Record<string, unknown> | null;
  chapter_status: string;
  goal_reached_at: string | null;
  active_session_id: string | null;
  problems: string[];
}

export interface ScriptCardFact {
  delta_item_id: string;
  entity_type: string;
  entity_id: string | null;
  field: string;
  from_value: unknown;
  to_value: unknown;
  reason: string | null;
  /** `beat_delta_items.mode`：enact / mention / consequence（offstage 不进卡片）。 */
  mode: string | null;
}

export interface ScriptCardBeat {
  beat_id: string;
  seq: number;
  beat_type: string;
  delta_summary: string | null;
  spec_id: string | null;
  spec_version: number | null;
  facts: ScriptCardFact[];
  presentation_order: string[];
  must_not_include: string[];
  focus: string | null;
}

export interface ScriptCardScene {
  id: string;
  seq: number;
  location_name: string | null;
  goal_text: string | null;
  conflict: string | null;
  summary: string | null;
  outcome: string | null;
  pov_character: string | null;
  beats: ScriptCardBeat[];
}

export interface ScriptCardsResponse {
  chapter_id: string;
  chapter_status: string;
  scenes: ScriptCardScene[];
}

export interface DirectorSession {
  id: string;
  chapter_id: string;
  scene_id: string | null;
  base_state_version: number;
  status: string;
}

export interface ChapterVersion {
  id: string;
  version: number;
  chapter_id: string;
  content: string;
  word_count: number;
  state_version: number;
  is_current: boolean;
  created_at: string;
}

export interface ReviewReport {
  id: string;
  round: number;
  passed: boolean;
  hard_passed: boolean;
  total_score: string | number;
  dimensions: Record<string, number>;
  hard_checks: Record<string, unknown>;
  text_checks: Record<string, unknown>;
  created_at: string;
}

export interface ReviewIssue {
  id: string;
  dimension: string;
  severity: string;
  evidence: string | null;
  fix_instruction: string | null;
  resolved: boolean;
}

export interface ReviewBundle {
  report: ReviewReport;
  issues: ReviewIssue[];
}

export interface ReconcileReport {
  project_id: string;
  target_version: number;
  baseline_version: number;
  compared_tables: number;
  diffs: Array<Record<string, unknown>>;
}

export interface RollbackPreview {
  target_version: number;
  deltas_to_supersede: number;
  chapters_invalidated: number[];
  versions_affected: string[];
  loop_iterations_affected: number[];
  warnings: string[];
}

export interface CommitResult {
  delta_id: string;
  state_version: number;
  structural_completion: string | number | null;
  chapter_goal_reached: boolean;
  spec_ids: string[];
  idempotent_replay: boolean;
  /** FR-DIR-14 偏航软提示；null 表示本轮没有明显偏离。 */
  drift_hint: DriftHint | null;
}

/** FR-DIR-14：可忽略的第二层软提示，注明偏离点与本章规划原文。 */
export interface DriftHint {
  chapter_id: string;
  summary: string;
  /** 本轮全部改动条数。 */
  item_count: number;
  /** 参与判定的条数（不含取值无文本、判不了的条目）。 */
  judged_count: number;
  /** 取值没有可读文本、字面匹配判不了的条数（progress / affinity 这类数字）。 */
  unverifiable_count: number;
  off_plan_count: number;
  off_plan_ratio: number;
  /** 本次判定生效的偏离阈值（可标定，见 ADR-018）；历史提示据此可回溯标准。 */
  threshold: number;
  points: Array<{
    entity_type: string;
    entity_label: string | null;
    field: string;
    to_value: unknown;
    reason: string | null;
  }>;
  /** 判不了、因此不计入比例的条目。 */
  unverifiable: Array<{ entity_type: string; field: string }>;
  plan_reference: {
    must_happen: string[];
    promised_payoff: string | null;
    scene_goals: string[];
    scene_summaries: string[];
    beat_summaries: string[];
  };
  ignorable: boolean;
}

/** FR-DIR-13：全书作者意图 + 当前焦点。 */
export interface ProjectIntent {
  project_id: string;
  author_intent: string;
  current_focus: string;
}

export interface Genre {
  code: string;
  name: string;
  dimension: string;
}

export interface Platform {
  id: string;
  name: string;
  chapter_word_min: number;
  chapter_word_max: number;
}

export interface ProviderProfile {
  base_url: string;
  api_key: string;
  model: string;
  director_model: string;
  actor_model: string;
  narrator_model: string;
  reviewer_model: string;
  timeout: number;
  temperature: number;
  max_tokens: number;
  /**
   * 思考强度（`reasoning_effort`），随档位保存。
   *
   * auto = 不下发这个字段，交给服务端默认（远程端点/非思考模型收到它可能 400）。
   * 其余四档只在确认是思考模型时下发；它是**起点不是上限**，截断重试仍会往下挪。
   */
  reasoning_effort?: "auto" | "high" | "medium" | "low" | "minimal";
  /**
   * 思考链开关，随档位保存。
   * auto = 名称白名单命中或本地端点按思考模型处理；on / off 强制。
   */
  thinking_mode?: "auto" | "on" | "off";
}

export interface ModelConfig extends ProviderProfile {
  /** 当前生效档位：local | openai_compatible（fake 只由服务端 env 控制） */
  provider: string;
  /** 每个档位已保存的连接参数，切换时互不覆盖 */
  profiles?: Record<string, ProviderProfile>;
}

export interface TestConnectionResult {
  ok: boolean;
  /** 失败分类：auth / unreachable / dns / tls / timeout / server_error / http_error */
  error_kind?: string;
  status_code?: number;
  latency_ms: number;
  target_url: string;
  probe_url?: string;
  models: string[];
  message: string;
}

/**
 * 一次尝试的摘要（重试会产生多条）。
 *
 * 面板上一条日志 = 一次逻辑调用；重试的每次尝试折进 `attempts`，行主体是
 * **最新那次**的输入输出与指标。
 */
export interface LLMAttempt {
  attempt: number;
  status: LLMLogEntry["status"];
  timestamp?: string;
  finish_reason?: string | null;
  input_tokens: number;
  output_tokens: number;
  reasoning_tokens?: number;
  content_tokens?: number;
  latency_ms: number;
  error?: string | null;
}

export interface LLMLogEntry {
  id: string;
  /** 同一次逻辑调用的所有尝试共用它；行 id 就是它（= 任务 id）。 */
  chain_id?: string;
  /** 第几次尝试，1 起。 */
  attempt?: number;
  /** 每一次尝试的结果，按时间正序。 */
  attempts?: LLMAttempt[];
  /** 上一次尝试的失败原因（运行中时前端用它提示「正在第 N 次重试」）。 */
  previous_error?: string | null;
  timestamp: string;
  node: string;
  task_name?: string;
  provider: string;
  model: string;
  base_url: string;
  project_id?: string;
  chapter_id?: string;
  beat_id?: string;
  /** 归属的导演轮次；非导演台调用为 null（评审 D6：按轮汇总而不是按调用次数）。 */
  round_no?: number | null;
  input: {
    messages: { role: string; content: string }[];
    parameters: Record<string, unknown>;
  };
  output: {
    raw_content: string;
    parsed_json?: unknown;
  };
  metrics: {
    latency_ms: number;
    input_tokens: number;
    output_tokens: number;
    reasoning_tokens?: number;
    content_tokens?: number;
  };
  /**
   * PENDING：请求已发出、还在等模型回应（`latency_ms` 是已等待时长，随刷新增长）。
   * CANCELLED：作者在列表里点了终止——调用被真的掐断，记录仍然完整。
   * ABANDONED：请求发出过，但后端重启或连接中断，永远等不到回应。
   * EMPTY：provider 返回了空内容（例如 fake provider 没有 fallback）。
   * TRUNCATED：输出被 max_tokens 截断——记录里只有状态与原因，没有正文（截断的正文不可用）。
   * TIMEOUT：请求超时（和一般错误分开：超时该重试或换端点，截断该降档）。
   */
  status:
    | "PENDING"
    | "SUCCESS"
    | "ERROR"
    | "EMPTY"
    | "ABANDONED"
    | "TRUNCATED"
    | "TIMEOUT"
    | "CANCELLED";
  error?: string;
  /**
   * 现在能不能终止。只有「还在等回应、且服务端确实握着这次调用的句柄」才为 true：
   * 后端重启后留下的 PENDING 行不可终止（已经没人握着它了）。
   */
  cancellable?: boolean;
  /** 请求发出与收到回应的时间；PENDING/ABANDONED 记录没有 finished_at。 */
  started_at?: string;
  finished_at?: string;
}

export interface SystemLogEntry {
  id: string;
  timestamp: string;
  level: string;
  name: string;
  message: string;
  exception?: string;
}

/** 一键清理日志的结果：清了什么、释放了多少，都要能报给作者看。 */
export interface ClearLogsResult {
  cleared: boolean;
  cleared_by: string;
  /** 清理前内存环形缓冲里的条数（文件里可能更多，那是历史）。 */
  llm_memory_entries: number;
  system_memory_entries: number;
  bytes_freed: number;
  files: Array<{ path: string; action: "truncated" | "failed"; error?: string }>;
  removed_backups: string[];
}

/** Bible 里的一个业务字段（Stage 3 方案 §3）。 */
export type BibleFieldStatus = "confirmed" | "proposed" | "unknown" | "deferred";
export type BibleFieldSource = "user_input" | "ai_inferred" | "derived";

export interface BibleField {
  value: unknown;
  status: BibleFieldStatus;
  source: BibleFieldSource | null;
}

export interface WorldRule {
  rule_id: string;
  name: string;
  description: string;
  scope?: string;
  absolute_limits?: string | null;
  rule?: any;
  /** v3：规则所属域（physical / social / supernatural …）。 */
  domain?: string;
  /** v3 扩写：什么条件下生效、生效后发生什么、已确定的例外、关联规则。 */
  conditions?: string[];
  effects?: string[];
  exceptions?: string[];
  related_rule_ids?: string[];
}

export interface WorldSetting {
  /** 故事当前可见的地理与社会表象（城邦、街区、气候、阶层与日常秩序）。 */
  setting?: any;
  /** 世界的历史成因或故事开始前的状态（写「来路」）。 */
  background?: string;
  era_and_tech_level?: string | null;
  macro_environment?: string;
  world_state_premise?: any;
  world_rules?: WorldRule[];
  /** v3：世界名 / 类型 / 核心前提 / 时代 / 文明 / 空间格局。 */
  world_id?: string;
  name?: string;
  world_type?: string;
  /** 世界的底层运转逻辑（不是历史，也不是当前地图）。 */
  core_premise?: string;
  /** 面向读者的一句话推介语。 */
  summary?: string | null;
  era?: { name?: string; description?: string } | null;
  /** v3：一段环境描述 + 若干条关键特征。 */
  environment?: { description?: string; key_features?: string[] } | null;
  civilization?: {
    development_level?: string;
    social_structure?: string;
    institutions?: string[];
  } | null;
  spatial_structure?: { description?: string; regions?: string[] } | null;
  apocalypse?: {
    cause?: any;
    characteristics?: any[];
    survival_environment?: any;
  };
}

export interface PowerTier {
  tier_level?: number | null;
  tier_name: string;
  description: string;
  /** v3：进入这一层需要满足什么，以及在这一层能做到什么。 */
  requirements?: string[];
  capabilities?: string[];
  cost_or_limits?: string | null;
}

export interface PowerSystem {
  system_id: string;
  name: any;
  category?: string;
  core_mechanic?: string;
  core_function?: any;
  /** v3：主角能靠它拿到什么优势（爽点抓手）。 */
  benefits_or_uses?: string[];
  tier_system?: PowerTier[];
  tiers_or_stages?: string[];
  hard_rules?: string[];
  activation?: any;
  activation_and_rules?: string | null;
  limitations?: any[];
  limitations_and_costs?: string[];
  costs?: any[];
  exceptions?: any[];
  /** v3 扩写：进阶方式与它受哪些世界规则约束。 */
  progression_description?: string | null;
  related_rule_ids?: string[];
}

export interface Faction {
  faction_id: string;
  name: string;
  stage?: BibleEntityStage;
  nature?: string;
  faction_type?: string;
  doctrine?: string;
  stance_and_goal?: string;
  social_status?: string;
  influence_scope?: string | null;
  /** v3：要什么（purpose）与怎么做事（doctrine）是两件事。 */
  purpose?: string;
  narrative_value?: string;
  base_location_id?: string | null;
  structure?: {
    description?: string;
    positions?: string[];
    internal_conflicts?: string[];
  } | null;
  methods?: string[];
  limitations?: string[];
}

export interface Location {
  location_id: string;
  name: string;
  stage?: BibleEntityStage;
  location_type?: string;
  terrain_and_climate?: string;
  strategic_value?: string;
  features?: string;
  /** v3 扩写：正文里可直接复用的一个感官锚点。 */
  sensory_detail?: string | null;
  stable_features?: string[];
  access_conditions?: string[];
  connected_location_ids?: string[];
  related_rule_ids?: string[];
}

export interface KeyItem {
  item_id: string;
  name: string;
  stage?: BibleEntityStage;
  item_type?: string;
  physical_appearance?: string | null;
  inherent_properties?: string;
  description?: string;
  linked_system_id?: string | null;
  origin_lore?: string | null;
  /** v3：叙事功能、正本来源、使用条件与限制。 */
  narrative_value?: string;
  origin?: string | null;
  abnormal_detail?: string;
  usage_conditions?: string[];
  limitations?: string[];
  related_rule_ids?: string[];
}

/**
 * 人物级语言特征。v3 把「口吻」从一句 `speech_style` 拆成七个字段：
 * `sentence_pattern` / `vocabulary` / `voice_distinction` 是防「所有人一个腔调」
 * 的抓手，每一个都要在界面上单独可见，不能被压成一行。
 */
export interface VoiceProfile {
  speech_style?: string;
  sentence_pattern?: string;
  vocabulary?: string;
  emotional_expression?: string;
  dialogue_habits?: string[];
  catchphrase?: string;
  voice_distinction?: string;
}

/**
 * Bible 实体的生命周期阶段。
 *
 * `inactive` = 用户创意里已声明、但还没登台的后期人物 / 备用反派 / 远期势力：
 * 只登记已声明字段，不做完整性要求，也不进 Genesis / 契约实例化。
 */
export type BibleEntityStage = "active" | "inactive";

export interface CharacterProfile {
  character_id: string;
  name: string;
  stage?: BibleEntityStage;
  role_tier?: string;
  role?: any;
  /** v3：叙事锚点（core / recurring / background），由档位派生、可显式覆盖。 */
  narrative_anchor?: string;
  gender?: string;
  age?: string;
  appearance?: string;
  public_identity?: string;
  identity?: any;
  personality?: string;
  speech_style?: string;
  voice_profile?: VoiceProfile | null;
  stable_traits?: any[];
  initial_abilities_or_skills?: string[];
  goals?: any[];
  knowledge?: any[];
  baseline_goal?: string;
  /** v3 骨架字段：性格反差记忆点、叙事功能、过往履历。 */
  core_contrast?: string;
  narrative_value?: string;
  background?: { origin?: string; key_history?: string[] } | null;
}

export interface RelationshipProfile {
  relationship_id?: string;
  stage?: BibleEntityStage;
  character_ids: string[];
  party_a_id?: string;
  party_b_id?: string;
  relation_label?: string;
  relationship?: any;
  relationship_type?: string;
  emotional_foundation?: string;
  emotional_basis?: any;
  emotional_bond?: string;
  interaction_chemistry?: string;
  conflicts?: any[];
}

export interface MysteryEntry {
  mystery_id: string;
  stage?: BibleEntityStage;
  title?: string;
  question: any;
  truth_status?: any;
  truth_summary?: string | null;
  reveal_stage?: string;
  reveal_boundary?: any;
  decision_deadline_chapter?: number | null;
  /** v3：三层揭示路径（表象 → 机制 → 代价）与揭晓前的禁透清单。 */
  reveal_plan?: string[];
  must_hide_until_reveal?: string[];
}

export interface UnresolvedItem {
  /** v3 `open_decisions` 的正本 ID 与「卡住什么」。 */
  decision_id?: string;
  domain?: string;
  item?: string;
  field?: string;
  importance?: "high" | "medium" | "low";
  reason?: string;
  impact?: string;
  related_entity_ids?: string[];
}

export interface BibleKnowledgeBoundaries {
  objective_truth: any[];
  protagonist_knowledge: any[];
  reader_knowledge: any[];
}

export interface NovelBibleV0 {
  bible_version: "2.0" | "0.1";
  lifecycle_status?: "draft" | "blueprint_ready" | "expanded" | "confirmed";
  /**
   * 服务端按内容判定的阶段：`skeleton` 只有骨架字段，`expansion` 已扩写。
   *
   * 放在这里而不是前端自己推：审计、投影、失效传播都用这同一个判据，两边各算
   * 一套迟早会分叉（审计宽松、界面严格，作者看到「已扩写」和一堆空字段并存）。
   */
  phase?: "skeleton" | "expansion";
  world: WorldSetting;
  power_systems: PowerSystem[];
  factions: Faction[];
  locations: Location[];
  key_items: KeyItem[];
  characters: CharacterProfile[];
  relationships: RelationshipProfile[];
  mystery_registry: MysteryEntry[];
  common_knowledge_baseline: string[];
  unresolved_items: UnresolvedItem[];
  // legacy compatibility
  world_rules?: WorldRule[];
  ability_systems?: PowerSystem[];
  knowledge_boundaries?: BibleKnowledgeBoundaries;
}

/**
 * Bible 模块的推进状态。
 *
 * `blueprint` 表示只有骨架（Phase 1 的字段），`expanded` 表示细节也补齐了。
 * 两阶段分开重试就是靠它：作者看到 `failed` / `blueprint` 才知道该点哪一路。
 */
export type BibleModuleState =
  | "pending"
  | "blueprint"
  | "expanded"
  | "not_applicable"
  | "failed";

export interface BibleProposalResponse {
  bible: NovelBibleV0;
  /** v3 是两阶段：骨架成功但扩写没全成时停在 blueprint_ready，不是失败。 */
  lifecycle_status: "draft" | "blueprint_ready" | "expanded" | "confirmed";
  source?: string;
  problems?: string[];
  module_status?: Record<string, BibleModuleState>;
  spec_version?: string;
}

/** 旧的「设定集」形状：仍用于开书写入，不再是第 3 步的产物。 */
export interface OnboardingBibleResult {
  power_system: {
    name: string;
    description: string;
    /** 空数组表示本题材没有等级阶梯（如末世/都市/言情），UI 需给替代说明。 */
    levels?: { level: number; name: string; feature: string }[];
  };
  factions: { name: string; stance: string; motto: string; strength: string }[];
  characters: {
    name: string;
    role: string;
    core_desire: string;
    core_fear: string;
    flaw: string;
    traits: string[];
    speech_style: string;
    initial_level: number;
  }[];
  hidden_truth: string;
  world_rules: { rule_type: string; description: string }[];
}

/** 一卷的软章数预算。只调节奏，不是章号区间，也不进任何硬闸门。 */
export interface VolumeBudget {
  min_chapters: number;
  max_chapters: number;
}

/**
 * 一阶（准卷）。战略层，不含情节、不含幕清单、不含章号。
 *
 * v1 里的 `arc_ids` / `chapter_range` / `volume_one_chapters` 已经删掉：它们
 * 没有任何运行时逻辑读取，只是让作者以为自己有一份排到第 30 章的计划。
 * 「装哪些幕、多少章」是这一卷真的写完才知道的事。
 */
export interface VolumePlanItem {
  volume_no: number;
  title: string;
  /** 舞台与焦点：这一阶在哪打、主要对手/势力是谁。换地图就是换这一项。 */
  arena: string;
  goal: string;
  central_conflict: string;
  /** 毕业条件：状态级，满足即封卷。写「什么状态算走完」，不写章号。 */
  exit_criteria: string[];
  /** 封卷后世界/主角必须变成什么样，下一阶的起点就是它。 */
  exit_state: string;
  soft_chapter_budget: VolumeBudget;
}

export interface VolumePlanDocument {
  schema_version: string;
  volumes: VolumePlanItem[];
  notes: string;
}

/** `projects.volume_ladder` 里的一阶：设计，与 `goals(level='volume')` 的事实分开存。 */
export type VolumeLadderRow = VolumePlanItem;

/** 已物化的卷（运行时事实）。章号范围是开卷/封卷那一刻写下的，不是预排的。 */
export interface RuntimeVolume {
  id: string;
  ref_no: number;
  title: string;
  description: string;
  status: "pending" | "active" | "achieved" | "failed" | "abandoned";
  start_chapter: number | null;
  end_chapter: number | null;
  chapters: number;
  finalized: number;
  completion_detail: {
    arena?: string;
    central_conflict?: string;
    exit_criteria?: string[];
    soft_chapter_budget?: VolumeBudget;
    closed_at_chapter?: number;
    close_summary?: string;
    close_evidence?: string;
    graduation_met_at_chapter?: number;
    graduation_evidence?: string;
    source?: string;
  } | null;
}

export interface VolumesView {
  active_volume: RuntimeVolume | null;
  volumes: RuntimeVolume[];
  ladder: VolumeLadderRow[];
  remaining_tiers: number;
}

/**
 * 一章定稿后指针动到哪了。
 *
 * `volume_closed` / `next_volume` 是封卷的进出两端，`arc_advanced` 是抬上来的
 * 下一幕。三者可以同时为 null（本章什么都没走完），也可以同时有值（同一章既
 * 结束一幕又封了一卷）——后者是「先封卷再换幕」，不会留下一个开了一章就结束的空幕。
 */
export interface PointerAdvance {
  chapter_no: number;
  volume_closed: Pick<RuntimeVolume, "id" | "ref_no" | "title" | "start_chapter"> | null;
  next_volume: Pick<RuntimeVolume, "id" | "ref_no" | "title" | "start_chapter"> | null;
  arc_advanced: {
    arc_id: string;
    arc_name: string;
    order_hint: number;
    arc_goal: string;
    started_at_chapter: number | null;
  } | null;
  /** 毕业条件满足了但这一卷还太短：不自动封卷，等作者决定要不要提前收。 */
  graduation_pending: boolean;
  /**
   * 章数已到本卷预算的 75% 而毕业条件还没满足。
   * 只是提醒「该收尾了」，指针层不会替作者改情节。
   */
  climax_due: boolean;
}

/** 局面卡上的一个物理要素（无先后顺序）。 */
export interface SceneAffordance {
  affordance_id?: string;
  /** 出口（通常也是陷阱）/ 契机 / 压迫 / 筹码 */
  kind: "exit" | "opportunity" | "pressure" | "leverage";
  label: string;
  /** 为什么诱人 / 危险，碰到它时被迫做的选择 */
  detail?: string;
  /** 真正触发它的条件；为空表示随时可碰 */
  trigger?: string | null;
}

export interface OnboardingPlanResult {
  volume_title: string;
  volume_goal: string;
  /** 蓝图附加警告（如剔除了未建档的幽灵实体）。非空要显示成提示条。 */
  warnings?: string[];
  chapters: {
    chapter_no: number;
    title: string;
    goal_text: string;
    conflict: string;
    hook_text: string;
    /** 本章戏剧靶心 */
    chapter_goal?: string;
    working_title?: string;
    entry_premise?: string;
    active_conflict_and_pressure?: string;
    /** 字数验收窗口：min 之前不许收章，max 之后必须收章 */
    word_window?: WordWindow | null;
    /** 回合软预算：不是"第几回合结束" */
    estimated_turns?: number;
    /** 摆在桌面上的要素，没有顺序 */
    scene_affordances?: SceneAffordance[];
    /** 必须发生的那几条（0~3），同样没有顺序 */
    waypoints?: unknown[];
    exit_hook?: { hook_type?: string; hook_target?: string } | null;
    director_freedom_space?: string;
    scenes: {
      seq: number;
      location_name: string;
      goal_text: string;
      conflict: string;
      summary: string;
      beats: { seq: number; beat_type: string; summary: string }[];
    }[];
  }[];
}

export interface ForeshadowItem {
  id: string;
  thread_id: string;
  thread_name?: string;
  thread_type?: string;
  name: string;
  content: string;
  planted_chapter: number;
  reveal_target_chapter: number;
  resolved_chapter: number | null;
  current_state: "planted" | "partially_revealed" | "resolved" | "broken" | "abandoned";
  significance: number;
  alert_level: string;
  created_at: string;
  is_overdue: boolean;
}

export interface ForeshadowBoardData {
  project_id: string;
  title: string;
  current_chapter_no: number;
  metrics: {
    total_foreshadows: number;
    resolved_count: number;
    planted_count: number;
    partial_count: number;
    resolution_rate_percent: number;
    overdue_count: number;
  };
  threads: {
    id: string;
    name: string;
    thread_type: string;
    status: string;
    promised_payoff_chapter: number;
  }[];
  foreshadows: ForeshadowItem[];
  truth_fragments: {
    id: string;
    seq: number;
    content: string;
    revealed_chapter: number | null;
    is_revealed: boolean;
  }[];
  overdue_warnings: string[];
}

export interface ExportPreviewData {
  project_id: string;
  title: string;
  total_words: number;
  chapter_count: number;
  characters_summary: { name: string; role: string }[];
  content: string;
}

export interface BeatTake {
  run_id: string;
  beat_id: string;
  spec_version: number | null;
  content: string;
  model: string | null;
  is_current: boolean;
  created_at: string;
}

export interface PlanScene {
  id: string;
  chapter_id: string;
  seq: number;
  goal_id?: string | null;
  pov_character?: string | null;
  location_name?: string | null;
  goal_text?: string | null;
  conflict?: string | null;
  outcome?: string | null;
  summary?: string | null;
}

export interface PlanBeat {
  id: string;
  chapter_id: string;
  scene_id: string;
  seq: number;
  beat_type: string;
  delta_summary?: string | null;
}


// ---------------------------------------------------------------------------
// 故事内核（Story Kernel）：这本书的**身份**。契约由它派生。
// 字段按《产品系统设计文档 v2.0》§6.1；当前值存在 projects 的 Kernel 列，
// 历史版本存在 project_snapshots(kind='kernel')。
//
// 文档是**纯值**的：每个字段直接是业务值，唯一的状态是文档级
// `lifecycle_status`（草稿 / 已确认），由服务端在保存与确认时写。
// ---------------------------------------------------------------------------
export type KernelPayoffCategory = "plot" | "mystery" | "character" | "emotional" | "genre" | "dramatic";

/** 必须在后续规划中兑现的一条具体戏剧回报。 */
export interface KernelPayoff {
  payoff_id?: string;
  /** 「触发条件 + 行动/反转 + 具体满足点」，不写空泛的「……的爽感」。 */
  payoff: string;
  category: KernelPayoffCategory;
  reader_expectation?: string;
  completion_criteria?: string[];
}

export interface KernelOpenQuestion {
  question_id: string;
  question: string;
  importance: "high" | "medium" | "low";
  reason: string;
  related_fields?: string[];
}

/** 值为 null 或现阶段不该拍板的字段，以及留待谁决定。 */
export interface KernelPendingDecision {
  field: string;
  reason: string;
}

/**
 * Story Kernel v1.0（定稿版）。
 *
 * 它只回答「这个故事是什么」，所以里面**没有**世界规则、人物档案、章节节奏、
 * 具体结局——那些属于下游。
 */
export interface StoryKernel {
  kernel_version: string;
  lifecycle_status: "draft" | "confirmed";
  story_identity: {
    /** 用户没给书名时为 null，不编一个。 */
    title: string | null;
    primary_genre: string | null;
    /** 辅助题材或类型元素。 */
    secondary_genres: string[];
    /** 推动剧情的特殊叙事机制。 */
    narrative_mechanisms?: string[];
    /** 叙事风格与情感基调，至少一条。 */
    narrative_tone: string[];
    /** 上述基调在核心冲突与日常桥段里的具体落地方式。 */
    tone_execution?: string;
  };
  /** 一句话核心前提：初始处境 -> 触发事件 -> 核心机制 -> 核心困局。 */
  story_premise: string;
  protagonist_core: {
    role: string | null;
    /** 性格底色、行事特征与语言风格锚点。 */
    temperament?: string;
    primary_goal: string | null;
    core_motivation: string | null;
    /** 目标失败或成功将产生的核心代价。 */
    stakes: string | null;
  };
  /** 贯穿全书的对抗双方及核心矛盾焦点。 */
  central_conflict: string | null;
  /** 牵引读者持续追更的核心悬念问句。 */
  dramatic_question: string | null;
  narrative_engine: {
    /** 持续制造剧情冲突的核心引擎 / 规则 / 关系。 */
    core_mechanism: string | null;
    /** 信息、能力、关系或局势如何递增推进。 */
    progression_mechanism: string | null;
    /** 阻力、代价或危机层级如何升级。 */
    escalation_mechanism: string | null;
  };
  commercial_positioning?: {
    platform_fit: string;
    target_audience: string;
    /** 2~4 条具体可识别的商业差异化卖点。 */
    selling_points: string[];
    /** 1~3 条后续需规避的创作风险。 */
    execution_risks: string[];
  };
  reader_promise: {
    core_experience: string | null;
    /** 读者在追读过程中经历的主要情绪体验与反差张力。 */
    emotional_experience?: string | null;
    /** 读者经历的主要情绪起伏轨迹（兼容）。 */
    emotional_arc?: string;
    core_payoffs?: KernelPayoff[];
  };
  core_payoffs: KernelPayoff[];
  resolution_direction?: string | null;
  /** 只写叙事收束方向；用户未明确时为 null。 */
  ending_direction: string | null;
  creative_boundaries: {
    /** 直接提取自用户原文与偏好的不可篡改硬要素，至少一条。 */
    must_preserve: string[];
    must_avoid: string[];
  };
  open_questions?: KernelOpenQuestion[];
  pending_decisions?: KernelPendingDecision[];
  /** 以下只在版本快照里出现。 */
  version?: number;
  source?: "model" | "author" | "fallback";
  context?: Record<string, unknown>;
  change_reason?: string | null;
  created_at?: string;
}

/**
 * 契约条款。字段名与后端 `contract_service` 一致——不要在这里另起一套
 * `tier` / `text` / `rule_key` 的别名：条款是闸门的输入，两套名字迟早对不上，
 * 对不上的表现就是整页渲染时读到 undefined 直接崩。
 */
export interface KernelClause {
  id: string;
  /** 条款短名，给作者看的标题。 */
  name: string;
  category?: string;
  /** 层级：hard / structural 进闸门，soft / preference 只做评审提示。 */
  layer: "hard" | "structural" | "soft" | "preference";
  /** 条款正文。 */
  content: string;
  /** 判定器键（`code:...`）；`none` 表示没有判定器，闸门判不了。 */
  judge: string;
  params?: Record<string, unknown>;
  source?: string;
}

export interface KernelProblems {
  problems: Array<{ field: string; message: string }>;
}

export interface KernelView {
  /** projects 列里的当前内容（可能含未确认的修改）。 */
  kernel: StoryKernel;
  /** 已确认的那一版；从没确认过为 null。 */
  active: StoryKernel | null;
  /** 只在当前内容与已确认版本不一致时给。 */
  draft: StoryKernel | null;
  /** 已确认的版本号，0 = 从没确认过。 */
  version: number;
  confirmed: boolean;
  has_draft: boolean;
  /** 历史版本快照，新的在前。 */
  versions: StoryKernel[];
  blank: StoryKernel;
}

export interface KernelDerivation extends KernelProblems {
  kernel: StoryKernel;
  clauses: KernelClause[];
  /** 绑定到真实判定器、闸门真会跑的条数。 */
  judgeable?: number;
}

export interface KernelProposal extends KernelDerivation {
  source: "model" | "author" | "fallback";
}

// ---------------------------------------------------------------------------
// Story Contract：创作规则（不是剧情规划）
// ---------------------------------------------------------------------------
// 字段名与后端 `schemas/contract_document.py` 一一对应。不要在这里另起别名
// （`tier`/`text`/`rule_key` 那种）——别名一旦和真实字段分家，渲染期就是
// `undefined.tier` 整页崩，而且看起来像「契约没生成」。

/** 约束等级：作者可声明。冲突优先级 mandatory > principle > preference。 */
export type ContractLevel = "mandatory" | "principle" | "preference";
/** 闸门强度：由编译器绑定，模型填不了。 */
export type ContractLayer = "hard" | "structural" | "soft" | "preference";
export type ContractSeverity = "blocking" | "warning" | "advisory";
export type ContractStatus = "proposed" | "confirmed" | "rejected";
/** 规则依据来自哪份上游文档；空串 = 模型没写依据（会被降为 principle）。 */
export type ContractRuleSource = "kernel" | "genesis" | "bible" | "inferred" | "";

/** 八类约束，顺序即展示顺序（与后端 `CONTRACT_CATEGORIES` 同一份）。 */
export type ContractCategory =
  | "identity"
  | "character"
  | "world_and_canon"
  | "causality"
  | "creative_authority"
  | "narrative_expression"
  | "pacing_and_experience"
  | "content_and_quality";

export const CONTRACT_CATEGORY_LABELS: Record<ContractCategory, string> = {
  identity: "叙事身份",
  character: "角色塑造",
  world_and_canon: "世界与事实",
  causality: "因果与剧情",
  creative_authority: "创作权责",
  narrative_expression: "叙事表现",
  pacing_and_experience: "节奏与阅读体验",
  content_and_quality: "内容与质量",
};

export interface ContractValidation {
  /** deterministic = 机器可判；semantic = 要模型判；manual = 要作者看。 */
  method: "deterministic" | "semantic" | "manual";
  criterion: string;
}

export interface ContractRule {
  rule_id: string;
  category: ContractCategory;
  /** 规则正文：怎么算违反，不是设定是什么。 */
  rule: string;
  level: ContractLevel;
  /** 为什么有这条约束——作者改契约时要靠它判断能不能删。 */
  rationale: string;
  source: ContractRuleSource;
  /** 指向 `kernel.*` / `genesis.*` / `bible.*` 的字段路径，只记路径不抄正文。 */
  source_reference: string[];
  /** 允许怎么改、要满足什么条件。 */
  override_policy: string;
  layer: ContractLayer;
  severity: ContractSeverity;
  validation: ContractValidation;
  status: ContractStatus;
}

export interface ContractConflictResolution {
  priority_principles: string[];
  exception_rules: string[];
  user_authorization_required: string[];
}

export interface ContractUnresolved {
  topic: string;
  reason: string;
  impact: string;
}

export interface ContractDocument {
  contract_version: string;
  contract_type: string;
  lifecycle_status: "draft" | "confirmed";
  contract_purpose: string;
  compilation_scope: Record<string, unknown>;
  /** 只出现有规则的分类；空分类不占位。 */
  narrative_constraints: Partial<Record<ContractCategory, ContractRule[]>>;
  conflict_resolution: ContractConflictResolution;
  unresolved_constraints: ContractUnresolved[];
  change_policy: Record<string, string>;
  /** 项目级文风护栏（全书宪法）。缺失时确认闸门会拦住。 */
  style_and_tone_guard?: StyleAndToneGuard | null;
}

/** 编译结果。`source=fallback` 表示模型没给可用结果，用的是确定性基线。 */
export interface ContractCompileResult {
  contract: ContractDocument;
  source: "model" | "fallback";
  /** 确定性自检问题（空数组 = 干净）。不阻断，但作者要知道。 */
  problems: Array<{ rule_id?: string; issue: string }>;
}

/**
 * `GET /contract/document` 的返回体：已落库的那一份。
 *
 * `document === null` 有**两种**含义，靠 `version` 分开，别混：
 * - `version === 0`：立项期，契约还在草稿里，库里本来就没有；
 * - `version > 0`：有版本但没有文档（历史遗留），读不到正文不等于契约是空的。
 */
export interface ContractDocumentView {
  /**
   * 两种形状：Story Contract（`narrative_constraints`）与历史结构契约 v2
   * （`timeline_guards` 等）。用 `isContractV2()` 判形状，不要只看规则数。
   */
  document: ContractDocument | StoryContractV2 | null;
  /** 已确认的契约版本，0 = 从没确认过。 */
  version: number;
  confirmed: boolean;
  rule_count: number;
}

// ---------------------------------------------------------------------------
// 沙盒舞台（v5.0）：现在场上有什么局势
// ---------------------------------------------------------------------------
// 交互式共创不规划「第几章发生什么」，只规划「现在场上有什么局势」：
// 边界、出口条件、在场势力的欲望与反制、跨章存活的时钟、可被发现的线索，
// 以及状态阈值触发器。字段与后端 `app/schemas/sandbox.py` 一一对应。

export type SandboxClockKind = "countdown" | "progress";

export interface SandboxForce {
  force_id: string;
  name: string;
  /** 它要什么（与主角目标冲突的那一份）。 */
  want: string;
  /** 遇到偏离常规的行动会怎么反应。 */
  behavior: string;
  weakness: string;
  antagonist_ref: string;
}

export interface SandboxClock {
  clock_id: string;
  name: string;
  kind: SandboxClockKind;
  total_steps: number;
  /** countdown 是剩余格数，progress 是已填格数。 */
  step: number;
  /** 读者怎么看到它在走。 */
  visible_signal: string;
  /** 到期 / 填满时发生什么。 */
  on_expire: string;
  /** 哪些行为推进它：犹豫、回避、浪费时间、踩红线。 */
  ticks_on: string[];
  tick_amount: number;
  spent: boolean;
}

export interface SandboxClue {
  clue_id: string;
  /** 看起来是什么：一个能写进正文的可见异常。 */
  surface: string;
  /** 查到它会知道什么。 */
  reveals: string;
  /** 什么行动能碰到它。 */
  discoverable_by: string[];
  found: boolean;
  /** 没被发现时在换舞台时转化成的压力。 */
  converted_to: string;
}

export interface SandboxTriggerCondition {
  kind: "flag" | "counter" | "clue" | "clock";
  key: string;
  op: "eq" | "gte" | "lte" | "has";
  value: unknown;
}

export interface SandboxTrigger {
  trigger_id: string;
  name: string;
  when: SandboxTriggerCondition[];
  then: string;
  once: boolean;
  fired: boolean;
  fired_at_turn: number;
}

export interface Sandbox {
  sandbox_version: string;
  id: string;
  project_id: string;
  branch_no: number;
  seq_no: number;
  name: string;
  /** 走不出去的物理 / 规则边界。 */
  boundary: string;
  /** 客观可判定的通关条件。 */
  exit_condition: string;
  status: "active" | "exited" | "retired";
  active_forces: SandboxForce[];
  clocks: SandboxClock[];
  clue_pool: SandboxClue[];
  triggers: SandboxTrigger[];
}

export interface SandboxHistoryItem {
  id: string;
  seq_no: number;
  name: string;
  status: Sandbox["status"];
  exit_condition: string;
}

/** `GET /sandbox/current`：当前舞台 + 走过的舞台历史。 */
export interface SandboxView {
  sandbox: Sandbox | null;
  history: SandboxHistoryItem[];
}

/** `POST /sandbox/design`：草案，不落库。 */
export interface SandboxDesignResult {
  sandbox: Sandbox;
  source: "model" | "fallback";
  problems: string[];
}

// ---------------------------------------------------------------------------
// Opening（第 3 步）：开局镜头
// ---------------------------------------------------------------------------
// 字段名与后端 `app/schemas/opening_conditions.py` 一一对应。
//
// 一个镜头只回答「故事从哪一刻、以什么画面开始」：
//   when        切入时刻
//   preview     第一画面（≤60 字）
//   pacing_gain 这个节奏换来什么 / pacing_cost 要付什么代价
//
// 镜头里**没有**人物、地点、规矩字段——那是 Bible 骨架的活。候选里写了，
// 骨架就只能照抄或跟它打脸。选定后一次请求生成开局包（Bible 骨架 + Genesis），
// 落库仍是分开的三份：
//   Bible → bibles / bible_*      Genesis → projects.genesis      镜头 → projects.opening_conditions

export type OpeningVariationAxis = "stage" | "position" | "manual";

export interface OpeningShot {
  option_id: string;
  /** 切入时刻，如「停电后第 3 分钟」。 */
  when: string;
  /** 第一画面，≤60 字。 */
  preview: string;
  /** 这个节奏换来什么。 */
  pacing_gain: string;
  /** 这个节奏要付什么代价。 */
  pacing_cost: string;
  is_recommended: boolean;
}

/**
 * Kernel 定下的主角：身份/目标/代价来自 Kernel，名字来自 Bible。
 *
 * 它是「谁是主角」的唯一来源。Bible 里的 `public_identity` 只是这个人的
 * 一句简介，下游不该用它来判断主角是否被别人替换过。
 */
export interface ProtagonistCore {
  role: string;
  primary_goal: string;
  stakes: string;
  name: string;
}

export interface OpeningProposal {
  opening_conditions_version?: string;
  variation_axis: OpeningVariationAxis;
  options: OpeningShot[];
}

/** 落 `projects.opening_conditions` 的那一份：镜头 + 选中项 + 是否确认。 */
export interface OpeningSelection {
  opening_conditions_version?: string;
  variation_axis: OpeningVariationAxis;
  options: OpeningShot[];
  chosen_option_id: string;
  /** 作者自己写的那一句；走手写入口时非空。 */
  manual_opening: string;
  /** Kernel 定的主角（身份/目标/代价）+ Bible 定下的名字。 */
  protagonist?: ProtagonistCore | null;
  confirmed: boolean;
}

/** `POST /opening/options` 的返回。**不落库**。 */
export interface OpeningProposalResponse {
  proposal: OpeningProposal;
  source: "model" | "fallback";
  problems: Array<{ field?: string; issue: string }>;
}

/**
 * `POST /opening/pack` 的返回：Bible 骨架 + Genesis + 选中的镜头。
 *
 * 三份都是服务端已经落库的形状，前端直接存进草稿、接着走后面的门。
 */
export interface OpeningPackResult {
  step: "opening";
  selection: OpeningSelection;
  chosen: OpeningShot;
  bible: Record<string, unknown>;
  bible_lifecycle?: string | null;
  bible_problems: string[];
  genesis: Record<string, unknown>;
  genesis_source?: "model" | "fallback";
  problems: Array<{ field?: string; issue: string }>;
}

/** `GET /opening`：已落库的那一份。`chosen === null` 表示还没选开局。 */
export interface OpeningView {
  selection: OpeningSelection | null;
  chosen: OpeningShot | null;
  confirmed: boolean;
}

// ---------------------------------------------------------------------------
// Genesis（Stage 6）：故事开始那一刻的初始世界状态
// ---------------------------------------------------------------------------
// 字段名与后端 `app/schemas/genesis.py` 一一对应。
//
// 与 Opening Conditions 的分工，混了就会写出假事实：
//   Opening   从哪一刻开始（约束）
//   Genesis   那一刻世界客观是什么样（状态，确认后冻结）
//
// 三个状态域必须分开显示，不能都渲染成「没有」：
//   initialized        已建立
//   initialized_empty  已确认为空（后端强制要求 reason）
//   uninitialized      尚未建立 —— 不是空集合
//
// `state_id` / `metadata` 由服务端生成：模型会重号，也会写 `story_001` 这种示例值。

export type GenesisStatus = "confirmed" | "proposed" | "unknown";
export type GenesisSource = "user_input" | "derived" | "ai_inferred";
export type GenesisLifecycle = "draft" | "confirmed" | "superseded";
export type GenesisEntityType = "character" | "object" | "location";
export type GenesisDomainStatus = "initialized" | "initialized_empty" | "uninitialized";
export type GenesisKnowledgeType = "known" | "suspected" | "misconception" | "unknown";

export interface GenesisStateItem {
  state_id: string;
  value: string | null;
  status: GenesisStatus;
  source: GenesisSource | null;
  source_refs: string[];
}

export interface GenesisEntityState {
  entity_id: string;
  entity_type: GenesisEntityType;
  existence: GenesisStateItem;
  attributes: GenesisStateItem[];
}

export interface GenesisRelationshipState {
  state_id: string;
  character_ids: string[];
  value: string | null;
  status: GenesisStatus;
  source: GenesisSource | null;
  source_refs: string[];
}

export interface GenesisInventoryState {
  state_id: string;
  holder_id: string;
  item: string;
  /** 自由文本（「少量」「三天份」）：不假装有精确数字。 */
  quantity: string | null;
  status: GenesisStatus;
  source: GenesisSource | null;
  source_refs: string[];
}

export interface GenesisKnowledgeValue {
  subject: string;
  knowledge_type: GenesisKnowledgeType;
  detail: string | null;
}

export interface GenesisKnowledgeState {
  state_id: string;
  character_id: string;
  value: GenesisKnowledgeValue;
  status: GenesisStatus;
  source: GenesisSource | null;
  source_refs: string[];
}

export interface GenesisManifestItem {
  domain: string;
  status: GenesisDomainStatus;
  /** `initialized_empty` 必须给理由：空集合只有在「确实为空」时才成立。 */
  reason: string | null;
}

export interface GenesisUnresolved {
  field: string;
  reason: string;
}

export interface GenesisMetadata {
  story_id: string;
  /** 照着哪张 t=0 开局卡推出来的（`projects.opening_conditions.chosen_option_id`）。 */
  opening_option_id: string;
  source_versions: Record<string, string>;
  confirmed_at: string | null;
}

// ===========================================================================
// Step 3B：初始世界基线 Genesis v2.0
// ===========================================================================

export type ExistenceState =
  | "active_on_stage"
  | "alive_off_stage"
  | "dead_before_opening"
  | "not_yet_introduced";

export type GenesisDomain =
  | "world_conditions"
  | "factions"
  | "inventory"
  | "abilities"
  | "character_details"
  | "mystery";

export type ManifestStatus = "initialized" | "initialized_empty" | "uninitialized";

export interface StartingLocation {
  location_id: string;
  name: string;
  environment: string;
}

export interface CharacterInitState {
  character_id: string;
  name?: string | null;
  existence: ExistenceState;
  physical_condition?: string | null;
  emotional_state?: string | null;
  immediate_goal?: string | null;
  current_location_id?: string | null;
}

export interface RelationshipInitState {
  character_ids: [string, string] | string[];
  current_dynamic: string;
}

export interface InventoryInitItem {
  owner_character_id: string;
  item_id?: string | null;
  item_name: string;
  state_note: string;
}

export interface KnowledgeInitState {
  character_id: string;
  known_facts: string[];
}

export interface GenesisUnresolvedItem {
  domain: GenesisDomain;
  reason: string;
}

export interface GenesisLLMOutput {
  world_conditions: string[];
  starting_location: StartingLocation;
  character_states: CharacterInitState[];
  relationship_states: RelationshipInitState[];
  inventory_states: InventoryInitItem[];
  empty_inventory_confirmed: boolean;
  empty_inventory_reason?: string | null;
  knowledge_states: KnowledgeInitState[];
  active_pressures: string[];
  unresolved_items: GenesisUnresolvedItem[];
}

export interface ManifestEntry {
  domain: string;
  status: ManifestStatus;
  reason: string;
}

export interface GenesisV2 {
  genesis_version: "2.0" | "1.0";
  lifecycle_status: "draft" | "confirmed" | "superseded";
  /** 这份初始状态是照着哪张 t=0 开局卡推出来的。 */
  opening_option_id: string;
  opening_label: string;
  state: GenesisLLMOutput;
  initialization_manifest: ManifestEntry[];
}

export type GenesisDocument = GenesisV2 | {
  genesis_version: string;
  lifecycle_status: GenesisLifecycle;
  metadata?: GenesisMetadata;
  world_state?: { conditions: GenesisStateItem[] };
  entity_states?: GenesisEntityState[];
  relationship_states?: GenesisRelationshipState[];
  inventory_states?: GenesisInventoryState[];
  knowledge_states?: GenesisKnowledgeState[];
  active_conditions?: GenesisStateItem[];
  initialization_manifest?: GenesisManifestItem[];
  unresolved_items?: GenesisUnresolved[];
  // v2 direct fields
  state?: GenesisLLMOutput;
  opening_option_id?: string;
  opening_label?: string;
};

/** 生成结果。`source=fallback` 表示模型没给可用结果，文档只剩骨架。 */
export interface GenesisGenerateResult {
  document: GenesisDocument;
  source: "model" | "fallback";
  problems: Array<{ field?: string; issue: string }>;
}

/** `GET /genesis`：已落库的那一份（或立项期的空壳）。 */
export interface GenesisView {
  document: GenesisDocument | null;
  confirmed: boolean;
  unresolved_count: number;
  /** 尚未初始化的状态域：Scene Plan 前要补，不是错误。 */
  uninitialized_domains: string[];
  problems: Array<{ field?: string; issue: string }>;
}



// ---------------------------------------------------------------------------
// Narrative Architecture（Stage 7）：全书的宏观叙事设计
//
// 三个制品不许合并：
//   Contract      世界按什么规则运转（约束，每条挂 judge）
//   Genesis       开局那一刻是什么样（状态，冻结）
//   Architecture  故事由哪些线构成、怎么走完（设计，可否决、可重做）
//
// 它不进状态库：不参与 `S_n = Genesis + Σ Delta_i`，建书只把版本与确认时间
// 记进快照的 source_refs。
//
// 每个设计项带两个**正交**字段，混用会把 AI 推断变成已确认事实：
//   status  confirmed（算数）/ proposed（候选）/ unknown（没定）
//   source  user_input / derived / ai_inferred
//
// `local_key` 是本次生成内的临时标识，不是 ID：正式 ID 与 story_id 由服务端
// 分配。它必须唯一，且 depends_on / related_threads / threads / dependencies
// 都要落在真实存在的 key 上——重号会让「哪条线依赖哪条线」永久说不清。
// ---------------------------------------------------------------------------

export type ArchitectureStatus = "confirmed" | "proposed" | "unknown";
export type ArchitectureSource = "user_input" | "derived" | "ai_inferred";
/** 文档生命周期。设计文档写作 design_status，取值与 Genesis 的 lifecycle 对应。 */
export type ArchitectureLifecycle = "proposed" | "confirmed" | "superseded";
export type ThreadType = "main" | "secondary" | "supporting";
export type InteractionType =
  | "cause"
  | "conflict"
  | "resource"
  | "information"
  | "character"
  | "other";
/** `undecided` 是正经取值：作者还没决定结局，不是缺陷。 */
/**
 * 结局边界。`default` 是当前倾向，必须可被用户推翻；`required` 只留给用户
 * 已经明确拍板的结局。
 */
export type BoundaryType =
  | "required"
  | "default"
  | "allowed"
  | "prohibited"
  | "undecided";
export type DecisionPriority = "high" | "medium" | "low";
export type ValidationVerdict = "pass" | "warning" | "fail";

/** 一条带可信度的设计陈述。`content=null` 必须配 `status=unknown`。 */
export interface ArchitectureItem {
  content: string | null;
  status: ArchitectureStatus;
  source: ArchitectureSource | null;
}

export interface ArchitectureCausalStep {
  local_key: string;
  content: string | null;
  causal_role: string | null;
  depends_on: string[];
  status: ArchitectureStatus;
  source: ArchitectureSource | null;
}

export interface ArchitectureStorySpine {
  central_dramatic_question: ArchitectureItem;
  core_causal_chain: ArchitectureCausalStep[];
  progression_logic: ArchitectureItem;
}

export interface ArchitectureThread {
  local_key: string;
  name: string;
  thread_type: ThreadType;
  dramatic_goal: string | null;
  driving_force: string | null;
  progression_pattern: string | null;
  /** 主线必须有：没有终点，写到一半就会悬着。 */
  completion_condition: string | null;
  related_threads: string[];
  status: ArchitectureStatus;
  source: ArchitectureSource | null;
}

export interface ArchitectureThreadInteraction {
  local_key: string;
  threads: string[];
  interaction_type: InteractionType;
  description: string | null;
  dramatic_effect: string | null;
  status: ArchitectureStatus;
  source: ArchitectureSource | null;
}

/** 揭露层级。读者认知 / 人物认知 / 客观真相必须分开写。 */
export interface ArchitectureRevealLayer {
  layer: string;
  reader_revelation: string | null;
  character_revelation: string | null;
  /** 允许为 null：谜底没定是正常状态。 */
  truth_revealed: string | null;
  status: ArchitectureStatus;
  source: ArchitectureSource | null;
}

export interface ArchitectureMystery {
  local_key: string;
  question: string | null;
  known_facts: string[];
  unknowns: string[];
  dependencies: string[];
  /** 开局就能观察到的异常——三层揭示剧本归 Bible 的 reveal_plan 负责。 */
  initial_anomaly: string | null;
  /** true = 承诺全书必须回答；这类谜题要在 required_resolutions 里有对应条目。 */
  final_answer_required: boolean;
  status: ArchitectureStatus;
  source: ArchitectureSource | null;
}

export interface ArchitectureInformationPolicy {
  description: string | null;
  constraints: string[];
  status: ArchitectureStatus;
  source: ArchitectureSource | null;
}

export interface ArchitectureMysteryBlock {
  core_mystery: string | null;
  mysteries: ArchitectureMystery[];
  information_policy: ArchitectureInformationPolicy;
}

export interface ArchitectureCharacter {
  /** 必须能映射到 Bible / Opening Conditions 的真实人物。 */
  character_ref: string;
  narrative_role: string | null;
  dramatic_goal: string | null;
  internal_conflict: string | null;
  development_direction: string | null;
  relationship_dynamics: string[];
  story_function: string[];
  status: ArchitectureStatus;
  source: ArchitectureSource | null;
}

export interface ArchitectureProgressionDimension {
  dimension: string;
  progression: string | null;
  status: ArchitectureStatus;
  source: ArchitectureSource | null;
}

export interface ArchitecturePayoff {
  local_key: string;
  payoff: string | null;
  /** 兑现之前必须先发生什么：没有铺垫的回报等于机械降神。 */
  required_setup: string[];
  emotional_effect: string | null;
  status: ArchitectureStatus;
  source: ArchitectureSource | null;
}

export interface ArchitectureDramaticProgression {
  escalation_logic: string | null;
  progression_dimensions: ArchitectureProgressionDimension[];
  payoff_strategy: ArchitecturePayoff[];
  repetition_control: string | null;
}

export interface ArchitectureResolution {
  question: string | null;
  resolution_requirement: string | null;
  status: ArchitectureStatus;
  source: ArchitectureSource | null;
}

export interface ArchitectureBoundary {
  description: string | null;
  boundary_type: BoundaryType;
  /** 用户能否在交互里走另一条路。`default` 必须为 true。 */
  overridable_by_user: boolean;
  status: ArchitectureStatus;
  source: ArchitectureSource | null;
}

export interface ArchitectureEndingRequirements {
  required_resolutions: ArchitectureResolution[];
  outcome_boundaries: ArchitectureBoundary[];
  ending_direction: ArchitectureItem;
}

/** 仍需作者决定的问题。这不是失败清单，是「下一步必须问作者什么」。 */
export interface ArchitectureUnresolvedDecision {
  question: string;
  impact: string;
  decision_priority: DecisionPriority;
}

export interface ArchitectureValidation {
  contract_compliance: ValidationVerdict;
  causal_coherence: ValidationVerdict;
  thread_coherence: ValidationVerdict;
  mystery_coherence: ValidationVerdict;
  missing_dependencies: string[];
  issues: string[];
}

export interface ArchitectureMetadata {
  story_id: string;
  source_versions: Record<string, string>;
  confirmed_at: string | null;
}

export interface CharacterArcStage {
  stage_id: string;
  stage_name: string;
  trigger_event: string;
  behavioral_and_emotional_shift: string;
}

export interface CharacterArcPlan {
  character_id: string;
  narrative_role: string;
  starting_flaw_or_baseline: string;
  arc_stages: CharacterArcStage[];
}

/**
 * 一段「幕」——只写局面，不写剧本。
 *
 * 刻意没有 `estimated_chapter_range`：幕是「满足退出条件才算走完」，不是
 * 「第 1–3 章」。`current=true` 的是当前幕，也是导演台唯一的叙事引力；
 * 其余是升级层级：只说明「走到那里时压力会变成什么样」，不写细节、不排章数。
 */
export interface StoryArcBlueprint {
  arc_id: string;
  arc_name: string;
  order_hint: number;
  current: boolean;
  arc_goal: string;
  central_tension: string;
  /** 此刻在场、可用的客观条件：有什么，怎么用留给作者。 */
  entry_leverage: string[];
  /** 状态级的幕结束条件，不是章号。 */
  exit_conditions: string[];
  target_threads: string[];
  target_character_arc_stages: string[];
  tone_and_relief_beat: string;
  exit_state_shift: string;
  /** 软时长：只对当前幕有意义，`min_chapters` / `max_chapters` 不是死线。 */
  soft_span: { min_chapters?: number; max_chapters?: number };
}

export interface WorldClockStep {
  clock_step: number;
  pressure_source: string;
  escalation_effect: string;
}

export interface ArchitectureDocument {
  schema_version: string;
  stage: "narrative_architecture";
  design_status: ArchitectureLifecycle;
  metadata: ArchitectureMetadata;
  story_spine: ArchitectureStorySpine;
  narrative_threads: ArchitectureThread[];
  thread_interactions: ArchitectureThreadInteraction[];
  mystery_architecture: ArchitectureMysteryBlock;
  character_architecture: ArchitectureCharacter[];
  dramatic_progression: ArchitectureDramaticProgression;
  ending_requirements: ArchitectureEndingRequirements;
  unresolved_decisions: ArchitectureUnresolvedDecision[];
  architecture_validation: ArchitectureValidation;
  character_arcs?: CharacterArcPlan[];
  story_arcs?: StoryArcBlueprint[];
  world_escalation_clock?: WorldClockStep[];
}

/** 生成结果。`source=fallback` 表示模型没给可用结果，文档只剩骨架。 */
export interface ArchitectureGenerateResult {
  document: ArchitectureDocument;
  source: "model" | "fallback";
  problems: Array<{ field?: string; issue: string }>;
}

/** `GET /architecture`：已落库的那一份（或立项期的空壳）。 */
export interface ArchitectureView {
  document: ArchitectureDocument | null;
  confirmed: boolean;
  design_status: string;
  main_threads: number;
  thread_count: number;
  mystery_count: number;
  /** 还需作者决定的问题数。 */
  open_decisions: number;
  problems: Array<{ field?: string; issue: string }>;
  /** 已确认架构能否退回草案重新生成（建书后为 false）。 */
  can_reopen: boolean;
  /** `can_reopen=false` 的原因，直接展示给作者。 */
  locked_reason: string | null;
}

// ---------------------------------------------------------------------------
// Architecture v2（0027）：四道开书门 + Spec → Draft → Render → Commit
// ---------------------------------------------------------------------------
// 字段名与 `backend/app/services/arch_v2/*` 的返回体一一对应。这里**不补**服务端
// 没有的字段：面板上显示「—」比编一个看起来合理的值更诚实。

export type V2Severity = "blocking" | "warning" | "advisory";
export type BibleDocumentStatus = "draft" | "confirmed" | "superseded";
export type DraftStatus = "draft" | "approved" | "rejected" | "committed" | "superseded";
export type SpecStatus = "draft" | "approved" | "superseded";
export type ValidationStatus = "pass" | "warning" | "blocked";
export type UnknownStatus = "open" | "resolved" | "deferred" | "rejected";
export type UnknownPriority = "high" | "normal" | "low";
export type ForeshadowLifecycleState =
  | "planned"
  | "planted"
  | "reinforced"
  | "misdirected"
  | "revealed"
  | "closed"
  | "abandoned";

/** Story Bible 的版本化视图。每次写入都是新版本，确认才推进 `projects.bible_version`。 */
export interface BibleVersionView {
  id: string;
  version: number;
  status: BibleDocumentStatus;
  document: Record<string, unknown>;
  change_reason?: string | null;
  source?: string;
  confirmed_at?: string | null;
}

export interface BibleView {
  current: BibleVersionView | null;
  confirmed: BibleVersionView | null;
  has_draft: boolean;
}

export interface OnboardingGateState {
  done: boolean;
  version?: number;
  status?: string | null;
  problems?: string[];
  document?: Record<string, unknown> | null;
  plan_version?: number;
  contract_version?: number;
}

export interface ArchitectureOnboardingState {
  project_id: string;
  project: {
    title: string;
    seed_idea: string | null;
    genre_primary: string | null;
    platform_id: string | null;
    tone: Record<string, number> | null;
  };
  steps: {
    kernel: OnboardingGateState;
    bible: OnboardingGateState;
    genesis: OnboardingGateState;
    contract?: OnboardingGateState;
    planning: OnboardingGateState;
  };
  next_step: "kernel" | "bible" | "genesis" | "contract" | "planning" | null;
  bible_version: number;
  state_version: number;
}

export interface SpecChange {
  domain: string;
  entity_id?: string | null;
  path: string;
  operation: string;
  value?: unknown;
}

export interface SpecBeat {
  beat_key: string;
  seq: number;
  beat_type: string;
  description: string;
  changes: SpecChange[];
}

export interface SpecScene {
  scene_key: string;
  seq: number;
  goal: string;
  conflict: string;
  outcome: string;
  location_name?: string | null;
  pov_character_id?: string | null;
  beats: SpecBeat[];
}

export interface SpecDirection {
  chapter_no: number;
  goal: string;
  conflict: string;
  turning_point: string;
  hook: string;
  pov_character_id?: string | null;
  target_emotion: string;
  must_happen: string[];
  unknown_notes: string[];
}

export interface ChapterSpec {
  id: string;
  chapter_id: string;
  version: number;
  direction: SpecDirection;
  scenes: SpecScene[];
  status: SpecStatus;
  compiled_from: Record<string, unknown>;
  problems: string[];
}

export interface DeltaDraftItem {
  id: string;
  seq: number;
  subject_entity_id: string;
  subject_entity_type: string | null;
  state_domain: string;
  state_path: string;
  operation: string;
  before_value: unknown;
  after_value: unknown;
  cause_description: string | null;
  must_present: boolean;
  status: string;
}

export interface DeltaDraftView {
  id: string;
  chapter_id: string;
  status: DraftStatus;
  expected_state_version: number;
  branch_no: number;
  loop_iteration: number;
  unresolved_changes: unknown[];
  items: DeltaDraftItem[];
}

export interface ValidationIssue {
  issue_id: string;
  issue_type: string;
  severity: V2Severity | string;
  description: string;
  evidence_refs: string[];
  suggested_fixes: string[];
  resolution_status: string;
  /** `false` 表示这条来自模型建议，永远不是 blocking。 */
  deterministic: boolean;
}

export interface ValidationCheck {
  check_type: string;
  status: string;
  description: string;
}

export interface ValidationRun {
  id: string;
  target_object_type?: string;
  target_object_id?: string;
  overall_status: ValidationStatus;
  checks?: ValidationCheck[];
  issues: ValidationIssue[];
  blocking_issue_ids: string[];
  commit_eligible: boolean;
  created_at?: string;
}

export interface ValidationSummary {
  id: string;
  target_object_type: string;
  target_object_id: string | null;
  overall_status: ValidationStatus;
  blocking_issue_ids: string[];
  created_at: string;
}

export interface PipelineStepState {
  done: boolean;
  status?: string | null;
  version?: number;
  problems?: string[];
  draft_id?: string | null;
  validation_status?: ValidationStatus | null;
  blocking_issue_ids?: string[];
  issues?: ValidationIssue[];
  word_count?: number;
  delta_id?: string;
  state_version?: number;
}

export interface PipelineStatus {
  chapter_id: string;
  chapter_no: number;
  chapter_status: string;
  steps: {
    spec: PipelineStepState;
    draft: PipelineStepState;
    render: PipelineStepState;
    commit: PipelineStepState;
  };
  resume_from: "spec" | "draft" | "render" | "approve" | "done";
  chapter_text: string | null;
}

export interface PipelineRunResult {
  project_id: string;
  chapter_id: string;
  produced: {
    spec?: ChapterSpec;
    draft?: DeltaDraftView;
    validation?: ValidationRun;
    render?: { chapter_id: string; chapter_text: string; reused?: boolean };
  };
  blocked: {
    stage: string;
    blocking_issue_ids: string[];
    issues: ValidationIssue[];
  } | null;
  ok: boolean;
}

export interface PendingChapter {
  chapter_id: string;
  chapter_no: number;
  title: string | null;
  chapter_status: string;
  spec_status: SpecStatus | null;
  draft_id: string | null;
  draft_status: DraftStatus | null;
  validation_status: ValidationStatus | null;
}

export interface CanonEvent {
  id: string;
  chapter_no: number;
  chapter_id: string | null;
  event_type: string;
  description: string;
  participants: unknown[];
  location_id: string | null;
  cause_event_ids: unknown[];
  delta_item_ids: unknown[];
  knowledge_changes: unknown[];
  story_time: string | null;
  branch_no: number;
  loop_iteration: number;
  committed_at: string | null;
}

export interface DependencyEdge {
  id: string;
  source_object_type: string;
  source_object_id: string | null;
  source_version: number;
  target_object_type: string;
  target_object_id: string | null;
  target_version: number;
  dependency_type: string;
  validity_status: string;
  reason: string | null;
  updated_at?: string;
}

export interface StaleTarget {
  target_object_type: string;
  target_object_id: string | null;
  target_version: number;
  affected_by: Array<{
    object_type: string;
    object_id: string;
    version: number;
    reason: string | null;
  }>;
}

export interface UnknownItem {
  id: string;
  source_object_type: string;
  source_object_id: string;
  source_version: number;
  field_path: string | null;
  question: string;
  impact_scope: string[];
  decision_priority: UnknownPriority;
  resolution_status: UnknownStatus;
  resolved_by_object_id: string;
  updated_at: string;
}

export interface NarrativeSignal {
  subject_type: string | null;
  subject_id: string;
  value: Record<string, unknown>;
  source: string;
  confidence: number | null;
  state_version: number;
}

export interface NarrativeSnapshot {
  state_version: number;
  signals: Record<string, NarrativeSignal[]>;
  /** 结构性声明：叙事信号永远不阻断提交。 */
  blocking: false;
}

export interface ForeshadowV2 {
  id: string;
  content: string;
  state: ForeshadowLifecycleState;
  importance: number;
  foreshadow_type: string | null;
  scope: string | null;
  planted_chapter: number;
  reveal_window_start: number | null;
  reveal_window_end: number | null;
  target_window: Record<string, unknown>;
  source_refs: unknown[];
  evidence_count: number;
  lifecycle_version: number;
}

export interface ForeshadowEvidence {
  id: string;
  event_type: string;
  chapter_id: string | null;
  canon_event_id: string | null;
  evidence_ref: string | null;
  description: string | null;
  created_at: string;
}

export interface AuthorityMap {
  authority: Record<string, string>;
  forbidden: Record<string, string>;
  kernel: Record<string, unknown>;
  bible: Record<string, unknown>;
  planning: Record<string, unknown>;
}

export interface ConflictMatrix {
  matrix: Record<
    string,
    {
      authoritative?: string;
      action?: string;
      blocking?: boolean;
      note?: string;
    }
  >;
  severity_ceiling_for_model: string;
}

// ==================== Contract v2.0 ====================
export type EnforcementPhase = "architecture" | "planning" | "director" | "actor" | "narrator" | "reviewer";
export type RuleSeverity = "blocking" | "warning";

export interface TimelineGuard {
  guard_id: string;
  event_description: string;
  unlocked: boolean;
  blocking_rule: string;
  applicable_phases: EnforcementPhase[];
}

export interface SecrecyGuard {
  mystery_id: string;
  reveal_stage: "early" | "mid" | "late" | "climax" | "finale";
  must_hide_items: string[];
  unlocked: boolean;
}

export interface CharacterVoiceGuard {
  character_id: string;
  character_name: string;
  must_reflect: string[];
  forbidden_ooc: string[];
}

export interface StyleAndToneGuard {
  tone_rules: string[];
  banned_jargon_or_cliches: string[];
  /** v2.1 分层扩展：缺省时后端按空子对象处理。 */
  narrative_voice?: Record<string, unknown>;
  prose_style?: Record<string, unknown>;
  dialogue_style?: Record<string, unknown>;
  emotional_expression?: Record<string, unknown>;
  pacing_style?: Record<string, unknown>;
  genre_expression?: Record<string, unknown>;
  project_specific_avoidances?: string[];
  baseline_exceptions?: Array<{ rule_id: string; reason?: string; scope?: string }>;
  thresholds?: Record<string, Record<string, number>>;
  provenance?: Record<string, string>;
}

export interface RuleCeiling {
  source_id: string;
  name: string;
  constraint: string;
}

export interface ForeshadowWindow {
  foreshadow_id: string;
  description: string;
  plant_by_chapter: number;
  no_reveal_before_chapter: number;
  close_by_chapter: number | null;
}

export interface ChapterObligation {
  chapter_no: number;
  waypoints: string[];
  must_happen?: string[];
  hook_type: string;
  turn_count_range: [number, number];
  exact_beat_count?: number;
  word_count_min: number;
  word_count_max: number;
}

export interface StructuralObligations {
  required_resolutions: string[];
  prohibited_endings: string[];
  causal_order_chain: string[];
  foreshadow_windows: ForeshadowWindow[];
  chapter_obligations: ChapterObligation[];
}

export interface StoryContractV2 {
  contract_version: "2.0";
  contract_stage: "baseline" | "structural";
  timeline_guards: TimelineGuard[];
  secrecy_guards: SecrecyGuard[];
  rule_ceilings: RuleCeiling[];
  must_preserve: string[];
  must_avoid: string[];
  open_undecided_fields: string[];
  character_voice_guards: CharacterVoiceGuard[];
  style_and_tone_guard: StyleAndToneGuard;
  structural_obligations?: StructuralObligations | null;
}

// ==================== Bible Sync ====================
/** 角色档位。与后端 `app/schemas/roles.py` 的 `RoleTier` 必须一致。 */
export type RoleTier =
  | "protagonist"
  | "primary_support"
  | "key_partner"
  | "antagonist"
  | "recurring_guest"
  | "supporting"
  | "minor"
  | "other";

export interface NewCharacterItem {
  character_id: string;
  name: string;
  role_tier: RoleTier;
  identity: string;
  personality: string;
  speech_style: string;
  stable_traits: string[];
  baseline_goal: string;
}

export interface NewRelationshipItem {
  character_ids: string[];
  relationship_type: string;
  emotional_bond: string;
  interaction_chemistry: string;
}

export interface NewFactionItem {
  faction_id: string;
  name: string;
  faction_type: string;
  stance_and_goal: string;
  influence_scope: string | null;
}

export interface NewLocationItem {
  location_id: string;
  name: string;
  location_type: string;
  features: string;
}

export interface NewKeyItem {
  item_id: string;
  name: string;
  item_type: "goldfinger_carrier" | "key_artifact" | "clue_item" | "resource" | "other";
  description: string;
  linked_system_id: string | null;
  origin_lore: string | null;
}

export interface PowerSystemRefinementItem {
  system_id: string;
  newly_clarified_rules: string | null;
  newly_clarified_limitations: string[];
}

export interface NewMysteryItem {
  mystery_id: string;
  question: string;
  truth_summary: string | null;
  reveal_stage: "early" | "mid" | "late" | "climax" | "finale";
  must_hide_until_reveal: string[];
}

export interface BibleDeltaPatch {
  new_characters: NewCharacterItem[];
  new_relationships: NewRelationshipItem[];
  new_factions: NewFactionItem[];
  new_locations: NewLocationItem[];
  new_key_items: NewKeyItem[];
  power_system_refinements: PowerSystemRefinementItem[];
  new_mysteries: NewMysteryItem[];
  resolved_unresolved_fields: string[];
}

// ==================== Runtime State v2.0 ====================
export type CharStatus = "alive" | "dead" | "missing" | "unknown" | "not_introduced";
export type PersistenceScope = "standard" | "persistent_across_resets";
export type ThreadProgressState = "open" | "advancing" | "climax" | "closed" | "abandoned";
export type ForeshadowStatus = "unplanted" | "planted" | "reinforced" | "closed" | "abandoned";

export interface CharacterRuntimeState {
  character_id: string;
  name: string;
  role_tier: RoleTier;
  status: CharStatus;
  physical_condition: string | null;
  emotional_state: string;
  current_location_id: string | null;
  immediate_goal: string | null;
  stats: Record<string, unknown>;
}

export interface RelationshipRuntimeState {
  character_ids: string[];
  relation_type: string;
  affinity: number;
  trust: number;
  current_dynamic: string;
}

export interface InventoryRuntimeItem {
  owner_character_id: string;
  item_id: string | null;
  item_name: string;
  quantity_or_state: string;
  persistence: PersistenceScope;
}

export interface KnowledgeFact {
  fact_key: string;
  fact: string;
  persistence: PersistenceScope;
}

export interface CharacterKnowledgeState {
  character_id: string;
  facts: KnowledgeFact[];
}

export interface WorldSnapshotCore {
  world_conditions: string[];
  active_location_id: string;
  active_location_env: string;
  character_states: Record<string, CharacterRuntimeState>;
  relationship_states: RelationshipRuntimeState[];
  inventory_states: InventoryRuntimeItem[];
  knowledge_states: Record<string, CharacterKnowledgeState>;
  faction_states: Record<string, Record<string, unknown>>;
  active_pressures: string[];
  world_flags: Record<string, unknown>;
}

export interface MustHappenCheckItem {
  requirement_id: string;
  description: string;
  fulfilled: boolean;
  fulfilled_at_beat: number | null;
}

export interface ThreadRuntimeState {
  thread_id: string;
  name: string;
  thread_type: "main" | "secondary" | "supporting";
  state: ThreadProgressState;
  progress: number;
}

export interface ForeshadowRuntimeState {
  foreshadow_id: string;
  summary: string;
  importance: number;
  status: ForeshadowStatus;
  promised_close_chapter: number | null;
}

export interface MysteryRuntimeState {
  mystery_id: string;
  question: string;
  protagonist_unlocked_layer: number;
  reader_revealed_layer: number;
}

export interface TimelineEventRecord {
  event_seq: number;
  chapter_no: number;
  beat_no: number;
  story_time_label: string;
  location_name: string;
  summary: string;
  unlocked_guard_id: string | null;
}

export interface NarrativeTracker {
  threads: Record<string, ThreadRuntimeState>;
  foreshadows: Record<string, ForeshadowRuntimeState>;
  mysteries: Record<string, MysteryRuntimeState>;
  current_chapter_waypoints: MustHappenCheckItem[];
  current_chapter_must_happen?: MustHappenCheckItem[];
  character_arc_progress: Record<string, string>;
  unlocked_timeline_guards: string[];
  committed_events: TimelineEventRecord[];
}

export interface ChapterEditorialContext {
  last_beat_ending_state: string | null;
  recent_phrase_frequency: Record<string, number>;
  banned_repetitions_next_beat: string[];
}

export interface RuntimeStateV2 {
  story_id: string;
  state_version: number;
  volume_no: number;
  chapter_no: number;
  beat_no: number;
  last_delta_id: string | null;
  world_snapshot: WorldSnapshotCore;
  narrative_tracker: NarrativeTracker;
  editorial_context: ChapterEditorialContext;
}

/**
 * 「实时状态」读模型：当前分支最新一份可还原快照。
 *
 * `source` 为 `initial` 时是 T=0（chapter_no=0）；为 `chapter_finalize` 时
 * 是截至该章定稿的权威状态。`genesis_fallback` 只出现在旧项目：v0 还没有
 * `snapshot_state`，服务端用 Genesis 确定性重建了一份展示态。
 */
export interface CurrentStateView {
  project_id: string;
  branch_no: number;
  state_version: number;
  chapter_no: number;
  source: "initial" | "chapter_finalize" | "genesis_fallback" | string;
  chapter_id?: string | null;
  updated_at?: string | null;
  state: RuntimeStateV2;
}

// ==================== Arc & Chapter Blueprint v3.0 ====================
export type BlueprintHookType =
  | "cliffhanger"
  | "reversal_reveal"
  | "mystery_question"
  | "emotional_punch"
  | "anticipation";

export type ForeshadowActionType = "plant" | "reinforce" | "reveal" | "close";

export interface ForeshadowOp {
  foreshadow_id: string;
  action: ForeshadowActionType;
  note: string;
}

/**
 * 界面上「可以碰的局面要素」的形状。
 *
 * 键名沿用旧的 `waypoint_id`（前端与断点恢复都读它），语义已变：
 * 局面要素无序、不是待办，碰不碰、先碰哪个由作者决定。
 */
export interface ChapterAffordance {
  waypoint_id: string;
  objective: string;
  kind?: "exit" | "opportunity" | "pressure" | "leverage";
  detail?: string;
  trigger?: string | null;
}

/** @deprecated 旧名，仅为老引用保留；用 `ChapterAffordance`。 */
export type ChapterWaypoint = ChapterAffordance;

/** 引力方向：这一章要往哪推，不给步骤与结局。 */
export interface GravityPull {
  advance_thread_ids: string[];
  /** 自然撞上时可顺带点出的伏笔：机会，不是任务 */
  foreshadow_opportunities?: string[];
  tone_anchor?: string;
}

/** 商业护栏：决定「写到什么时候算一章」，不决定「这一章写什么」。 */
export interface CommercialGuardrails {
  word_window: WordWindow;
  dialogue_ratio?: string;
  onboarding_rules?: string;
  /** 章末钩子的**性质标准**，不是那一帧的画面 */
  hook_requirement?: string;
  /** 开篇三章契约槽位 */
  contract_slots?: Array<"W1" | "W2" | "W3" | "W4">;
}

/** 章末落脚点（只剩类型；具体画面由 `hook_requirement` 管）。 */
export interface ExitHookSpec {
  hook_type: BlueprintHookType;
  hook_target?: string;
}

export interface ChapterBlueprint {
  chapter_no: number;
  working_title: string;
  chapter_goal: string;
  entry_premise: string;
  active_conflict_and_pressure: string;
  target_word_count: number;
  estimated_turns: number;
  involved_character_ids: string[];
  scene_affordances?: SceneAffordanceSpec[];
  gravity_pull: GravityPull;
  director_freedom_space: string;
  exit_hook: ExitHookSpec;
  commercial_guardrails?: CommercialGuardrails;
}

export interface SceneAffordanceSpec {
  affordance_id: string;
  kind: "exit" | "opportunity" | "pressure" | "leverage";
  label: string;
  detail?: string;
  trigger?: string | null;
}

export interface ForeshadowWindowSpec {
  foreshadow_id: string;
  description: string;
  plant_by_chapter: number;
  no_reveal_before_chapter: number;
  close_by_chapter?: number | null;
}

export interface ArcBlueprintV3 {
  blueprint_version: "3.0";
  lifecycle_status: "draft" | "confirmed";
  target_arc_id: string;
  volume_no: number;
  arc_summary: string;
  foreshadow_windows: ForeshadowWindowSpec[];
  chapters: ChapterBlueprint[];
}

// ==================== Execution Tier v3.0 ====================

export type StrategyTypeV3 =
  | "advance_main"
  | "humor_relief"
  | "conflict_escalation"
  | "reversal"
  | "foreshadow"
  | "character_arc";

export interface CharacterUpdateV3 {
  character_id: string;
  status?: string | null;
  emotional_state?: string | null;
  location_name?: string | null;
  stat_changes?: Record<string, unknown>;
}

export interface RelationshipUpdateV3 {
  character_ids: [string, string];
  affinity_delta: number;
  trust_delta: number;
  new_dynamic?: string | null;
}

export interface InventoryOpV3 {
  action: "gain" | "lose" | "use" | "transfer";
  owner_character_id: string;
  item_name: string;
  persistence?: "standard" | "persistent_across_resets";
}

export interface KnowledgeGainV3 {
  character_id: string;
  fact_key: string;
  fact: string;
  persistence?: "standard" | "persistent_across_resets";
}

export interface ThreadProgressUpdateV3 {
  thread_id: string;
  new_progress: number;
}

export interface ForeshadowOpV3 {
  foreshadow_id: string;
  action: "plant" | "reinforce" | "reveal" | "close";
  note?: string;
}

export interface StateDeltasV3 {
  character_updates: CharacterUpdateV3[];
  relationship_updates: RelationshipUpdateV3[];
  inventory_ops: InventoryOpV3[];
  knowledge_gains: KnowledgeGainV3[];
  thread_progress_updates: ThreadProgressUpdateV3[];
  foreshadow_ops: ForeshadowOpV3[];
  fulfills_waypoint_ids: string[];
  unlocks_guard_ids: string[];
  timeline_event_summary: string;
}

/** 导演写给写手的两条提示，**不给作者看**：说了就剧透。 */
export interface DirectorNotesV3 {
  information_gap: string;
  tone_hint: string;
}

/** 选前的**轻意图**：作者只挑「走哪条路」，不预先读结局。
 *
 * 旧版一个选项里塞了 turn_beat_outline（3~4 句完整动作）+ risk_or_cost +
 * state_deltas + scores，三个方案各推演一遍状态，作者只选一个——另外两份全废。
 * 现在结果、代价、状态增量都在选定之后由后端 `TurnResolutionV3` 单线结算。
 */
export interface DirectorOptionV3 {
  option_id: string;
  strategy_type: StrategyTypeV3;
  title: string;
  scene_location: string;
  /** 打算干什么：一句话说清第一步动作，不含结果。 */
  action_intent: string;
  /** 机会与风险：成了换到什么、不免要背上什么。 */
  stakes_and_risk: string;
  director_notes?: DirectorNotesV3 | null;
}

/** 选定之后、对那一条路单独推演的结算结果。 */
export interface TurnResolutionV3 {
  outcome: "full_success" | "partial_success" | "failure" | "escalation";
  /** 这一拍真正发生的 3~4 个动作，写手按这个顺序落笔。 */
  scene_beats: string[];
  draft_deltas: {
    cost_paid?: { summary: string; irreversible: boolean } | null;
    timeline_event_summary?: string;
    fulfills_affordance_ids?: string[];
  };
}

export interface ReviewerScoresV2 {
  hook_and_cliffhanger: number;
  tone_and_emotion_fit: number;
  pacing_and_anti_water: number;
  payoff_and_tension: number;
  character_voice_and_ooc: number;
  pov_consistency: number;
}

export interface ChapterReviewOutputV2 {
  overall_pass: boolean;
  scores: ReviewerScoresV2;
  contract_violations: string[];
  repeated_cliches_detected: string[];
  actionable_fix_instructions: string[];
}

export interface ChapterEditorResult {
  original_text: string;
  edited_text: string;
  fixes_applied: string[];
  word_count: number;
  attempt: number;
}

/**
 * 作者手动「AI 一键精修」的一轮结果。
 *
 * 精修后的正文本身不在这里——它就在 `full_prose` 里。同一段正文出现两份，
 * 前端就会拿到两个可能不一致的副本，迟早显示成"报告说改了、正文是旧的"。
 */
export interface ChapterRefineResult {
  /** 模型是否真的产出了不同文本。false 时不要把 `full_prose` 标成"精修后"。 */
  changed: boolean;
  /** 第几轮手动精修（从 1 开始）。 */
  round: number;
  before_words: number;
  after_words: number;
  /** 这一轮被要求修的检查项（精修前未过的那些）。 */
  targeted_checks: string[];
  /** 复检后仍未过的检查项。 */
  remaining_checks: string[];
  verdict_before: string;
  /** 复检判决。`REVIEW_FAILED` = 复检本身没跑成（模型不可用），不是稿子的问题。 */
  verdict_after: string;
  /** 复检通过时才会跑冷读者；没跑就是空串。 */
  cold_verdict: string;
  /** 这一轮走的路：`edits` = 定点改写（病灶外零改动）；`whole_text` = 兜底全文重写。 */
  mode?: string;
  /** 定点编辑的审计记录：{check_id, op, anchor, occurrence, at}。 */
  edits_applied?: RefineEdit[];
  /** 被丢弃的编辑（锚点在正文里找不到 / 与另一处编辑重叠）。 */
  edits_skipped?: RefineEdit[];
  /** 全文重写兜底时，落在病灶之外的改动（按句）。定点模式恒为空。 */
  off_target?: string[];
  /** 护栏拦下的原因。非空表示这一稿被拒绝、原稿已保留。 */
  guard?: string;
  note: string;
}

/** 一条定点编辑的审计记录。`skip_reason` 只在 `edits_skipped` 里有值。 */
export interface RefineEdit {
  check_id: string;
  op: string;
  anchor: string;
  occurrence?: string;
  at?: number;
  skip_reason?: string;
}

/** 一回合已落地的实质状态变化（简化折叠条用；只含真变了的项）。 */
export interface TurnUpdateView {
  inventory: { action: string; item_name: string; owner: string }[];
  relationships: { characters: string[]; new_dynamic: string }[];
  knowledge: { character: string; fact: string }[];
  characters: {
    character: string;
    status?: string;
    emotional_state?: string;
    location_name?: string;
    physical_condition?: string;
  }[];
}

export interface TurnExecutionRecord {
  turn_no: number;
  selected_option: DirectorOptionV3;
  scene_text: string;
  word_count: number;
  state_deltas: StateDeltasV3;
  /** 真的发生了的更新（道具 / 关系 / 情报 / 角色状态）。旧快照没有此字段。 */
  updates?: TurnUpdateView | null;
  /** 整段场景摘要（Canon 事实记录），摘要先行模式下 300+ 字 */
  timeline_summary: string;
  /** 节拍账本里的"结果"：短句，≤120 字。界面不要拿 timeline_summary 当结果用。 */
  beat_result?: string;
  /** 选定后单线结算的结果（旧快照可能没有）。 */
  resolution?: TurnResolutionV3 | null;
  /** 这一拍真正碰到的岔口（affordance id）。 */
  fulfills_affordance_ids?: string[];
}

/** Reviewer v3.0 的一条二值检查项。 */
export interface CheckItem {
  check_id: string;
  question?: string;
  passed: boolean;
  evidence?: string;
  fix?: string;
}

/** Reviewer v3.0 输出：二值清单 + 代码层路由。
 *
 * 为什么不看分数：日志里 Reviewer 给过 6→7 的"进步"，而正文一个字没变。
 * `verdict` 由后端 `decide()` 判定，`scores` 只作趋势参考（可能为 null）。
 */
export interface ChapterReviewOutputV3 {
  verdict: "PASS" | "REWRITE" | "REJECT";
  checks: CheckItem[];
  rewrite_brief?: {
    must_add?: string[];
    must_cut?: string[];
    must_change?: string[];
  };
  scores?: ReviewerScoresV2 | null;
  route?: string;
  /** 只有 PASS 为 true。后端显式序列化，不要在前端拿 verdict 再推一遍。 */
  overall_pass?: boolean;
}

/** 质量闸门快照（`chapters.gate_detail`）。 */
/**
 * 闸门缺项。
 *
 * 后端有**两种形状**同时在线，别假设只有一种：
 * - `chapters.gate_detail`（视图里读到的）：`{check_id, evidence, fix}`
 * - 409 `GATE_FAILED` 的 `details`：完整的 CheckItem，多一个 `question`/`passed`
 *
 * 更早的版本还直接给过裸字符串。渲染前必须归一化——直接把对象塞进 JSX 会抛
 * "Objects are not valid as a React child"。
 */
export type GateFailedCheck =
  | string
  | {
      check_id?: string;
      question?: string;
      passed?: boolean;
      evidence?: string;
      fix?: string;
    };

export interface ChapterGateDetail {
  verdict?: string;
  route?: "blueprint" | "director" | "editor" | string;
  failed_checks?: GateFailedCheck[];
  must_add?: (string | Record<string, unknown>)[];
  override?: { by?: string; at?: string; reason?: string } | null;
  [key: string]: unknown;
}

/** 本章节拍账本的一条：谁 / 做了什么 / 结果 / 代价。 */
export interface ChapterBeat {
  turn_no: number;
  actor: string;
  action: string;
  result: string;
  cost: string;
}

/** 一个 beat = 一次读者能看见的状态位移（摘要先行模式的产物） */
export interface SceneBeat {
  beat_no: number;
  action: string;
  dialogue?: string;
  prop?: string;
  /** 叙事重要性 1~3，决定整章渲染时这一拍分到多少字 */
  weight?: number;
}

/** 一回合的场景摘要，取代过去"每回合渲染 600~1000 字正文" */
export interface SceneSummary {
  turn_no: number;
  summary: string;
  beats: SceneBeat[];
  end_state?: string;
}

/** 场景功能位。刻意用「功能」而不是「情节」——`escalate` 说的是「把代价抬上来」，
 * 不是「反派在配电房堵住主角」。 */
export type SceneSlotKind = "open" | "probe" | "escalate" | "cost" | "turn" | "converge";

export interface SceneSlot {
  index: number;
  kind: SceneSlotKind;
  /** 本场要完成的工作，不含具体情节 */
  function: string;
  /** 后端给的可读标签 */
  label?: string;
}

/** 本章的一个叙事锚点 = 一件必须发生的事（通常来自路标）。 */
export interface WordWindow {
  min: number;
  max: number;
  target?: number | null;
}

/** v4.0 收尾判定：字数窗口 + 钩子就绪 + 回合软预算。 */
export interface ChapterExitState {
  can_close: boolean;
  /** `can_close` 为假时，还差什么才能收章（给作者看的一句话） */
  reason: string;
  word_window: WordWindow;
  current_chars: number;
  /** 本章已产出的 beat 数（结构层，来自结算）。收尾判据看拍数，不看片段字数。 */
  beats_total: number;
  /** 收尾至少需要的 beat 数（按字数窗口目标 / 300 折算） */
  beats_needed: number;
  hook_ready: boolean;
  /** 钩子成立的结构依据：未落地锚点 / 未偿代价 / 秘密外泄 / 倒计时禁区 */
  hook_reasons: string[];
  /** 回合软预算已用尽：下一场必须往收束上走 */
  overrun: boolean;
  /** 字数还没进窗口下限 */
  short: boolean;
  used_scenes: number;
  scene_budget: number;
}

/** v4.0：本章上场角色的「最小演出卡」缺口。 */
export interface PerformanceGap {
  module: string;
  entity_id: string;
  name: string;
  missing: string[];
}

export interface ChapterAnchor {
  anchor_id: string;
  label: string;
  /** [earliest, deadline]，1-based 场景序号。局面要素无顺序，窗口就是整章。 */
  window: [number, number];
  substitutes?: string[];
  must_hit?: boolean;
}

export type AnchorStatus = "open" | "due" | "missed" | "fulfilled" | "deferred";

export interface AnchorState {
  anchor_id: string;
  label: string;
  window: [number, number];
  status: AnchorStatus;
  substitutes?: string[];
}

/** 一组章节策略。三组之间比的是「本章怎么论证」，不是「本章演什么」。 */
export interface ChapterStrategy {
  strategy_id: string;
  title: string;
  /** 本章结束时必须成立的事实 */
  chapter_goal: string;
  /** 谁要什么、谁在拦、拦的方式 */
  central_conflict: string;
  anchor_ids: string[];
  /** 场景数（软预算）：只决定"最多再排几场"，不单独决定本章结束 */
  scene_budget: number;
  /** 本章字数窗口；为空时收尾判定退回「回合预算用完」 */
  word_window?: WordWindow | null;
  scene_slots: SceneSlot[];
  slot_plan?: SceneSlot[];
  hook_target: string;
  tone?: string;
  risk?: string;
  /** 选它，本章读起来会是什么样（三组必须不同） */
  divergence?: string;
  source?: "derived" | "llm" | "user";
}

export type ConvergenceMode = "free" | "advance" | "converge";

export interface ConvergenceState {
  scene_budget: number;
  used_scenes: number;
  /** 当前这场之后还剩几场。0 表示这一场就是最后一场。 */
  slack: number;
  mode: ConvergenceMode;
  next_scene: number;
  slot_kind?: SceneSlotKind | "";
  slot_function?: string;
  /** 回合预算已用尽：这一场必须往收束上走（不等于这一场就结束本章） */
  overrun?: boolean;
  open_anchor_ids: string[];
  due_anchor_ids: string[];
  missed_anchor_ids: string[];
  remaining_anchor_ids: string[];
  note?: string;
}

export interface AnchorClosure {
  substituted: { anchor_id: string; substitute_id: string; label: string }[];
  /** 没落地且没有替代项的锚点：它们会变成章末钩子的压力源 */
  carried_to_hook: { anchor_id: string; label: string; reason: string }[];
  dropped: { anchor_id: string; label: string }[];
  all_must_hit_landed: boolean;
}

/**
 * L1 压力包（章级对抗结构）。三层压力体系里的中间层：
 * L0 是"这本书怎么杀人"的法则，L1 是"这一章有哪些牌"，L2 是"这一拍打哪张"。
 */
export interface PressurePack {
  chapter_no: number;
  antagonist_id: string;
  /** 对手名（取自 L0；认不出 id 时退回 id 本身） */
  antagonist_name: string;
  /** 它要什么，且与主角目标冲突 */
  antagonist_want: string;
  /** 本章它要达成什么 */
  antagonist_intent: string;
  /** 环境压力：这本书里什么会要人命 */
  kill_rules: string[];
  clock?: PressureClock | null;
  costs: PressureCost[];
  /** 已经打过的牌（同章不重复） */
  spent: PressureSpent[];
  escalation_ladder: PressureEscalation[];
  /** 本章常规代价用完后必须升级到的那一档 */
  next_escalation?: PressureEscalation | null;
  /** 牌打完、阶梯也用完：Director 无法再从矩阵取组合 */
  exhausted: boolean;
}

export interface PressureCost {
  cost_id: string;
  /** 触发场景：使用机制 / 救人 / 撒谎 */
  action: string;
  /** 让主角付出什么，具体到可以拍出来 */
  cost: string;
  irreversible: boolean;
  /** 本章已经打过 */
  spent: boolean;
}

export interface PressureClock {
  clock_id: string;
  name: string;
  remaining: number;
  total_hours: number;
  /** 读者怎么看到它在走 */
  visible_signal: string;
  /** 到期发生什么坏结果 */
  on_expire: string;
}

export interface PressureSpent {
  turn_no: number;
  actor: string;
  method: string;
  cost: string;
}

export interface PressureEscalation {
  level: number;
  trigger: string;
  new_pressure: string;
  new_cost: string;
}

// ==================== Style Editor（统一编辑器） ====================
/** 六类风格问题。与后端 `app/schemas/style_quality.py` 的 `StyleIssueType` 一致。 */
export type StyleIssueType =
  | "emotion_redundancy"
  | "rhetorical_overuse"
  | "dialogue_mechanical"
  | "over_explanation"
  | "structural_repetition"
  | "padding";

export type StyleIssueSeverity = "critical" | "major" | "minor";

export const STYLE_ISSUE_LABEL: Record<StyleIssueType, string> = {
  emotion_redundancy: "情绪重复",
  rhetorical_overuse: "修辞堆叠",
  dialogue_mechanical: "对白机械",
  over_explanation: "重复解释",
  structural_repetition: "句式重复",
  padding: "凑字注水",
};

export interface StyleIssue {
  issue_id: string;
  issue_type: StyleIssueType;
  severity: StyleIssueSeverity;
  location: { paragraph_index?: number; start_quote: string; end_quote?: string };
  evidence?: string[];
  diagnosis?: string;
  recommended_action?: string;
}

export interface StyleAuditReport {
  status: "clean" | "issues_found" | "blocked";
  issues: StyleIssue[];
  summary?: { critical_count: number; major_count: number; minor_count: number };
}

export interface StyleChangeSummaryItem {
  change_type: "deletion" | "compression" | "rewrite" | "addition" | "none";
  description?: string;
  related_issue_ids?: string[];
}

export interface StyleEditResult {
  status: "revised" | "unchanged" | "blocked";
  revised_text: string;
  processed_issue_ids?: string[];
  rejected_issues?: Array<{ issue_id: string; reason?: string }>;
  change_summary?: StyleChangeSummaryItem[];
  integrity_check?: Record<string, boolean>;
}

/** `POST /execution/edit` 的返回体。 */
export interface StyleEditorView {
  audit: StyleAuditReport;
  edit?: StyleEditResult | null;
  /** 非空 = 这一轮没给出建议稿（审计干净 / 模型没改 / 产物被判回），说人话的原因。 */
  blocked_reason?: string;
  version_snapshot?: Record<string, unknown>;
}

export interface ChapterExecutionContextView {
  project_id: string;
  chapter_id: string;
  chapter_no: number;
  working_title: string;
  current_turn: number;
  estimated_turns: number;
  target_word_count: number;
  /** 平台口径（含标点、去空白），与 target_word_count 同一把尺子 */
  current_chars: number;
  /** 读者口径（汉字数）。两个都返回，别拿一个数当另一个用。 */
  current_hanzi?: number;
  turn_budget: number;
  pending_waypoints: ChapterAffordance[];
  completed_waypoints: ChapterAffordance[];
  freedom_space: string;
  exit_hook: ExitHookSpec;
  /** 本章商业护栏：字数窗 / 对白配比 / 开篇要求 / 章末钩子**性质标准** */
  commercial_guardrails?: CommercialGuardrails | null;
  current_options: DirectorOptionV3[];
  turn_history: TurnExecutionRecord[];
  /** 本章已演过的拍，用于「本章剧情线」与防复读提示 */
  beats?: ChapterBeat[];
  /** 本章执行上下文版本，提交时回传做乐观锁（防双击渲染两遍） */
  state_version?: number;
  full_prose: string;
  /**
   * 摘要先行（Narrator v3.1）：逐回合只产出场景摘要，正文在整章末尾一次渲染。
   * `prose_rendered === false` 时 `full_prose` 里装的是**摘要**，不是正文。
   */
  scene_summaries?: SceneSummary[];
  prose_rendered?: boolean;
  /** 本章策略（目标 / 冲突 / 锚点 / 场景功能位 / 钩子指向）。后端总会派生一份，不会为 null。 */
  chapter_strategy?: ChapterStrategy | null;
  /** 待作者选定的 3 组策略。`strategy_pending_selection` 为真时先选策略，此时没有场景选项。 */
  strategy_options?: ChapterStrategy[];
  strategy_source?: "derived" | "llm" | "user";
  strategy_pending_selection?: boolean;
  /**
   * 策略已定、但首批场景方案没生成出来时的原因。
   *
   * 与"整个请求失败"不同：策略那一步是成功的，页面必须照常切到"已定策略"，
   * 同时把这条原因显式显示出来并给重试入口。
   */
  option_generation_error?: string;
  /**
   * L1 章级压力包：谁在拦 / 怎么拦 / 让主角付什么 / 还剩多久。
   *
   * `null` = 这本书没有 L0 压力法则，或本章压力包不可玩（Director 退回
   * v3.0 行为，不从矩阵取组合）。此时整张压力卡片不该出现。
   */
  pressure?: PressurePack | null;
  /** 锚点池与它们的实时状态（窗口 / 是否已落地 / 窗口是否已过） */
  anchor_pool?: ChapterAnchor[];
  anchor_states?: AnchorState[];
  /** 章末结算：哪些锚点没落地、哪些被替代项顶上了、哪些转成了章末压力 */
  anchor_closure?: AnchorClosure | null;
  /** 收敛状态：`slack` 是当前这场之后还剩几场，`mode` 决定三个选项的硬要求 */
  convergence?: ConvergenceState | null;
  /** v4.0 收尾判定：字数窗口 + 钩子就绪 + 回合软预算 */
  exit_state?: ChapterExitState | null;
  /** 本章最终按什么收的（正常 / 强制）。强制收尾必须显示原因 */
  chapter_exit?: ChapterExitState | null;
  /** 本章上场角色的最小演出卡缺口；非空建议先补，否则正文会现编 */
  performance_gaps?: PerformanceGap[];
  /**
   * 本章定稿后服务端续排的下一章。建书只排当前章，所以「下一章在哪」由结算回答。
   * `source !== "generated"` 时 `error` 说明为什么没排出来。
   */
  next_chapter?: {
    created: boolean;
    chapter_id: string | null;
    chapter_no: number | null;
    source: "planned" | "generated" | "none" | "in_flight" | "missing" | "generation_failed" | "error";
    title?: string;
    error?: string;
  } | null;
  /**
   * 本章定稿后移动的卷/幕指针。`null` = 这一步没跑（旧链路或异常），
   * 不是「什么都没动」——两个都要能在界面上区分开。
   */
  pointer_advance?: PointerAdvance | null;
  /** `needs_human`：闸门两轮不过，等作者重出或人工放行 */
  status: "in_progress" | "turns_completed" | "reviewed" | "finalized" | "needs_human";
  review_result?: ChapterReviewOutputV3 | null;
  /** 闸门结果快照：verdict / route / failed_checks / must_add / override */
  gate_detail?: ChapterGateDetail | null;
  editor_result?: ChapterEditorResult | null;
  /** 作者手动「AI 一键精修」的结果。闸门自动闭环不写它，只有点过按钮才有值。 */
  refine_result?: ChapterRefineResult | null;
  /**
   * 统一编辑器的「AI 精修建议」：风格审计 → 按问题单精修。
   *
   * 不落库、不自动保存。作者在编辑框里对比、微调后自己点保存，才走 `/polish`
   * 的事实对账落新版本。`blocked_reason` 非空表示这一轮没给出改稿。
   */
  edit_proposal?: StyleEditorView | null;
  reconciliation_result?: ChapterReconciliationOutput | null;
  chapter_snapshot?: Record<string, unknown> | null;
  is_committed?: boolean;
  /**
   * 本章所在的沙盒舞台（v5.0）。`null` = 旧章节：导演台按章节目标推演，
   * 没有「这一关走不出去」的边界，也没有不等人的钟。
   */
  sandbox?: Sandbox | null;
  /**
   * 角色 id → 展示名。
   *
   * 结算回执的 `character_id`、物资变化的 `owner_character_id`、认知获取的
   * `character_id` 都是结构层主键，界面直接显示只会看到 `char_mengliu`。
   * Bible 不在前端手上，映射由后端给；认不出的 id 原样显示，不编名字。
   */
  character_names?: Record<string, string>;
}

export interface CharReconciliation {
  character_id: string;
  actual_end_status: "alive" | "dead" | "missing" | "unknown";
  actual_physical_condition?: string | null;
  actual_emotional_state: string;
}

export interface EmergentInventoryChange {
  action: "gain" | "lose" | "use";
  owner_character_id: string;
  item_name: string;
  persistence?: "standard" | "persistent_across_resets";
}

export interface EmergentKnowledgeGain {
  character_id: string;
  fact_key: string;
  fact: string;
  persistence?: "standard" | "persistent_across_resets";
}

export interface EmergentNamedEntity {
  entity_type: "character" | "location";
  name: string;
  brief_description: string;
}

export interface ChapterReconciliationOutput {
  confirmed_final_location_name: string;
  character_reconciliations: CharReconciliation[];
  emergent_inventory_changes: EmergentInventoryChange[];
  emergent_knowledge_gains: EmergentKnowledgeGain[];
  emergent_named_entities: EmergentNamedEntity[];
  verified_fulfilled_waypoint_ids: string[];
  unfulfilled_or_dropped_notes: string[];
  chapter_ending_physical_anchor: string;
  chapter_canon_summary: string;
}

export interface AutopilotRunResponse {
  chapter_id: string;
  chapter_no: number;
  turns_executed: number;
  /** 平台口径（含标点） */
  final_word_count: number;
  /** 汉字数与可直接展示的标签：`1791 字（平台计 2193，含标点）` */
  final_hanzi_count?: number;
  final_word_count_label?: string;
  final_prose: string;
  review_result: ChapterReviewOutputV3;
  editor_result?: ChapterEditorResult | null;
  turn_history: TurnExecutionRecord[];
  reconciliation_result?: ChapterReconciliationOutput | null;
  chapter_snapshot?: Record<string, unknown> | null;
  is_committed?: boolean;
}

// ---------------------------------------------------------------------------
// Document Envelope & Version Management
// ---------------------------------------------------------------------------

export type DocType =
  | "kernel"
  | "bible"
  | "genesis"
  | "contract"
  | "architecture"
  | "blueprint";

export type FieldControlType = "user_input" | "user_edited";
export type DocLifecycleStatus = "draft" | "confirmed" | "outdated";

export interface AuditIssue {
  field_paths: string[];
  issue: string;
  /**
   * 针对这条问题的具体修改方案（自然语言，允许涉及多个字段）。
   * 它不是可以回填字段的值：写入统一走「一键修复」或手动修改。
   */
  suggested_fix?: string | null;
}

export interface AuditCacheRecord {
  content_hash: string;
  passed: boolean;
  blocking_conflicts: AuditIssue[];
  warnings: AuditIssue[];
  audited_at: string;
}

export interface DocumentVersionEnvelope<T = any> {
  project_id: string;
  doc_type: DocType;
  version: number;
  lifecycle_status: DocLifecycleStatus;
  data: T;
  field_sources: Record<string, FieldControlType>;
  dependencies: Record<string, number>;
  outdated_reason?: string | null;
  audit_cache?: AuditCacheRecord | null;
  created_at?: string;
  updated_at?: string;
}

export interface ProjectDocPointer {
  project_id: string;
  doc_type: DocType;
  confirmed_version?: number | null;
  working_version: number;
  updated_at?: string;
}

export interface CascadeSuggestion {
  field_path: string;
  conflict_only: boolean;
  is_user_edited: boolean;
  proposed_value?: any;
  reason: string;
}

export interface RevisionPreview {
  preview_id: string;
  project_id: string;
  doc_type: DocType;
  base_working_version: number;
  base_content_hash: string;
  target_field_path: string;
  proposed_value?: any;
  revision_note: string;
  cascade_suggestions: CascadeSuggestion[];
  expires_at: string;
}

export interface AuditReport {
  passed: boolean;
  blocking_conflicts: AuditIssue[];
  warnings: AuditIssue[];
  cached?: boolean;
  /** 审计依据的阶段（只有 Bible 有）。骨架期扩写字段不计入阻断。 */
  phase?: "skeleton" | "expansion" | null;
  /** 本次审计对应的内容指纹；与当前内容不一致即视为已过期。 */
  content_hash?: string | null;
  /** 这份结论的产出时间（命中缓存时就是当初那次）。 */
  audited_at?: string | null;
}

/** 一条被采纳的软警告修改。`cascade` 是被它连带影响、且能证明是同一份数据的字段。 */
export interface WarningFixEdit {
  field_path: string;
  kind: "fix" | "cascade";
  old_value?: any;
  new_value?: any;
  reason: string;
  /** 引擎自己补的镜像同步（tier_system[n].tier_name ↔ tiers_or_stages[n]） */
  auto?: boolean;
}

export interface WarningFixSkipped {
  field_path: string;
  reason: string;
}

export interface WarningFixReference {
  field_path: string;
  snippet: string;
}

/** 一键修复的作用域：软警告 / 硬冲突 / 两者都修 */
export type FixScope = "warnings" | "blocking" | "all";

export interface WarningFixResult {
  applied: WarningFixEdit[];
  skipped: WarningFixSkipped[];
  /**
   * 本次修复的作用域。`blocking` 时 `warnings_before` / `warnings_after`
   * 里装的是**硬冲突**，界面据此把措辞从「警告」换成「硬冲突」。
   */
  scope?: FixScope;
  warnings_before: AuditIssue[];
  warnings_after: AuditIssue[];
  blocking_after: AuditIssue[];
  /** 警告里点到、但这一轮没能改掉的路径 */
  unresolved: string[];
  /** 改名后别处仍出现的旧名（可能是另一个实体的同名设定，不能一律替换） */
  remaining_references: WarningFixReference[];
  note: string;
  audit?: AuditReport;
}

export interface DecisionOption {
  option_id: string;
  title: string;
  description: string;
  rationale: string;
  patch_field_path: string;
  patch_value: any;
}

export interface DecisionProposeResponse {
  decision_key: string;
  options: DecisionOption[];
}





/** 一个正在跑（或刚结束）的长任务。对应后端 app/core/task_registry.py。 */
export interface TaskView {
  task_id: string;
  /** 给人看的任务名，由后端用网关的 task_name 填（例如「制定单元剧情弧与局面卡」）。 */
  label: string;
  method: string;
  path: string;
  status: "running" | "cancelling" | "cancelled" | "succeeded" | "failed";
  elapsed_ms: number;
  error: string | null;
  cancellable: boolean;
  /** 第几次尝试（1 起）。重试不新开任务，只把这一行标成「第 2 次」。 */
  attempt?: number;
  /** 上一次尝试的失败原因，用来拼「上次输出被截断，正在第 2 次重试」。 */
  last_error?: string | null;
}

export interface TaskListResponse {
  tasks: TaskView[];
  running: number;
}
