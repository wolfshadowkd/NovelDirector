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
  current_goal: string | null;
  emotion: string | null;
  status: string;
  power_state: Record<string, unknown>;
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
  degraded: boolean;
  degraded_beats: string[];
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
  degraded?: boolean;
  dropped?: Array<{ title?: string; reason?: string }>;
  reroll_budget?: Record<string, unknown> | null;
}

export interface DirectorPreview {
  text: string | null;
  cached: boolean;
  /** 超时降级：不阻塞作者，给一句提示让他直接看状态变更。 */
  degraded?: boolean;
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
  presentation: string | null;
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
}

export interface ModelConfig extends ProviderProfile {
  /** 当前生效档位：local | openai_compatible（fake 只由服务端 env 控制） */
  provider: string;
  fallback_to_fake: boolean;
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

export interface LLMLogEntry {
  id: string;
  timestamp: string;
  node: string;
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
  };
  /** EMPTY: provider returned no content (e.g. fake provider without a fallback). */
  status: "SUCCESS" | "FALLBACK" | "ERROR" | "EMPTY";
  error?: string;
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

export interface BenchmarkWork {
  id: string;
  title: string;
  platform_id: string;
  genre_primary: string;
  genre_tags: string[];
  synopsis: string;
  why_benchmark: string;
}

export interface OnboardingAnalyzeResult {
  titles: string[];
  suggested_genre: string;
  suggested_platform: string;
  platform_fit_reason: string;
  golden_finger: {
    name: string;
    mechanism: string;
    cost: string;
    visual_cue: string;
  };
  selling_points: string[];
  protagonist: {
    name: string;
    identity: string;
    core_desire: string;
    core_fear: string;
    personality: string[];
  };
  tone: Record<string, number>;
}

export interface OnboardingMarketFitResult {
  benchmark_title: string;
  pace_advice: string;
  payoff_cycle: string;
  toxic_warnings: string[];
  /** 兜底时为 null —— 没有模型判断就不给分数，界面显示「未评估」。 */
  innovation_score: number | null;
  suggestions?: string[];
  /** 标杆与本书题材的匹配程度，决定建议该借多少。 */
  benchmark_match?: "author" | "exact" | "genre_cross_platform" | "platform_other_genre" | "any";
  /** true = 模型没给出可用结果，正文来自按题材的规则兜底。 */
  degraded?: boolean;
}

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

export interface OnboardingPlanResult {
  volume_title: string;
  volume_goal: string;
  chapters: {
    chapter_no: number;
    title: string;
    goal_text: string;
    conflict: string;
    hook_text: string;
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

