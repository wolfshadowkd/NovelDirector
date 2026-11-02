import { useEffect, useMemo, useState } from "react";

import { api } from "../api";
import { useDirectorSession } from "../hooks/useDirectorSession";
import { describeDeltaValue } from "../lib/deltaValue";
import type { Chapter, FilteredOption, ForeshadowState, StateView } from "../types";
import { Badge, Card, Empty, errorText, Spinner } from "./ui";

const TYPE_LABEL: Record<string, string> = {
  advance_main: "推进主线",
  character_growth: "角色成长",
  conflict_escalation: "冲突升级",
  foreshadow: "伏笔",
  relief_humor: "调节",
  reversal: "反转",
};

/** 拍子类型是英文代码，作者读「setup / cliffhanger」没有意义。 */
const BEAT_TYPE_LABEL: Record<string, string> = {
  setup: "铺垫",
  action: "行动",
  dialogue: "对话",
  reaction: "反应",
  reveal: "揭示",
  twist: "反转",
  climax: "高潮",
  resolution: "收束",
  cliffhanger: "悬念",
  transition: "过渡",
  aftermath: "余波",
  reflection: "反思",
};

const TYPE_TONE: Record<string, "accent" | "good" | "warn" | "bad" | "neutral"> = {
  advance_main: "accent",
  character_growth: "good",
  conflict_escalation: "warn",
  reversal: "bad",
};

/** PRD 7.3 六维权重，仅用于把分数翻成作者看得懂的标签。 */
const SCORE_LABEL: Record<string, string> = {
  narrative_progress: "叙事推进",
  emotion: "情绪强度",
  character_arc: "人物弧光",
  foreshadow_balance: "伏笔平衡",
  pacing: "节奏适配",
  novelty: "新颖度",
  risk: "风险",
  total: "总分",
};

/**
 * 只渲染这七个维度，且顺序固定。
 *
 * `scores` 里还混着 `scale` / `weights` / `weights_version` / `source` /
 * `missing` 这些解释性元数据（后端为了可追溯一起落库）。早先直接
 * `Object.entries(scores)` 全量渲染，嵌套对象就显示成 `[object Object]`。
 */
const SCORE_ORDER = [
  "narrative_progress",
  "emotion",
  "character_arc",
  "foreshadow_balance",
  "pacing",
  "novelty",
  "risk",
] as const;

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

const FIELD_LABEL: Record<string, string> = {
  current_goal: "当前目标",
  emotion: "情绪",
  status: "状态",
  power_state: "状态量",
  core_fear: "核心恐惧",
  affinity: "亲近度",
  trust: "信任",
  stance: "立场",
  relation_type: "关系性质",
  progress: "进度",
  state: "状态",
  plant: "埋设",
  reinforce: "强化",
  reveal: "回收",
  close: "关闭",
  add_event: "新增事件",
  gain: "获得",
  lose: "失去",
  use: "使用",
  destroy: "销毁",
  transfer: "转移",
  add: "知悉",
  danger: "危险度",
  plugin_state: "世界插件状态",
};

const ENTITY_LABEL: Record<string, string> = {
  character: "角色",
  relationship: "关系",
  thread: "剧情线",
  foreshadow: "伏笔",
  item_holding: "持有物",
  knowledge: "认知",
  timeline: "时间线",
  world: "世界",
  goal: "目标",
  truth_fragment: "真相碎片",
};

/** 把一条 DeltaItem 翻成一句人话（评审 §2.3：作者不该读到 JSON）。 */
function describeItem(item: Record<string, unknown>): string {
  const entityType = String(item.entity_type ?? "");
  const field = String(item.field ?? "");
  const entity = ENTITY_LABEL[entityType] ?? entityType;
  const action = FIELD_LABEL[field] ?? field;
  const to = item.to_value;
  if (to === null || to === undefined) return `${entity} · ${action}`;
  const value = describeDeltaValue(to);
  const from = item.from_value;
  return from === null || from === undefined
    ? `${entity} · ${action} → ${value}`
    : `${entity} · ${action}：${String(from)} → ${value}`;
}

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
  stateVersion,
  onChanged,
  onOpenManuscript,
}: {
  projectId: string;
  chapter: Chapter;
  /** 只用于展示；会话状态由 hook 独占，见评审 D4。 */
  stateVersion?: number;
  onChanged: () => void;
  onOpenManuscript: () => void;
}) {
  const { state, actions } = useDirectorSession({
    projectId,
    chapterId: chapter.id,
    onChanged,
  });

  const [stateView, setStateView] = useState<StateView | null>(null);
  const [filtered, setFiltered] = useState<FilteredOption[] | null>(null);
  const [intent, setIntent] = useState<{ author_intent: string; current_focus: string } | null>(
    null,
  );
  const [presetBusy, setPresetBusy] = useState(false);
  const [localNotice, setLocalNotice] = useState("");

  const active = state.session?.status === "active";
  const closed = state.phase === "closed";

  useEffect(() => {
    let cancelled = false;
    api
      .getState(projectId)
      .then((data) => {
        if (!cancelled) setStateView(data);
      })
      .catch(() => undefined);
    api
      .getIntent(projectId)
      .then((data) => {
        if (!cancelled) setIntent(data);
      })
      .catch(() => {
        if (!cancelled) setIntent(null);
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, chapter.id, state.optionsVersion]);

  // 每批新选项都清掉上一次的过滤抽屉，避免展示上一轮的原因。
  useEffect(() => {
    setFiltered(null);
  }, [state.turnId]);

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
  const busy = state.busy !== null || presetBusy;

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

  async function openFiltered() {
    if (filtered || !state.session) return;
    try {
      setFiltered(await api.getFilteredOptions(projectId, state.session.id));
    } catch (err) {
      setLocalNotice(errorText(err));
      setFiltered([]);
    }
  }

  const notice = state.notice || localNotice;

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
          subtitle="每轮提交一次 Delta 推动世界状态，直到大纲目标达标解锁渲染。"
          actions={
            state.session ? (
              <Badge tone={active ? "accent" : "good"}>
                {active ? `第 ${state.roundNo} 轮` : "已收束"}
              </Badge>
            ) : (
              <Badge tone="neutral">未开启</Badge>
            )
          }
        >
          {(intent?.author_intent || intent?.current_focus) && (
            <div className="intent-strip">
              {intent?.author_intent && <div>📌 全书意图：{intent.author_intent}</div>}
              {intent?.current_focus && <div>🎯 当前焦点：{intent.current_focus}</div>}
            </div>
          )}

          {state.driftHint && (
            <div className="check-banner check-warn">
              <b>
                ⚠️ 本轮改动偏离了本章规划（{state.driftHint.off_plan_count}/
                {state.driftHint.judged_count} 项）
              </b>
              <span>
                不拦截，你自己判断要不要继续。偏离点：
                {state.driftHint.points
                  .map((point) => `${point.entity_label ?? point.entity_type}.${point.field}`)
                  .join("、")}
                {state.driftHint.unverifiable_count > 0 &&
                  `（另有 ${state.driftHint.unverifiable_count} 项是进度/好感这类数字，规划原文里没有可对照的文本，未计入）`}
              </span>
              <details>
                <summary>查看规划原文</summary>
                <ul>
                  {state.driftHint.plan_reference.must_happen.map((item, index) => (
                    <li key={`must-${index}`}>关键事件：{item}</li>
                  ))}
                  {state.driftHint.plan_reference.scene_goals.map((item, index) =>
                    item ? <li key={`scene-${index}`}>场景目标：{item}</li> : null,
                  )}
                </ul>
              </details>
              <button className="ghost" onClick={actions.ignoreDrift} disabled={busy}>
                {state.busy === "drift" ? <Spinner label="记录中…" /> : "忽略并继续"}
              </button>
            </div>
          )}

          {!state.session && (
            <div className="callout">
              <div>
                <h4>从当前状态开始多轮导演</h4>
                <p className="muted small">
                  基于当前世界状态（v{stateView?.state_version ?? stateVersion ?? 0}）与本章大纲，
                  为第 1 轮生成 3 个走向 + 1 个自定义输入。
                </p>
              </div>
              <button className="primary" onClick={actions.startSession} disabled={busy}>
                {state.busy === "session" ? <Spinner label="开启中…" /> : "开启导演会话"}
              </button>
            </div>
          )}

          {state.session && (
            <div className="session-bar">
              <span>
                轮次 <code>第 {state.roundNo} 轮</code>
              </span>
              <span>基线 v{state.session.base_state_version}</span>
              {active && (
                <>
                  <button className="ghost" onClick={() => actions.generate()} disabled={busy}>
                    {state.busy === "options" ? (
                      <Spinner label="生成中…" />
                    ) : state.options.length ? (
                      "刷新选项"
                    ) : (
                      "生成选项"
                    )}
                  </button>
                  <button className="ghost" onClick={actions.reroll} disabled={busy}>
                    {state.busy === "reroll" ? <Spinner label="重 roll 中…" /> : "🎲 换一批"}
                  </button>
                  <button
                    className="ghost danger"
                    onClick={actions.conclude}
                    disabled={busy}
                    title="显式收束不修改完成度，只把章节标为 goal_reached"
                  >
                    {state.busy === "conclude" ? <Spinner label="收束中…" /> : "🏁 手动收束"}
                  </button>
                </>
              )}
            </div>
          )}

          {state.degraded && (
            <div className="check-banner check-warn">
              <b>⚠️ 这一批选项不是模型给的</b>
              <span>
                模型这次没有返回可用结果，下面的选项卡由<strong>状态规则模板</strong>机械生成：
                文字是按当前角色/剧情线套出来的通用句，六维评分也是固定值，不含任何针对本章的判断。
                提交后会<strong>照常写入正典</strong>（进入状态与正文渲染依据）。
                建议先点「换一批」重试模型；只有在模型确实不可用时才拿它应急。
              </span>
            </div>
          )}
          {state.error && <p className="error-box">{state.error}</p>}
          {notice && <p className="notice-box">{notice}</p>}

          {closed && (
            <div className="goal-reached-banner">
              <div>
                <b>🎉 本章推进已收束</b>
                <p className="muted small">
                  结构完成度保持真实值 {(structural * 100).toFixed(0)}%，正文渲染闸门已放行。
                </p>
              </div>
              <button className="primary" onClick={onOpenManuscript}>
                前往正文渲染与校审 →
              </button>
            </div>
          )}

          {/* 确认区：选项预演 / 自定义草案，共用同一个确认位，避免两套确认逻辑 */}
          {state.stagedOption && (
            <div className="confirm-box">
              <header>
                <span>🎭 确认推进方案：{state.stagedOption.title}</span>
                <button className="icon-btn" onClick={() => actions.stage(state.stagedOption!)}>
                  ×
                </button>
              </header>
              <p className="muted small">{state.stagedOption.description}</p>

              {state.stagedOption.source === "rule_template" && (
                <div className="check-banner check-warn" style={{ margin: "10px 0 0" }}>
                  <b>⚠️ 这是模板选项，不是模型给的</b>
                  <span>
                    文字与评分都由状态规则机械生成，不含针对本章的判断。
                    提交会被服务端拒绝（模拟模式下除外）——请「换一批」重新生成，或改用自定义输入。
                  </span>
                </div>
              )}

              <div className="preview-box">
                <div className="label">🎬 角色微试演（≤120 字 · 不计入正文）</div>
                {!state.preview ? (
                  <Spinner label="正在预演角色动作与台词…" />
                ) : state.preview.text ? (
                  <pre>{state.preview.text}</pre>
                ) : (
                  <p className="muted small">
                    {state.preview.hint ?? "试演暂不可用，可直接确认或查看下方状态变更。"}
                  </p>
                )}
                {state.preview?.cached && <span className="tag">缓存命中</span>}
              </div>

              <div className="delta-box">
                <div className="label">📋 本步将改变的世界状态</div>
                <ul>
                  {(state.stagedOption.predicted_delta?.items ?? []).map((item, index) => (
                    <li key={index}>{describeItem(item)}</li>
                  ))}
                  {(state.stagedOption.predicted_delta?.items ?? []).length === 0 && (
                    <li className="muted">微小状态推进</li>
                  )}
                </ul>
                <details>
                  <summary>查看原始 Delta 字段</summary>
                  <pre>{JSON.stringify(state.stagedOption.predicted_delta, null, 2)}</pre>
                </details>
              </div>

              <div className="confirm-actions">
                <button className="ghost" onClick={() => actions.stage(state.stagedOption!)} disabled={busy}>
                  取消挑选
                </button>
                <button
                  className="primary"
                  onClick={actions.commitStaged}
                  disabled={busy || !state.stagedOption.passed_filter}
                >
                  {state.busy === `commit-${state.stagedOption.id}` ? (
                    <Spinner label="提交并更新状态…" />
                  ) : (
                    "✔ 确认推进此步"
                  )}
                </button>
              </div>
            </div>
          )}

          {state.customDraft && (
            <div className="confirm-box custom">
              <header>
                <span>✍️ 确认自定义推进</span>
                <button className="icon-btn" onClick={actions.discardCustom}>
                  ×
                </button>
              </header>
              <p className="draft-preview">{state.customDraft.preview}</p>
              <div className="delta-box">
                <div className="label">📋 将写入的状态变更</div>
                <ul>
                  {state.customDraft.draft.items.map((item, index) => (
                    <li key={index}>{describeItem(item)}</li>
                  ))}
                </ul>
                <details>
                  <summary>查看原始 Delta 字段</summary>
                  <pre>{JSON.stringify(state.customDraft.draft, null, 2)}</pre>
                </details>
              </div>
              {!state.customDraft.passed_filter && (
                <p className="error-box small">
                  未通过硬校验，不能提交：
                  {state.customDraft.violations
                    .map((v) => String((v as Record<string, unknown>).message ?? v))
                    .join("；")}
                </p>
              )}
              <div className="confirm-actions">
                <button className="ghost" onClick={actions.discardCustom} disabled={busy}>
                  改一改
                </button>
                <button
                  className="primary"
                  onClick={actions.commitCustom}
                  disabled={busy || !state.customDraft.passed_filter}
                >
                  {state.busy === "custom-commit" ? (
                    <Spinner label="写入状态…" />
                  ) : (
                    "✔ 确认并推进"
                  )}
                </button>
              </div>
            </div>
          )}

          {active && state.options.length === 0 && state.phase !== "loading" && (
            <Empty>
              还没有选项。点击「生成选项」，Director 会基于当前状态发散 3 个走向；也可以直接在下方写你的想法。
            </Empty>
          )}

          {/* 3 张选项卡 + 1 个自定义输入：等权（PRD 15.6） */}
          <div className="option-grid">
            {state.options.map((option) => {
              const staged = state.stagedOption?.id === option.id;
              const scores = option.scores ?? {};
              const missing = new Set(scores.missing ?? []);
              const dims = SCORE_ORDER.filter((key) => typeof scores[key] === "number");
              return (
                <article
                  key={option.id}
                  className={`option-card ${staged ? "is-staged" : ""}`}
                  onClick={() => actions.stage(option)}
                >
                  <header>
                    <Badge tone={TYPE_TONE[option.type] ?? "neutral"}>
                      {TYPE_LABEL[option.type] ?? option.type}
                    </Badge>
                    {option.source === "rule_template" && <Badge tone="warn">模板</Badge>}
                    <b className="option-title">{option.title}</b>
                  </header>
                  <p className="option-desc">{option.description}</p>
                  {option.risk_warning && (
                    <p className="risk">风险 · {option.risk_warning}</p>
                  )}
                  <div className="score-grid">
                    {dims.map((key) => {
                      const value = scores[key] ?? 0;
                      const guessed = missing.has(key);
                      return (
                        <span
                          key={key}
                          className={guessed ? "is-guessed" : undefined}
                          title={guessed ? "模型未给出该项，按中性分计入总分" : undefined}
                        >
                          <em>{SCORE_LABEL[key] ?? key}</em>
                          <b>{value.toFixed(1)}</b>
                        </span>
                      );
                    })}
                    {dims.length === 0 && <span className="muted">暂无评分</span>}
                  </div>
                  <footer>
                    <span className="muted small">
                      {option.predicted_delta?.items?.length ?? 0} 条状态变化
                      {typeof scores.total === "number" && ` · 总分 ${scores.total.toFixed(1)}`}
                    </span>
                    <button className={staged ? "primary" : "ghost"} disabled={busy}>
                      {staged ? "预演中" : "点选预演"}
                    </button>
                  </footer>
                </article>
              );
            })}

            {active && (
              <article className="option-card custom-card">
                <header>
                  <Badge tone="neutral">自定义</Badge>
                  <b className="option-title">写下你想推进的方向</b>
                </header>
                <textarea
                  rows={4}
                  value={state.customText}
                  onChange={(event) => actions.setCustomText(event.target.value)}
                  placeholder="例如：林昭绕过老周的视线，从钟楼背阴处的破损石梯潜入二层……"
                  maxLength={2000}
                />
                <footer>
                  <span className="muted small">先出草案，确认后才写入状态</span>
                  <button
                    className="primary"
                    onClick={actions.draftCustom}
                    disabled={busy || !state.customText.trim()}
                  >
                    {state.busy === "custom-draft" ? (
                      <Spinner label="解析中…" />
                    ) : (
                      "生成草案"
                    )}
                  </button>
                </footer>
              </article>
            )}
          </div>

          {state.filteredCount > 0 && (
            <details className="filtered-drawer" onToggle={openFiltered}>
              <summary>已过滤 {state.filteredCount} 项（未通过硬校验，不参与选择）</summary>
              {filtered === null ? (
                <Spinner label="加载中…" />
              ) : filtered.length === 0 ? (
                <p className="muted small">没有可展示的过滤记录。</p>
              ) : (
                <ul>
                  {filtered.map((option) => (
                    <li key={option.id}>
                      <b>{option.title}</b>
                      <span className="muted small">{option.filter_reason}</span>
                    </li>
                  ))}
                </ul>
              )}
            </details>
          )}
        </Card>
      </div>

      {/* ------------------------------------------------ 右栏：脚本卡（成形过程） */}
      <aside className="desk-col desk-right">
        <Card
          title="场景脚本卡"
          subtitle="FR-DIR-12：每场一张卡，列 Beat 与其主呈现的状态变化"
          actions={
            <button className="ghost" onClick={actions.loadScriptCards} disabled={busy}>
              刷新
            </button>
          }
        >
          {!state.scriptCards || state.scriptCards.scenes.length === 0 ? (
            <Empty>本章还没有场景。提交第一轮推进后会逐步长出脚本卡。</Empty>
          ) : (
            <div className="script-cards">
              {/*
                一张卡里混着两种东西：大纲写好的骨架（灰色「计划」）和推进轮
                真正落账的状态变化（彩色 facts）。不区分的话，作者会以为故事
                早就被写死了——其实灰色部分只是待兑现的计划。

                判据用 `facts.length` 而不是 `spec_version`：按架构文档，每个
                Beat 都有当前 spec（空 spec 只带场景框架），所以「有 spec」并不
                等于「这一拍被某一轮推进改过」。
              */}
              <p className="muted small script-legend">
                灰色「计划」= 只有大纲骨架，还没落具体状态变化；带彩色事实的拍子才是推进轮改出来的。
              </p>
              {state.scriptCards.scenes.map((scene) => {
                const withFacts = scene.beats.filter((beat) => beat.facts.length > 0).length;
                return (
                  <section key={scene.id} className="script-scene">
                    <header>
                      <Badge tone="accent">场景 {scene.seq}</Badge>
                      <b>{scene.location_name || "未命名场景"}</b>
                      <span className="muted small script-scene-count">
                        {withFacts}/{scene.beats.length} 拍带状态变化
                      </span>
                    </header>
                    {scene.goal_text && <p className="muted small">目标：{scene.goal_text}</p>}
                    {scene.beats.length === 0 ? (
                      <p className="muted small">这场还没有拍子。</p>
                    ) : (
                      <ol className="script-beats">
                        {scene.beats.map((beat) => {
                          const hasFacts = beat.facts.length > 0;
                          return (
                            <li
                              key={beat.beat_id}
                              className={hasFacts ? "script-beat-committed" : "script-beat-planned"}
                            >
                              <div className="beat-head">
                                <span className="beat-type">
                                  {BEAT_TYPE_LABEL[beat.beat_type] ?? beat.beat_type}
                                </span>
                                {hasFacts ? (
                                  <span className="muted small">spec v{beat.spec_version}</span>
                                ) : (
                                  <span className="muted small">无状态变化</span>
                                )}
                              </div>
                              {beat.delta_summary &&
                                (hasFacts ? (
                                  <p>{beat.delta_summary}</p>
                                ) : (
                                  <p className="muted small">计划：{beat.delta_summary}</p>
                                ))}
                              {beat.facts.length > 0 && (
                                <ul className="beat-facts">
                                  {beat.facts.map((fact) => (
                                    <li key={fact.delta_item_id}>
                                      <span className="fact-entity">
                                        {ENTITY_LABEL[fact.entity_type] ?? fact.entity_type}
                                      </span>
                                      <span>{FIELD_LABEL[fact.field] ?? fact.field}</span>
                                      {/* to_value 是 JSONB：knowledge.add / timeline.add_event
                                          都是对象，String() 会渲染成 [object Object]。 */}
                                      <span className="fact-value">
                                        {describeDeltaValue(fact.to_value)}
                                      </span>
                                    </li>
                                  ))}
                                </ul>
                              )}
                              {beat.must_not_include.length > 0 && (
                                <p className="muted small">
                                  禁写：{beat.must_not_include.join("、")}
                                </p>
                              )}
                            </li>
                          );
                        })}
                      </ol>
                    )}
                  </section>
                );
              })}
            </div>
          )}
        </Card>

        <Card title="本章推进状态">
          <dl className="kv">
            <dt>章节状态</dt>
            <dd>
              <Badge tone={closed ? "good" : "accent"}>{chapter.status}</Badge>
            </dd>
            <dt>结构完成度</dt>
            <dd>{(structural * 100).toFixed(0)}%</dd>
            <dt>目标达成</dt>
            <dd>{chapter.goal_reached_at ? "是" : "否"}</dd>
            <dt>当前轮次</dt>
            <dd>第 {state.roundNo || 1} 轮</dd>
          </dl>
          {closed && (
            <button className="primary" onClick={onOpenManuscript} style={{ width: "100%" }}>
              前往正文渲染 →
            </button>
          )}
        </Card>
      </aside>
    </div>
  );
}
