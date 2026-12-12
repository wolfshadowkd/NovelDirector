import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ApiError, api } from "../api";
import type {
  Chapter,
  ChapterExecutionContextView,
  Sandbox,
  ChapterGateDetail,
  ForeshadowState,
  NarrativeArc,
  PointerAdvance,
  PressurePack,
  StateView,
  WorkingStateResponse,
} from "../types";
import { Badge, Card, Empty, errorText, Spinner } from "./ui";

/** 闸门失败时 `details.failed_checks` 里的人话标签。
 *
 * 必须与后端 `quality/gate.py` 的 `CHECKLIST` 一一对应：标签写错不会报错，
 * 只会让作者对着「必须发生的事没全部兑现」去找一个根本不存在的问题。
 */
const CHECK_LABEL: Record<string, string> = {
  C1_hook: "章末要知道「下一步有什么危险、还有多久」",
  C2_agency: "主角做了一个有代价的主动选择",
  C3_event: "本章至少 3 个状态位移",
  C4_mechanism: "核心机制显形且写出代价",
  C5_voice: "没有「换个人说也一样」的对白",
  C6_repeat: "章内没有重复的动作 / 台词 / 比喻",
  C7_prop: "必现的具体物至少出现 2 个",
  C8_pov: "没有视角越界（写他人内心）",
  C9_leak: "没有提前透露禁区的真相",
  C10_length: "字数落在目标区间内（目标 ±10%，代码数出来的）",
  // 旧报告里的历史 check_id，保留以免老数据渲染成空白
  C2_waypoints: "（旧报告）必须发生的事全部兑现",
  C3_exit_hook: "章末钩子必须落地",
  C6_no_repeat: "不得重演已演过的拍",
  C7_metrics: "字数与事件密度达标",
  C8_contract: "契约红线不得违背",
};

const ROUTE_LABEL: Record<string, string> = {
  blueprint: "结构层（本章局面卡）",
  director: "导演层（回合方案）",
  editor: "编辑层（定向精修）",
};

/** 闸门路由 → 作者该按哪个按钮。最上游的层先修，否则下游改了也白改。 */
const ROUTE_HINT: Record<string, string> = {
  blueprint: "问题在结构层：局面卡或钩子本身没设计好，重排本章局面卡后再推演。",
  director: "问题在导演层：这几拍的方案就不对，回到推演台换方案重演。",
  editor: "问题在文字层：结构与情节没问题，让编辑定向精修即可。",
};

/** 归一化之后的缺项：一律有 `check_id`，其余可选。 */
type FailedCheck = {
  check_id: string;
  question?: string;
  evidence?: string;
  fix?: string;
};

/**
 * 指针推进的人话。
 *
 * 这一段是「书架上的卷名为什么会自己变」的唯一解释。三件事可以同时发生：
 * 封了上一卷、抬了下一卷、换了一幕——所以用数组拼，不要写成 if/else 链。
 * 提前毕业（`graduation_pending`）单独说：它不是自动动作，是等作者拍板。
 */
function describePointerAdvance(advance?: PointerAdvance | null): string {
  if (!advance) return "";
  const lines: string[] = [];
  if (advance.volume_closed) {
    lines.push(
      `📕 第 ${advance.volume_closed.ref_no} 卷《${advance.volume_closed.title}》已满足毕业条件，封卷于第 ${advance.chapter_no} 章。`,
    );
  }
  if (advance.next_volume) {
    lines.push(
      `📗 已抬上第 ${advance.next_volume.ref_no} 卷《${advance.next_volume.title}》，从第 ${advance.next_volume.start_chapter ?? advance.chapter_no + 1} 章起算。`,
    );
  }
  if (advance.arc_advanced) {
    lines.push(
      `🎬 换幕：现在演的是《${advance.arc_advanced.arc_name}》——${advance.arc_advanced.arc_goal}`,
    );
  }
  if (advance.graduation_pending) {
    lines.push("⚠️ 本卷毕业条件已经满足，但章数还没到预算下限，先不自动封卷。想现在收尾可在书架封卷。");
  }
  if (advance.climax_due) {
    lines.push("⏳ 本卷章数已到预算的 75%，毕业条件还没满足——接下来这一幕该往卷末总爆发收了。");
  }
  return lines.join("\n");
}

/**
 * 把 `failed_checks` 归一化成对象数组。
 *
 * 后端有**两种形状同时在线**，而且都不算错：
 * - `chapters.gate_detail`（视图里读到的）：`{check_id, evidence, fix}`
 * - 409 `GATE_FAILED` 的 `details`：完整的 CheckItem，多 `question` / `passed`
 *
 * 早期版本还直接给过裸字符串。渲染前不归一化就会抛
 * `Objects are not valid as a React child (found: object with keys
 * {check_id, question, passed, evidence, fix})` —— 整页白屏。
 */
function normalizeFailedChecks(raw: unknown): FailedCheck[] {
  if (!Array.isArray(raw)) return [];
  return raw.map((item, idx) => {
    if (typeof item === "string") return { check_id: item };
    if (item && typeof item === "object") {
      const obj = item as Record<string, unknown>;
      const id = obj.check_id ?? obj.id;
      return {
        check_id: typeof id === "string" && id ? id : `#${idx + 1}`,
        question: typeof obj.question === "string" ? obj.question : undefined,
        evidence: typeof obj.evidence === "string" ? obj.evidence : undefined,
        fix: typeof obj.fix === "string" ? obj.fix : undefined,
      };
    }
    return { check_id: String(item) };
  });
}

/** 清单条目可能是字符串，也可能是对象——一律转成能渲染的文本，绝不塞对象进 JSX。 */
function textOf(item: unknown): string {
  if (typeof item === "string") return item;
  if (item === null || item === undefined) return "";
  if (typeof item === "number" || typeof item === "boolean") return String(item);
  if (typeof item === "object") {
    const obj = item as Record<string, unknown>;
    const label = obj.text ?? obj.content ?? obj.description ?? obj.item ?? obj.check_id;
    if (typeof label === "string") return label;
    return JSON.stringify(item);
  }
  return String(item);
}

/**
 * 两段文本是否是"同一段话"（忽略空白差异）。
 *
 * 摘要先行模式下，一回合的 `timeline_summary` 与 `scene_text` 指向同一个字符串，
 * 回合卡片就会把同一段话印两遍：上面一遍「Canon 事实记录」，下面一遍「正文」。
 * 只比长度不比内容会漏掉"内容相同但换行不同"的情况，所以这里先抹掉所有空白。
 */
function sameText(a?: string | null, b?: string | null): boolean {
  const strip = (s?: string | null) => (s || "").replace(/\s+/g, "");
  const left = strip(a);
  return left.length > 0 && left === strip(b);
}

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

/**
 * 当前舞台卡片：这一关的边界、出口、时钟与已发现的线索。
 *
 * 导演台的三个方案现在是「岔路口」而不是「走到同一个结局的不同姿势」。
 * 作者要先看见自己站在哪一块舞台上，才读得懂三个方向各自在赌什么。
 * 没有舞台（旧章节）时整张卡不出现——不显示一张空壳，也不假装有边界。
 */
function SandboxCard({ sandbox }: { sandbox: Sandbox }) {
  const running = sandbox.clocks.filter((clock) => !clock.spent);
  const found = sandbox.clue_pool.filter((clue) => clue.found);
  const shell: React.CSSProperties = {
    background: "#161a22",
    border: "1px solid var(--line)",
    borderRadius: "8px",
    padding: "14px 16px",
    marginBottom: "16px",
  };
  return (
    <div style={shell}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "10px", gap: 8, flexWrap: "wrap" }}>
        <span style={{ fontSize: "14px", fontWeight: 600, color: "var(--accent)" }}>
          🎭 当前舞台 · {sandbox.name}
        </span>
        <Badge tone="neutral">
          {sandbox.seq_no > 0 ? `第 ${sandbox.seq_no} 关` : "本关"}
        </Badge>
      </div>
      <div className="kv small" style={{ gap: "4px 12px", marginBottom: 10 }}>
        <span style={{ color: "var(--muted)" }}>边界</span>
        <span>{sandbox.boundary || "—"}</span>
        <span style={{ color: "var(--muted)" }}>出口</span>
        <span>{sandbox.exit_condition || "由作者决定"}</span>
      </div>
      <div style={{ display: "flex", flexWrap: "wrap", gap: "6px 14px", fontSize: 12 }}>
        {running.map((clock) => (
          <span key={clock.clock_id} style={{ color: clock.kind === "countdown" ? "var(--warn)" : "var(--good)" }}>
            {clock.kind === "countdown" ? "⏳" : "▸"} {clock.name} {clock.step}/{clock.total_steps}
          </span>
        ))}
        {running.length === 0 && <span className="muted">（没有在走的钟）</span>}
      </div>
      {found.length > 0 && (
        <div className="muted small" style={{ marginTop: 6, lineHeight: 1.7 }}>
          已发现的线索：{found.map((clue) => clue.surface).join("；")}
        </div>
      )}
    </div>
  );
}

/**
 * L1 压力包卡片：这一章"谁在拦 / 怎么拦 / 让我付什么 / 还剩多久"。
 *
 * 以前这里只有一段静态说明文字——作者看不到这本书到底有哪些对手、哪些代价、
 * 倒计时还剩多少，也就无从判断 Director 是不是在拿同一张牌反复打。
 */
function PressurePackCard({
  pressure,
  busy,
  onRegenerate,
  exhaustedFlag,
}: {
  pressure: PressurePack | null | undefined;
  busy: boolean;
  onRegenerate: () => void;
  /** 后端闸门报的「压力耗尽」（来自 gate_detail），比前端推算的更权威 */
  exhaustedFlag: boolean;
}) {
  const exhausted = exhaustedFlag || !!pressure?.exhausted;

  const header = (
    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "10px" }}>
      <span style={{ fontSize: "14px", fontWeight: 600, color: "var(--accent)" }}>
        🗡️ 本章压力包（L1 对抗结构）
      </span>
      <button
        type="button"
        className="ghost small"
        onClick={onRegenerate}
        disabled={busy}
        title="牌打完了（PressureExhausted）或对手不够硬时，只重出这一章，不动同 arc 的其他章"
      >
        {busy ? <Spinner label="重出中…" /> : "🔄 重出本章压力包"}
      </button>
    </div>
  );

  const shell: React.CSSProperties = {
    background: "#161a22",
    border: "1px solid var(--line)",
    borderRadius: "8px",
    padding: "14px 16px",
    marginBottom: "16px",
  };
  const rowLabel: React.CSSProperties = {
    fontSize: "11px",
    color: "var(--muted)",
    letterSpacing: "0.04em",
    paddingTop: "2px",
  };
  const rowBody: React.CSSProperties = { fontSize: "12px", color: "var(--text)", lineHeight: 1.75 };

  if (!pressure) {
    return (
      <div style={shell}>
        {header}
        <div className="muted small" style={{ lineHeight: 1.7 }}>
          本章没有可玩的压力包：这本书还没有 L0 压力法则，或本章的压力包被判定不可玩。
          此时 Director 退回 v3.0 行为——不从「对手 / 手段 / 代价」矩阵取组合，
          也就没有「已打过的牌」可判重。
        </div>
      </div>
    );
  }

  const clock = pressure.clock;
  const total = clock?.total_hours ?? 0;
  const remain = clock?.remaining ?? 0;
  const pct = total > 0 ? Math.max(0, Math.min(1, remain / total)) : 0;
  const usedCount = pressure.costs.filter((c) => c.spent).length;

  return (
    <div style={shell}>
      {header}

      {exhausted && (
        <div style={{ fontSize: "12px", color: "var(--bad)", marginBottom: "10px", lineHeight: 1.7 }}>
          ⚠️ 本章的牌已打完、升级阶梯也用完了。Director 这一拍只能硬编或重复上一张——
          点上面按钮换一批牌。
        </div>
      )}

      {/* 对手：它要什么、这一章它想达成什么 */}
      <div style={{ display: "grid", gridTemplateColumns: "64px minmax(0, 1fr)", gap: "10px", marginBottom: "10px" }}>
        <div style={rowLabel}>对手</div>
        <div style={rowBody}>
          <div style={{ color: "var(--text)", fontWeight: 600 }}>
            {pressure.antagonist_name || "（未命名）"}
            {pressure.antagonist_id && pressure.antagonist_id !== pressure.antagonist_name && (
              <span style={{ color: "var(--muted)", fontWeight: 400, marginLeft: "6px" }}>{pressure.antagonist_id}</span>
            )}
          </div>
          {pressure.antagonist_want && (
            <div style={{ color: "var(--muted)" }}>要：{pressure.antagonist_want}</div>
          )}
          {pressure.antagonist_intent && (
            <div style={{ color: "var(--muted)" }}>本章：{pressure.antagonist_intent}</div>
          )}
        </div>
      </div>

      {/* 倒计时：剩余 / 可见信号 / 到期后果 */}
      {clock && (clock.name || clock.clock_id) && (
        <div style={{ display: "grid", gridTemplateColumns: "64px minmax(0, 1fr)", gap: "10px", marginBottom: "10px" }}>
          <div style={rowLabel}>倒计时</div>
          <div style={rowBody}>
            <div style={{ color: "var(--text)", fontWeight: 600 }}>
              {clock.name || clock.clock_id}
              <span style={{ color: remain <= 0 ? "var(--bad)" : "var(--accent)", fontWeight: 600, marginLeft: "8px" }}>
                剩 {remain.toFixed(1)}
                {total > 0 ? ` / ${total.toFixed(0)}` : ""} 小时
              </span>
            </div>
            {total > 0 && (
              <div style={{ height: "4px", background: "var(--line)", borderRadius: "2px", margin: "6px 0", overflow: "hidden" }}>
                <div
                  style={{
                    width: `${pct * 100}%`,
                    height: "100%",
                    background: pct > 0.4 ? "var(--warn)" : "var(--bad)",
                  }}
                />
              </div>
            )}
            {clock.visible_signal && <div style={{ color: "var(--muted)" }}>信号：{clock.visible_signal}</div>}
            {clock.on_expire && <div style={{ color: "var(--warn)" }}>到期：{clock.on_expire}</div>}
          </div>
        </div>
      )}

      {/* 可打的牌：打过的划掉而不是隐藏——"还剩什么"要能一眼看出来 */}
      <div style={{ display: "grid", gridTemplateColumns: "64px minmax(0, 1fr)", gap: "10px", marginBottom: "10px" }}>
        <div style={rowLabel}>
          可打的牌
          <div style={{ color: usedCount > 0 ? "var(--warn)" : "var(--muted)" }}>
            {usedCount}/{pressure.costs.length}
          </div>
        </div>
        <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
          {pressure.costs.length === 0 && <div style={rowBody}>（本章无可用代价）</div>}
          {pressure.costs.map((c) => (
            <div
              key={c.cost_id || c.action}
              style={{
                display: "grid",
                gridTemplateColumns: "76px minmax(0, 1fr)",
                gap: "8px",
                padding: "6px 8px",
                background: c.spent ? "#141821" : "var(--bg)",
                border: `1px solid ${c.spent ? "var(--line-soft)" : "var(--line)"}`,
                borderRadius: "6px",
                opacity: c.spent ? 0.55 : 1,
                fontSize: "12px",
                lineHeight: 1.7,
              }}
            >
              <div style={{ color: c.spent ? "var(--muted)" : "var(--accent)", fontFamily: "ui-monospace, monospace" }}>
                {c.cost_id || "—"}
                {c.spent && <div style={{ color: "var(--muted)", fontSize: "11px" }}>已用</div>}
              </div>
              <div style={{ minWidth: 0, color: c.spent ? "var(--muted)" : "var(--text)" }}>
                <div style={{ textDecoration: c.spent ? "line-through" : "none" }}>{c.cost}</div>
                <div style={{ color: "var(--muted)", fontSize: "11px" }}>
                  {c.action && <>触发：{c.action}　</>}
                  {c.irreversible && <span style={{ color: "var(--bad)" }}>不可逆</span>}
                </div>
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* 已打过的牌：判重依据。没有就整段不出现，避免空标题 */}
      {pressure.spent.length > 0 && (
        <div style={{ display: "grid", gridTemplateColumns: "64px minmax(0, 1fr)", gap: "10px", marginBottom: "10px" }}>
          <div style={rowLabel}>已打过</div>
          <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
            {pressure.spent.map((s, i) => (
              <div key={`spent-${s.turn_no}-${i}`} style={{ fontSize: "12px", color: "var(--muted)", lineHeight: 1.7 }}>
                <span style={{ color: "var(--accent)", marginRight: "6px" }}>T{s.turn_no}</span>
                {s.actor || "—"} / {s.method || "—"} / {s.cost || "—"}
              </div>
            ))}
            {/* 早期账本只存了模型写的描述文本，没存代价 id，对不上具体牌面。
                这里如实说明，否则「已打过 1」配「已用 0/2」看起来像记账坏了。 */}
            {pressure.spent.length > usedCount && (
              <div style={{ fontSize: "11px", color: "var(--muted)", lineHeight: 1.7 }}>
                其中 {pressure.spent.length - usedCount} 条是早期记录（只存描述文本、没有代价 id），
                对不上具体牌面；之后的回合会按 id 记账。
              </div>
            )}
          </div>
        </div>
      )}

      {/* 升级阶梯：只显示下一级 + 总数，全列出来会把卡片撑成文档 */}
      {pressure.next_escalation && (
        <div style={{ display: "grid", gridTemplateColumns: "64px minmax(0, 1fr)", gap: "10px", marginBottom: "10px" }}>
          <div style={rowLabel}>下一级</div>
          <div style={{ ...rowBody, color: "var(--accent)" }}>
            <span style={{ color: "var(--warn)", fontWeight: 600 }}>L{pressure.next_escalation.level}</span>{" "}
            {pressure.next_escalation.new_pressure}
            {pressure.next_escalation.new_cost && (
              <span style={{ color: "var(--muted)" }}>（同时新增代价：{pressure.next_escalation.new_cost}）</span>
            )}
            <div style={{ color: "var(--muted)", fontSize: "11px" }}>
              触发：{pressure.next_escalation.trigger || "本章常规代价用完"}
              {pressure.escalation_ladder.length > 1 && `　共 ${pressure.escalation_ladder.length} 级`}
            </div>
          </div>
        </div>
      )}

      {/* 必现物 + 环境压力：这两项是 C7_prop 与"这个世界怎么杀人"的依据 */}
      {pressure.required_material.length > 0 && (
        <div style={{ display: "grid", gridTemplateColumns: "64px minmax(0, 1fr)", gap: "10px", marginBottom: "6px" }}>
          <div style={rowLabel}>必现物</div>
          <div style={{ ...rowBody, color: "var(--muted)" }}>{pressure.required_material.join("、")}</div>
        </div>
      )}
      {pressure.kill_rules.length > 0 && (
        <div style={{ display: "grid", gridTemplateColumns: "64px minmax(0, 1fr)", gap: "10px" }}>
          <div style={rowLabel}>环境压力</div>
          <div style={{ ...rowBody, color: "var(--muted)", fontSize: "11px" }}>
            {pressure.kill_rules.join("　·　")}
          </div>
        </div>
      )}

      <div className="muted small" style={{ marginTop: "10px", lineHeight: 1.7 }}>
        对手、手段、代价与倒计时由 L0 压力法则派生，Director 每回合从中选一张<b>没打过</b>的牌；
        牌打完时必须升级，而不是重复上一张。
      </div>
    </div>
  );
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
  /** 精修失败原因就地显示在按钮下面：报告区在页面底部，顶部那条 notice 常常在视野外，
   *  于是"点了没反应"实际上是"错误提示在屏幕上方"。 */
  const [refineError, setRefineError] = useState<string | null>(null);
  /** 策略操作的在途标记：'gen' 表示正在重出三组策略，其余是正在选定的 strategy_id */
  const [strategyBusy, setStrategyBusy] = useState<string | null>(null);
  const [actorPreviews, setActorPreviews] = useState<Record<string, string>>({});
  const [actorBusy, setActorBusy] = useState<Record<string, boolean>>({});
  /** 闸门没过时的缺项清单（来自 409 GATE_FAILED 的 details，或视图里的 gate_detail） */
  const [gateDetail, setGateDetail] = useState<ChapterGateDetail | null>(null);
  /** 最近一次 409 的针对性提示，比笼统的 errorText 更有用 */
  const [execHint, setExecHint] = useState<string | null>(null);
  /** 跨章结算失败的原因，就地显示在按钮上方。
   *  报告区在页面底部，顶部那条 notice 常常在视野外——作者点了「确认定稿并跨章」
   *  看到的就是"没反应"，实际是错误提示在屏幕另一头。 */
  const [commitError, setCommitError] = useState<string | null>(null);
  const inFlightRef = useRef(false);

  // 缺项清单可能来自视图（gate_detail）或 409 的 details，形状不同；统一在这里
  // 归一化，渲染处只管画。见 `normalizeFailedChecks`。
  const failedChecks = useMemo(
    () => normalizeFailedChecks(gateDetail?.failed_checks),
    [gateDetail]
  );

  /**
   * 闸门判死、作者还没放行：此时库里没有 `is_current` 版本，跨章结算必然被拒。
   *
   * 以前这个状态下按钮照常显示「确认定稿并跨章」，点下去后端回一句
   * 「本章正文还没入库」——正文明明在库里，只是被闸门以 `is_current=false` 落库。
   * 作者的正确动作是"人工放行"或"先改掉未过项"，而那个按钮在页面另一块区域。
   * 现在按钮自己改道：点一次 → 填放行理由 → 放行 → 继续结算。
   */
  const gateBlocked =
    !!execCtx &&
    !execCtx.is_committed &&
    !gateDetail?.override &&
    (execCtx.status === "needs_human" || gateDetail?.verdict === "REJECT");

  /**
   * 「一键精修」的目标项：直接取自 `review_result`，不取 `gateDetail`。
   *
   * 两个来源形状不同且 `gateDetail` 只在 409 之后才被写入——刷新页面后它可能是
   * null，而 `review_result` 每次都在。按钮的可用性必须跟"确实有未过项"一致，
   * 不能因为前端少存了一份快照就消失。
   */
  const refineTargets = useMemo(
    () => (execCtx?.review_result?.checks ?? []).filter((c) => !c.passed).map((c) => c.check_id),
    [execCtx?.review_result]
  );

  const loadExecutionContext = useCallback(async () => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    setExecLoading(true);
    setExecError(null);
    try {
      const ctx = await api.getExecutionContext(projectId, chapter.id);
      setExecCtx(ctx);
      // 视图里的 gate_detail 是落库的闸门快照：刷新/重启后靠它恢复缺项清单，
      // 否则「未通过的检查项」整块会消失，只剩 9 项清单。
      if (ctx.gate_detail) setGateDetail(ctx.gate_detail);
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
      setExecCtx((prev) =>
        prev ? { ...prev, current_options: opts, option_generation_error: "" } : null
      );
    } catch (err) {
      setLocalNotice(errorText(err));
    } finally {
      setExecBusy(null);
    }
  }

  /** 重出 3 组章节策略。策略层只给目标/冲突/锚点/功能位，不给情节。 */
  async function handleRefreshStrategies() {
    setStrategyBusy("gen");
    try {
      await api.generateChapterStrategies(projectId, chapter.id, true);
      // 策略列表在 ctx 里，重出后必须重新拉上下文，否则界面还显示旧的三组
      const ctx = await api.getExecutionContext(projectId, chapter.id);
      setExecCtx(ctx);
    } catch (err) {
      setLocalNotice(errorText(err));
    } finally {
      setStrategyBusy(null);
    }
  }

  /** 选定策略：后端据此重建锚点窗口、按策略预算重排场景，并生成第一批选项。 */
  async function handleSelectStrategy(strategyId: string) {
    setStrategyBusy(strategyId);
    try {
      const ctx = await api.selectChapterStrategy(projectId, chapter.id, strategyId);
      setExecCtx(ctx);
      // 策略成功、方案失败是两件事：页面照常切到"已定策略"，但必须把原因说出来，
      // 否则作者看到的就是"点了没反应"。
      if (ctx.option_generation_error) {
        setLocalNotice(
          `策略已生效，但场景方案没生成出来：${ctx.option_generation_error}`
        );
      }
      onChanged();
    } catch (err) {
      setLocalNotice(errorText(err));
    } finally {
      setStrategyBusy(null);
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
    setExecHint(null);
    try {
      const nextCtx = await api.selectAndRenderTurn(projectId, chapter.id, {
        option_id: optionId,
        // 乐观锁：双击「选定并渲染」时第二次会被 409 挡住，不会渲染两遍同一拍
        expected_state_version: execCtx?.state_version,
      });
      setExecCtx(nextCtx);
      onChanged();
    } catch (err) {
      if (err instanceof ApiError && err.code === "BEAT_REPEATED") {
        // 这一拍本章已经演过：不重渲染，换一个方案
        const details = (err.details ?? {}) as {
          repeated_from_turn?: number;
          action?: string;
        };
        setExecHint(
          `⚠️「${details.action ?? "这一拍"}」在第 ${details.repeated_from_turn ?? "?"} 回合已经演过了。` +
            `换一个方案——同一件事再演一遍，读者会当场出戏。`
        );
      } else if (err instanceof ApiError && err.code === "IDEMPOTENCY_MISMATCH") {
        // 版本过期（多为双击或另一标签页已提交）：直接刷新，不再烧一次渲染
        setExecHint("这一回合已被处理过（可能是重复点击）。已刷新到最新进度，请确认后继续。");
        await loadExecutionContext();
        return;
      } else {
        setLocalNotice(errorText(err));
      }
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
    setExecHint(null);
    setCommitError(null);
    try {
      const finalCtx = await api.finalizeChapterGate(projectId, chapter.id, 1);
      setExecCtx(finalCtx);
      setGateDetail(finalCtx.gate_detail ?? null);
      onChanged();
    } catch (err) {
      if (err instanceof ApiError && err.code === "GATE_FAILED") {
        // 409：产物与质量契约冲突。展示缺项清单 + 「重出该层 / 人工放行」两条路，
        // 而不是让作者对着一个红色 toast 猜哪里不对。
        const details = (err.details ?? {}) as ChapterGateDetail;
        setGateDetail(details);
        setExecHint(
          `🚧 质量闸门未通过（${ROUTE_LABEL[String(details.route ?? "")] ?? "未知层"}）。` +
            (ROUTE_HINT[String(details.route ?? "")] ?? "")
        );
        // 视图里的 status 已变成 needs_human，重新拉一次让界面同步
        await loadExecutionContext();
      } else {
        setLocalNotice(errorText(err));
      }
    } finally {
      setExecBusy(null);
    }
  }

  /**
   * AI 一键精修：对当前**所有**未过项做一次全文精修，然后自动复检。
   *
   * 与「立即触发终审质检」的区别：不看 route。结构层（蓝图/导演层）的问题，
   * 自动闭环会直接退回上游；作者点这里的意思是"先让 AI 在现有正文里补掉"。
   * 精修后的全文就在返回的 `full_prose` 里，不用另开接口去取。
   */
  async function handleAIRefine() {
    setExecBusy("refine");
    setExecHint(null);
    setRefineError(null);
    setCommitError(null);
    try {
      const next = await api.refineChapterWithAI(projectId, chapter.id);
      setExecCtx(next);
      setGateDetail(next.gate_detail ?? null);
      const r = next.refine_result;
      if (!r) {
        setLocalNotice("精修接口已返回，但没有拿到本轮结果记录。");
      } else if (r.guard) {
        // 护栏拦下：原稿没写回，必须让作者看见原因，否则就是"点了没反应"。
        setRefineError(`护栏拦下：${r.guard}`);
        setLocalNotice(`🛡 这一稿被护栏拦下：${r.guard}。原稿已保留。`);
      } else if (!r.changed) {
        setRefineError(r.note);
        setLocalNotice(`⚠️ ${r.note}`);
      } else if (r.verdict_after === "PASS") {
        setLocalNotice(
          `✅ AI 精修完成并复检通过：${r.before_words} → ${r.after_words} 字（${
            r.mode === "edits" ? `定点改 ${r.edits_applied?.length ?? 0} 处` : "全文重写"
          }），全文见下方。可以确认定稿。`
        );
      } else if (r.verdict_after === "REVIEW_FAILED") {
        setRefineError(r.note);
        setLocalNotice(`⚠️ ${r.note}`);
      } else {
        setLocalNotice(
          `⚠️ AI 精修完成（${r.before_words} → ${r.after_words} 字，${
            r.mode === "edits" ? `定点改 ${r.edits_applied?.length ?? 0} 处` : "全文重写"
          }），复检仍有 ${r.remaining_checks.length} 项未过。`
        );
      }
      onChanged();
    } catch (err) {
      const msg = errorText(err);
      setRefineError(msg);
      setLocalNotice(msg);
    } finally {
      setExecBusy(null);
    }
  }

  async function handleCopyRefined() {
    const text = execCtx?.full_prose ?? "";
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      setLocalNotice("📋 精修全文已复制到剪贴板。");
    } catch {
      setLocalNotice("复制失败：浏览器拒绝了剪贴板权限，请手动选中正文复制。");
    }
  }

  /**
   * 人工放行的理由输入框。把"为什么被拦"写进对话框，作者才知道自己在放行什么。
   *
   * 用 `window.prompt` 而不是自建弹窗：这里必须**阻塞**——理由没填就不能往下走，
   * 而自建弹窗一旦被 Esc 关掉，作者会以为放行成功了。
   */
  function askOverrideReason(): string {
    const verdict = gateDetail?.verdict ? String(gateDetail.verdict) : "未通过";
    const head =
      `质量闸门判 ${verdict}` +
      (failedChecks.length > 0 ? `（${failedChecks.length} 项未过）` : "") +
      "：\n";
    const items = failedChecks
      .slice(0, 5)
      .map(
        (c) =>
          `· ${c.check_id} — ${CHECK_LABEL[c.check_id] ?? c.question ?? "见审查报告"}`
      )
      .join("\n");
    const more =
      failedChecks.length > 5 ? `\n· 还有 ${failedChecks.length - 5} 项…` : "";
    const tail =
      "\n\n放行后本章会以「人工放行」状态定稿并推进跨章结算，" +
      "理由会写进 chapters.gate_detail.override（可追溯）。\n" +
      "请输入放行理由（至少 2 个字）：";
    return window.prompt(head + (items ? `${items}${more}` : "（未记录具体缺项）") + tail) ?? "";
  }

  /** 人工放行。返回是否成功，供「放行并定稿」串联下一步。 */
  async function handleOverrideGate(reasonInput?: string): Promise<boolean> {
    const reason = (reasonInput ?? askOverrideReason()).trim();
    if (reason.length < 2) {
      if (reason) setLocalNotice("放行理由至少 2 个字，否则无法追溯。");
      return false;
    }
    setExecBusy("override");
    setCommitError(null);
    try {
      await api.overrideChapterGate(projectId, chapter.id, reason);
      setGateDetail((prev) => ({
        ...(prev ?? {}),
        override: { reason, at: new Date().toISOString() },
      }));
      setLocalNotice("✅ 已人工放行本章，放行理由已记录。");
      await loadExecutionContext();
      onChanged();
      return true;
    } catch (err) {
      const msg = errorText(err);
      setCommitError(`人工放行失败：${msg}`);
      setLocalNotice(msg);
      return false;
    } finally {
      setExecBusy(null);
    }
  }

  /** 闸门判死时的定稿入口：先人工放行（填理由），再跨章结算。 */
  async function handleOverrideThenCommit() {
    if (!(await handleOverrideGate())) return;
    await handleCommitRollover(false);
  }

  async function handleRegeneratePressure() {
    const reason = window.prompt(
      "重出本章压力包会换掉对抗者/手段/代价/倒计时，已生成的回合方案作废。\n" +
        "想强调什么？（可留空，例如「换一个更硬的对手」）",
      ""
    );
    if (reason === null) return;
    setExecBusy("pressure");
    try {
      const res = await api.regenerateChapterPressure(projectId, chapter.id, {
        reason,
        keep_spent: true,
      });
      setLocalNotice(
        res.persisted
          ? "🔄 本章压力包已重出并写回蓝图。"
          : "🔄 压力包已重出（仅本次会话生效，写回蓝图失败，已记录日志）。"
      );
      await loadExecutionContext();
    } catch (err) {
      setLocalNotice(errorText(err));
    } finally {
      setExecBusy(null);
    }
  }

  /**
   * 跨章结算。
   *
   * `allowOverrideChain`：后端回 `GATE_NOT_PASSED` 时自动接着弹人工放行。
   * 这条是给"前端状态过期"兜底的——正常情况下 `gateBlocked` 已经让按钮改道，
   * 根本走不到这里。只链一层，放行失败或理由没填就停。
   */
  async function handleCommitRollover(allowOverrideChain = true) {
    setExecBusy("commit");
    setCommitError(null);
    try {
      const commCtx = await api.commitAndRolloverChapter(projectId, chapter.id);
      setExecCtx(commCtx);
      if (commCtx.gate_detail) setGateDetail(commCtx.gate_detail);
      // 建书只排当前章：下一章由这次结算续排。排不出来要说出来——
      // 静默「没有下一章」会让作者以为写完就卡死了。
      const next = commCtx.next_chapter;
      // 卷/幕指针动了就要说出来。封卷、换幕都是「作者的书往前挪了一格」，
      // 只在后台悄悄改库的话，书架上的卷名和导演台的幕名会自己变，没人解释。
      const moved = describePointerAdvance(commCtx.pointer_advance);
      const base = next && next.created && next.chapter_no
        ? `✅ 本章已定稿入库，并已按实际发生的事排出第 ${next.chapter_no} 章《${next.title ?? ""}》。`
        : next && next.error
          ? `✅ 本章已定稿入库，但下一章没排出来：${next.error}`
          : "✅ 本章终稿状态已对账并提交！已封印 Canon 快照，成功推进跨章起跑线。";
      setLocalNotice(moved ? `${base}\n${moved}` : base);
      onChanged();
    } catch (err) {
      const msg = errorText(err);
      // 就地显示：这条错误决定作者下一步做什么，不能只写进视野外的顶部 notice。
      setCommitError(msg);
      setLocalNotice(msg);
      if (err instanceof ApiError && err.code === "GATE_NOT_PASSED" && allowOverrideChain) {
        // 后端说得很清楚："闸门判 REJECT，草稿在库里但没置为定稿版本"。
        // 用它的 details 补上前端缺的快照，然后直接进入放行流程。
        const details = (err.details ?? {}) as ChapterGateDetail;
        setGateDetail((prev) => ({ ...(prev ?? {}), ...details }));
        // 不在这里清 busy：放行对话框是阻塞的，清掉会让按钮在串联过程中重新可点。
        await handleOverrideThenCommit();
        return;
      }
    } finally {
      setExecBusy(null);
    }
  }

  async function handleFinalize() {
    if (!workingState?.session) {
      if (execCtx && !execCtx.is_committed) {
        // 闸门判死的章节走"放行 → 结算"，否则会被后端拒成 GATE_NOT_PASSED
        await (gateBlocked ? handleOverrideThenCommit() : handleCommitRollover());
        return;
      }
      setLocalNotice("当前章节已接入 Director v3.0 推演；如需终稿入库发布，请前往正文与校审台点击「🏆 定稿并入库」。");
      return;
    }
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
              {chapter.status === "finalized" || execCtx?.status === "finalized" || workingState?.session?.status === "finalized" ? (
                <Badge tone="good">正典已定稿</Badge>
              ) : (
                <>
                  {workingState?.session && workingState.session.status === "in_progress" && (
                    <>
                      <span title="当前章节处于草稿沙盒中，生成的状态仅对本章工作区可见">
                        <Badge tone="warn">
                          沙盒草稿 ({workingState.deltas_count} 条变更)
                        </Badge>
                      </span>
                      <button
                        className="primary small"
                        disabled={busy || finalizing}
                        onClick={handleFinalize}
                        title="将本章草稿沙盒内的全部工作状态原子合并提交为不可逆的故事正典"
                      >
                        {finalizing ? <Spinner /> : "定稿并提交正典"}
                      </button>
                    </>
                  )}
                  {execCtx && execCtx.status === "turns_completed" && !execCtx.is_committed && (
                    <button
                      className="primary small"
                      disabled={!!execBusy}
                      onClick={gateBlocked ? handleOverrideThenCommit : () => void handleCommitRollover()}
                      title={
                        gateBlocked
                          ? "闸门未过：先人工放行（需填理由），再推进跨章结算"
                          : "对账本章状态并提交 Canon 快照，推进跨章结算"
                      }
                    >
                      {execBusy === "commit" ? (
                        <Spinner />
                      ) : gateBlocked ? (
                        "🔓 人工放行并跨章"
                      ) : (
                        "跨章对账结算"
                      )}
                    </button>
                  )}
                  {chapter.status !== "finalized" && onOpenManuscript && (
                    <button
                      className="ghost small"
                      onClick={onOpenManuscript}
                      title="前往正文与校审台进行深度润色与入库定稿"
                    >
                      校审台定稿 →
                    </button>
                  )}
                </>
              )}
              {execCtx ? (
                <Badge tone={execCtx.status === "finalized" ? "good" : "accent"}>
                  {execCtx.status === "finalized"
                    ? "推演已封印"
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
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: "16px", background: "var(--bg-soft)", padding: "10px 14px", borderRadius: "8px", border: "1px solid var(--line)" }}>
            <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
              <span style={{ fontWeight: 600, color: "var(--accent)", fontSize: "14px" }}>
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
                disabled={!!execBusy || execCtx.status === "finalized" || chapter.status === "finalized"}
                style={{
                  background:
                    execCtx.status === "finalized" || chapter.status === "finalized"
                      ? "var(--line-soft)"
                      : "linear-gradient(135deg, var(--accent), #a8894f)",
                  border: "none",
                  color: execCtx.status === "finalized" || chapter.status === "finalized" ? "var(--muted)" : "#111",
                  fontWeight: 700,
                }}
              >
                {execBusy === "autopilot" ? (
                  <Spinner label="巡航跑完全章中…" />
                ) : execCtx.status === "finalized" || chapter.status === "finalized" ? (
                  "🔒 本章已定稿入库"
                ) : (
                  "🚀 自动巡航跑完全章 (Autopilot)"
                )}
              </button>
            )}
          </div>

          <div className="v3-execution-container">
              {execLoading && !execCtx && (
                <div style={{ textAlign: "center", padding: "40px 20px", background: "var(--bg-soft)", borderRadius: "8px", border: "1px dashed #c9a96b", marginBottom: "16px" }}>
                  <Spinner
                    label={
                      chapter.status === "finalized"
                        ? "正在加载本章定稿执行视界…"
                        : "正在初始化动态场景回合推演台（构思第 1 回合场景推进方案中）…"
                    }
                  />
                  <p className="muted small" style={{ marginTop: "12px" }}>
                    {chapter.status === "finalized"
                      ? "本章已完成定稿入库，正在载入正典状态快照与完整终稿正文…"
                      : "正在结合本章局面卡、世界快照与契约护栏，由 Director v3.0 实时生成 3 组差异化推进方案，请稍候…"}
                  </p>
                </div>
              )}

              {execError && !execCtx && (
                <div style={{ textAlign: "center", padding: "30px 20px", background: "rgba(217, 124, 109, 0.10)", borderRadius: "8px", border: "1px solid var(--bad)", marginBottom: "16px" }}>
                  <p style={{ color: "var(--bad)", fontWeight: 600, margin: "0 0 12px" }}>⚠️ 加载推演上下文失败：{execError}</p>
                  <button type="button" className="primary small" onClick={loadExecutionContext}>
                    🔄 重试加载推演台
                  </button>
                </div>
              )}

              {/* 引力坐标系与时钟标头 */}
              {execCtx && (
                <div style={{ background: "var(--panel)", border: "1px solid #c9a96b", borderRadius: "8px", padding: "16px", marginBottom: "16px" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", borderBottom: "1px solid var(--line)", paddingBottom: "10px", marginBottom: "10px" }}>
                    <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
                      <span style={{ fontSize: "16px", fontWeight: 700, color: "var(--accent)" }}>
                        🎯 场景 {execCtx.current_turn} / 约 {execCtx.estimated_turns} 场
                      </span>
                      {/* 回合数是软预算：用完不等于本章结束，够字数 + 有钩子才收。 */}
                      {execCtx.exit_state?.can_close && (
                        <Badge tone="good">可以收尾</Badge>
                      )}
                      {execCtx.convergence?.overrun && (
                        <Badge tone="warn">🔥 已超软预算：本场必须收出钩子</Badge>
                      )}
                    </div>
                    <div style={{ display: "flex", gap: "12px", fontSize: "13px" }}>
                      <span className="muted">本回合预算: <b>~{execCtx.turn_budget} 字</b></span>
                      {/* 双口径：target_word_count 是平台口径（含标点），所以进度按平台口径算；
                          读者感知的汉字数单独标出，免得作者按汉字数算进度永远"差一截"。 */}
                      <span className="muted">
                        {execCtx.prose_rendered === false ? (
                          <>
                            已规划: <b>{execCtx.scene_summaries?.length ?? 0} 个场景</b>
                            <span style={{ color: "var(--muted)" }}>
                              （摘要 {execCtx.current_chars} 字，正文待整章渲染）
                            </span>
                          </>
                        ) : (
                          <>
                            已生成: <b>{execCtx.current_chars} / {execCtx.target_word_count} 字</b>
                            {typeof execCtx.current_hanzi === "number" && execCtx.current_hanzi > 0 && (
                              <span style={{ color: "var(--muted)" }}>（读者口径 {execCtx.current_hanzi} 汉字）</span>
                            )}
                          </>
                        )}
                      </span>
                    </div>
                  </div>

                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "12px", fontSize: "13px", marginBottom: "12px" }}>
                    <div style={{ background: "var(--bg-soft)", padding: "8px 12px", borderRadius: "6px" }}>
                      <span style={{ color: "var(--accent)", fontWeight: 600 }}>🎨 自由推演空间：</span>
                      <span style={{ color: "#ccc" }}>{execCtx.freedom_space || "作者与导演临场博弈策略"}</span>
                    </div>
                    <div style={{ background: "var(--bg-soft)", padding: "8px 12px", borderRadius: "6px" }}>
                      <span style={{ color: "var(--warn)", fontWeight: 600 }}>🪝 章末引力钩子：</span>
                      <span style={{ color: "#ccc" }}>{execCtx.exit_hook?.hook_target || "向下一章抛出悬念"}</span>
                    </div>
                  </div>

                  {/* 必须发生的事：本章局面卡里"不写就不成立"的那几条。
                      它们没有先后顺序——作者先碰哪条都合法，所以这里不标「路标 1 / 2 / 3」。 */}
                  {(execCtx.pending_waypoints?.length ?? 0) > 0 ||
                  (execCtx.completed_waypoints?.length ?? 0) > 0 ? (
                    <div style={{ marginTop: "8px" }}>
                      <div className="muted small" style={{ marginBottom: "6px" }}>
                        📌 本章必须发生的事（无先后顺序）：
                      </div>
                      <div style={{ display: "flex", flexWrap: "wrap", gap: "8px" }}>
                        {(execCtx.completed_waypoints ?? []).map((wp, i) => (
                          <span key={`comp-${i}`} style={{ background: "rgba(116, 191, 156, 0.15)", border: "1px solid var(--good)", color: "var(--good)", padding: "4px 8px", borderRadius: "4px", fontSize: "12px" }}>
                            ✅ {wp.objective}
                          </span>
                        ))}
                        {(execCtx.pending_waypoints ?? []).map((wp, i) => (
                          <span key={`pend-${i}`} style={{ background: "rgba(212, 169, 85, 0.15)", border: "1px solid var(--warn)", color: "var(--warn)", padding: "4px 8px", borderRadius: "4px", fontSize: "12px" }}>
                            ○ {wp.objective} {wp.unlocks_timeline_guard ? `(🔓 解锁: ${wp.unlocks_timeline_guard})` : ""}
                          </span>
                        ))}
                      </div>
                    </div>
                  ) : null}
                </div>
              )}

              {/* 章节策略（P2/P3）：先定「这一章怎么论证」，再逐场设计场景。
                  没有策略层时，三个选项只能靠局部爽感取胜，整章方向没人负责。 */}
              {execCtx && execCtx.chapter_strategy && (
                <div style={{ background: "var(--panel)", border: "1px solid var(--accent)", borderRadius: "8px", padding: "14px 16px", marginBottom: "16px" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "10px" }}>
                    <span style={{ fontSize: "14px", fontWeight: 600, color: "var(--accent)" }}>
                      🧭 本章策略
                      {execCtx.strategy_source === "derived" ? (
                        <span style={{ color: "var(--muted)", fontWeight: 400 }}>（蓝图派生，尚未选定）</span>
                      ) : (
                        <span style={{ color: "var(--good)", fontWeight: 400 }}>（已选定）</span>
                      )}
                    </span>
                    <div style={{ display: "flex", gap: "8px" }}>
                      {execCtx.convergence && (
                        <Badge
                          tone={
                            execCtx.convergence.mode === "converge"
                              ? "warn"
                              : execCtx.convergence.mode === "advance"
                                ? "accent"
                                : "good"
                          }
                        >
                          {execCtx.convergence.overrun
                            ? "🔥 回合已超软预算：这一场必须收出钩子"
                            : execCtx.convergence.mode === "converge"
                            ? "🔻 本场是预算内最后一拍：收束并留钩子"
                            : execCtx.convergence.mode === "advance"
                              ? "⚠️ 余量 1 场：至少一个方案要推进锚点"
                              : "余量充足"}
                        </Badge>
                      )}
                      <button
                        type="button"
                        className="ghost small"
                        onClick={handleRefreshStrategies}
                        disabled={!!strategyBusy || execCtx.status === "finalized"}
                        title="重出三组策略：只给目标 / 冲突 / 锚点 / 场景功能位，不含任何情节"
                      >
                        {strategyBusy === "gen" ? <Spinner label="构思中…" /> : "🔄 换 3 组策略"}
                      </button>
                    </div>
                  </div>

                  {/* 待选：先选策略，场景选项才有意义 */}
                  {execCtx.strategy_pending_selection && (execCtx.strategy_options?.length ?? 0) === 0 ? (
                    // 还没生成过三组策略。这里**不自动生成**——打开导演台只是一次读库，
                    // 三组策略要由作者点按钮才跑（一次调用 3~5 分钟）。
                    <div style={{ textAlign: "center", padding: "20px 16px", background: "var(--bg)", borderRadius: "6px", border: "1px dashed var(--line)" }}>
                      <p className="muted" style={{ margin: "0 0 12px", fontSize: "12px", lineHeight: 1.8 }}>
                        本章还没定策略。先让导演台出 3 组「这一章怎么论证」的方案
                        （目标 / 冲突 / 锚点 / 场景功能位，不含任何情节），选定之后再逐场构思场景。
                      </p>
                      <button type="button" className="primary small" onClick={handleRefreshStrategies} disabled={!!strategyBusy}>
                        {strategyBusy === "gen" ? <Spinner label="构思中…" /> : "🧭 生成 3 组章节策略"}
                      </button>
                    </div>
                  ) : execCtx.strategy_pending_selection && (execCtx.strategy_options?.length ?? 0) > 0 ? (
                    <div style={{ display: "grid", gap: "10px" }}>
                      <div className="muted small">
                        选一组策略再开始写。三组比的是「本章怎么论证」，不是「本章演什么」——
                        选定之后场景才逐场按需生成。
                      </div>
                      {(execCtx.strategy_options ?? []).map((s) => (
                        <div
                          key={s.strategy_id}
                          style={{ background: "var(--bg)", border: "1px solid var(--line)", borderRadius: "6px", padding: "12px" }}
                        >
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "6px" }}>
                            <span style={{ fontWeight: 600, color: "var(--accent)" }}>
                              {s.strategy_id}「{s.title || s.chapter_goal}」
                            </span>
                            <button
                              type="button"
                              className="ghost small"
                              onClick={() => handleSelectStrategy(s.strategy_id)}
                              disabled={!!strategyBusy}
                            >
                              {strategyBusy === s.strategy_id ? <Spinner label="应用中…" /> : "选定这组"}
                            </button>
                          </div>
                          <div style={{ fontSize: "12px", color: "var(--text)", lineHeight: 1.8 }}>
                            <div>🎯 目标：{s.chapter_goal}</div>
                            <div>⚔️ 冲突：{s.central_conflict}</div>
                            <div>
                              🎬 {s.scene_budget} 场：
                              {(s.slot_plan ?? s.scene_slots).map((slot) => (
                                <span key={slot.index} style={{ marginLeft: "6px", color: "var(--accent)" }}>
                                  {slot.index}.{slot.label ?? slot.kind}
                                </span>
                              ))}
                            </div>
                            {s.divergence && <div style={{ color: "var(--muted)" }}>↳ {s.divergence}</div>}
                            {s.risk && <div style={{ color: "var(--warn)" }}>⚠️ {s.risk}</div>}
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <div style={{ fontSize: "12px", color: "var(--text)", lineHeight: 1.8 }}>
                      <div>
                        🎯 目标：<b>{execCtx.chapter_strategy.chapter_goal}</b>
                      </div>
                      <div>⚔️ 冲突：{execCtx.chapter_strategy.central_conflict}</div>
                      <div>
                        🎬 场景功能位（
                        {execCtx.convergence
                          ? `第 ${execCtx.convergence.next_scene} / ${execCtx.convergence.scene_budget} 场`
                          : `${execCtx.chapter_strategy.scene_budget} 场`}
                        ）：
                        {(execCtx.chapter_strategy.slot_plan ?? execCtx.chapter_strategy.scene_slots).map((slot) => {
                          const active = execCtx.convergence?.next_scene === slot.index;
                          return (
                            <span
                              key={slot.index}
                              title={slot.function}
                              style={{
                                marginLeft: "6px",
                                padding: "1px 6px",
                                borderRadius: "4px",
                                border: `1px solid ${active ? "var(--accent)" : "var(--line)"}`,
                                color: active ? "var(--accent)" : "var(--muted)",
                              }}
                            >
                              {slot.index}.{slot.label ?? slot.kind}
                            </span>
                          );
                        })}
                      </div>
                      {/* 锚点窗口：窗口过了没落地，就只能改走替代项或转成章末压力 */}
                      {(execCtx.anchor_states?.length ?? 0) > 0 && (
                        <div style={{ marginTop: "6px" }}>
                          ⚓ 锚点窗口：
                          {execCtx.anchor_states!.map((a) => {
                            const tone =
                              a.status === "fulfilled"
                                ? "var(--good)"
                                : a.status === "due"
                                  ? "var(--warn)"
                                  : a.status === "missed"
                                    ? "var(--bad)"
                                    : "var(--muted)";
                            const label =
                              a.status === "fulfilled"
                                ? "已落地"
                                : a.status === "due"
                                  ? "本场可落地"
                                  : a.status === "missed"
                                    ? "窗口已过"
                                    : "未到窗口";
                            return (
                              <span key={a.anchor_id} style={{ marginLeft: "8px", color: tone }}>
                                {a.anchor_id} 第{a.window[0]}~{a.window[1]}场（{label}）
                              </span>
                            );
                          })}
                        </div>
                      )}
                      {execCtx.anchor_closure && !execCtx.anchor_closure.all_must_hit_landed && (
                        <div style={{ marginTop: "6px", color: "var(--warn)" }}>
                          🪝 没拿到（转成章末压力）：
                          {execCtx.anchor_closure.carried_to_hook
                            .map((x) => x.label || x.anchor_id)
                            .join("；")}
                        </div>
                      )}
                      {/* 收尾判定：这一章什么时候可以收，不只看走了几场 */}
                      {execCtx.exit_state && (
                        <div
                          style={{
                            marginTop: "6px",
                            color: execCtx.exit_state.can_close ? "var(--good)" : "var(--muted)",
                          }}
                          title={execCtx.exit_state.hook_reasons.join("；")}
                        >
                          📐 字数 {execCtx.exit_state.current_chars} /
                          {" "}
                          {execCtx.exit_state.word_window.min}~{execCtx.exit_state.word_window.max}
                          {" · "}
                          {execCtx.exit_state.can_close
                            ? "可以把这一章收在这里"
                            : execCtx.exit_state.reason}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )}

              {/* 针对性提示：409 的具体原因（哪一拍重复了 / 版本已过期） */}
              {execHint && (
                <div style={{ background: "#241d10", border: "1px solid var(--warn)", borderRadius: "8px", padding: "12px 16px", marginBottom: "16px", display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: "12px" }}>
                  <div style={{ fontSize: "13px", color: "var(--accent)", lineHeight: 1.7 }}>{execHint}</div>
                  <button type="button" className="ghost small" onClick={() => setExecHint(null)}>
                    知道了
                  </button>
                </div>
              )}

              {/* 当前舞台：三个方案是在这一关里挑路，不是在往同一个结局上赶 */}
              {execCtx?.sandbox && <SandboxCard sandbox={execCtx.sandbox} />}

              {/* 演出卡缺口：本章上场的角色缺外貌/声线时，正文里的写手会自己现编，
                  下一章就对不上。只提示、不阻断——补全走圣经那边的手动入口。 */}
              {execCtx && (execCtx.performance_gaps?.length ?? 0) > 0 && (
                <div style={{ background: "var(--panel)", border: "1px solid var(--warn)", borderRadius: "8px", padding: "12px 16px", marginBottom: "16px" }}>
                  <div style={{ fontSize: "14px", fontWeight: 600, color: "var(--warn)", marginBottom: "6px" }}>
                    🎭 本章上场角色的演出卡还缺
                  </div>
                  <div style={{ fontSize: "12px", color: "var(--text)", lineHeight: 1.8 }}>
                    {execCtx.performance_gaps!.map((g) => (
                      <div key={`${g.module}:${g.entity_id}`}>
                        {g.name || g.entity_id}：{g.missing.join("、")}
                      </div>
                    ))}
                    <div style={{ color: "var(--muted)", marginTop: "4px" }}>
                      缺这些也能写，但正文会临场现编外观与口吻，后面几章容易对不上。可先到「故事圣经」补齐。
                    </div>
                  </div>
                </div>
              )}

              {/* 压力包（L1）：本章的对抗者 / 手段 / 代价 / 倒计时 / 已打过的牌 */}
              {execCtx && (
                <PressurePackCard
                  pressure={execCtx.pressure}
                  busy={execBusy === "pressure"}
                  exhaustedFlag={!!execCtx.gate_detail?.pressure_exhausted}
                  onRegenerate={handleRegeneratePressure}
                />
              )}

              {/* 本章节拍账本：让作者一眼看到"已经演过什么"，也是判重的依据 */}
              {execCtx && execCtx.beats && execCtx.beats.length > 0 && (
                <div style={{ background: "var(--panel)", border: "1px solid var(--line)", borderRadius: "8px", padding: "14px 16px", marginBottom: "16px" }}>
                  <div style={{ fontSize: "14px", fontWeight: 600, color: "var(--accent)", marginBottom: "8px" }}>
                    🧭 本章已演过的拍（{execCtx.beats.length}）
                  </div>
                  <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
                    {execCtx.beats.map((b) => (
                      // 两行卡片而不是五列平铺：动作和结果都是整句中文，平铺时
                      // 五列会互相挤到看不清（结果一度是 300 字的整段摘要）。
                      <div
                        key={`beat-${b.turn_no}`}
                        style={{
                          display: "grid",
                          gridTemplateColumns: "56px minmax(0, 1fr)",
                          gap: "10px",
                          padding: "8px 10px",
                          background: "var(--bg)",
                          border: "1px solid var(--line)",
                          borderRadius: "6px",
                          fontSize: "12px",
                          lineHeight: 1.75,
                        }}
                      >
                        <div style={{ textAlign: "center", borderRight: "1px solid var(--line)", paddingRight: "8px" }}>
                          <div style={{ color: "var(--accent)", fontWeight: 700 }}>T{b.turn_no}</div>
                          <div
                            title={b.actor}
                            style={{
                              color: "var(--muted)",
                              overflow: "hidden",
                              textOverflow: "ellipsis",
                              whiteSpace: "nowrap",
                            }}
                          >
                            {b.actor || "—"}
                          </div>
                        </div>
                        <div style={{ minWidth: 0, color: "var(--text)" }}>
                          <div style={{ color: "var(--text)" }}>{b.action || "（未标注）"}</div>
                          <div style={{ color: "var(--muted)" }}>↳ 结果：{b.result || "（未记录）"}</div>
                          <div style={{ color: "var(--warn)" }}>↳ 代价：{b.cost || "无"}</div>
                        </div>
                      </div>
                    ))}
                  </div>
                  <div className="muted small" style={{ marginTop: "8px" }}>
                    这些拍已经发生过了，后续回合不得重演——重复的拍会在渲染前被拦下。
                  </div>
                </div>
              )}

              {/* needs_human：闸门两轮不过，停在这里等作者决策 */}
              {execCtx && execCtx.status === "needs_human" && (
                <div style={{ background: "rgba(217, 124, 109, 0.10)", border: "1px solid var(--bad)", borderRadius: "8px", padding: "16px", marginBottom: "16px" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "10px" }}>
                    <div>
                      <h3 style={{ margin: 0, color: "var(--bad)", fontSize: "15px" }}>
                        🛑 本章质量闸门未通过，需要你来定夺
                      </h3>
                      <p className="muted small" style={{ margin: "4px 0 0" }}>
                        自动重试已到上限。要么按下面的缺项重出该层，要么留下理由人工放行。
                      </p>
                    </div>
                    <button
                      type="button"
                      className="ghost"
                      onClick={() => void handleOverrideGate()}
                      disabled={!!execBusy}
                      style={{ borderColor: "var(--bad)", color: "var(--bad)" }}
                    >
                      {execBusy === "override" ? <Spinner label="放行中…" /> : "🔓 人工放行（需填理由）"}
                    </button>
                  </div>
                  {execCtx.gate_detail?.override && (
                    <div className="muted small" style={{ color: "var(--good)" }}>
                      ✅ 已人工放行：{String(execCtx.gate_detail.override.reason ?? "")}
                    </div>
                  )}
                </div>
              )}

              {/* 闸门缺项清单：来自 409 details 或视图 gate_detail */}
              {failedChecks.length > 0 && (
                <div style={{ background: "rgba(217, 124, 109, 0.10)", border: "1px solid var(--bad)", borderRadius: "8px", padding: "16px", marginBottom: "16px" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "10px" }}>
                    <h3 style={{ margin: 0, color: "var(--bad)", fontSize: "15px" }}>
                      🚧 未通过的检查项（{failedChecks.length}）
                    </h3>
                    {gateDetail?.route && (
                      <Badge tone="warn">该重出：{ROUTE_LABEL[gateDetail.route] ?? gateDetail.route}</Badge>
                    )}
                  </div>
                  <ul style={{ margin: 0, paddingLeft: "20px", lineHeight: 1.9, fontSize: "13px" }}>
                    {failedChecks.map((check, idx) => (
                      <li key={`${check.check_id}-${idx}`} style={{ color: "var(--bad)" }}>
                        <b>{check.check_id}</b> —{" "}
                        {CHECK_LABEL[check.check_id] ?? check.question ?? "见审查报告"}
                        {check.evidence && (
                          <div style={{ color: "var(--bad)", opacity: 0.85, fontSize: "12px", marginTop: 2 }}>
                            证据：{check.evidence}
                          </div>
                        )}
                        {check.fix && (
                          <div style={{ color: "var(--accent)", fontSize: "12px", marginTop: 2 }}>
                            怎么改：{check.fix}
                          </div>
                        )}
                      </li>
                    ))}
                  </ul>
                  {(gateDetail?.must_add?.length ?? 0) > 0 && (
                    <div style={{ marginTop: "10px", fontSize: "13px", color: "var(--accent)" }}>
                      <b>必须补上的内容：</b>
                      <ul style={{ margin: "4px 0 0", paddingLeft: "20px", lineHeight: 1.8 }}>
                        {gateDetail!.must_add!.map((m, i) => (
                          <li key={i}>{textOf(m)}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {gateDetail?.route && ROUTE_HINT[gateDetail.route] && (
                    <div className="muted small" style={{ marginTop: "10px" }}>
                      {ROUTE_HINT[gateDetail.route]}
                    </div>
                  )}
                </div>
              )}

              {execCtx && execCtx.turn_history && execCtx.turn_history.length > 0 && (
                <div style={{ display: "flex", flexDirection: "column", gap: "16px", marginBottom: "20px" }}>
                  <div style={{ fontSize: "14px", fontWeight: 600, color: "var(--accent)" }}>
                    📖 本章已生成场景流 ({execCtx.turn_history.length} 个回合)
                  </div>
                  {execCtx.turn_history.map((th) => (
                    <div key={th.turn_no} style={{ background: "var(--panel)", border: "1px solid var(--line)", borderRadius: "8px", padding: "16px" }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", borderBottom: "1px solid var(--line-soft)", paddingBottom: "8px", marginBottom: "12px" }}>
                        <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                          <Badge tone="accent">第 {th.turn_no} 回合</Badge>
                          <b style={{ fontSize: "15px", color: "var(--accent)" }}>{th.selected_option?.title || `回合 ${th.turn_no}`}</b>
                          <span className="muted small">📍 {th.selected_option?.scene_location || "现场"}</span>
                        </div>
                        <span className="muted small">{th.word_count} 字</span>
                      </div>
                      {/* Canon 事实记录：只有在它和下面的正文**不是同一段话**时才单独显示。
                          摘要先行模式下两者是同一个字符串，印两遍纯属噪声。 */}
                      {th.timeline_summary && !sameText(th.timeline_summary, th.scene_text) && (
                        <div style={{ background: "rgba(201, 169, 107, 0.1)", borderLeft: "3px solid #c9a96b", padding: "6px 10px", fontSize: "12px", color: "#ddd", marginBottom: "12px" }}>
                          📖 <b>Canon 事实记录：</b> {th.timeline_summary}
                        </div>
                      )}
                      <div style={{ lineHeight: 1.8, fontSize: "14px", color: "var(--text)", whiteSpace: "pre-wrap" }}>
                        {th.scene_text}
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {/* 质量闸门报告与终审区 (Quality Gate & Reviewer v3.0) */}
              {execCtx && (execCtx.status === "turns_completed" || execCtx.status === "finalized" || execCtx.status === "needs_human" || execCtx.review_result) && (
                <div style={{ background: "var(--bg-soft)", border: "1px solid var(--accent)", borderRadius: "8px", padding: "18px", marginBottom: "20px" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "14px" }}>
                    <div>
                      <h3 style={{ margin: 0, color: "var(--accent)" }}>🏆 全章质量闸门报告 (Reviewer v3.0 & ChapterEditor)</h3>
                      <p className="muted small" style={{ margin: "4px 0 0" }}>
                        9 项「是 / 否」二值清单 + 可验证原文证据。不看 0~10 分——分数会漂，证据不会。
                      </p>
                    </div>
                    {execCtx.review_result ? (
                      <Badge tone={execCtx.review_result.overall_pass ? "good" : "bad"}>
                        {execCtx.review_result.overall_pass
                          ? "✅ 终审合格通过"
                          : `⚠️ ${execCtx.review_result.verdict}（${execCtx.review_result.checks?.filter((c) => !c.passed).length ?? 0} 项未过）`}
                      </Badge>
                    ) : (
                      <button className="primary" onClick={handleFinalizeGate} disabled={!!execBusy}>
                        {execBusy === "gate" ? <Spinner label="终审评估中…" /> : "🔍 立即触发终审质检"}
                      </button>
                    )}
                  </div>

                  {/* AI 一键精修：作者手动触发，**不看 route**。
                      自动闭环在 blueprint/director 层会直接退回上游，但作者点这里的
                      意思是"先让 AI 在现有正文里把问题都补掉"，补不出来再回上游。 */}
                  {refineTargets.length > 0 && (
                    <div
                      style={{
                        background: "#1b1a14",
                        border: "1px solid var(--accent)",
                        borderRadius: "6px",
                        padding: "12px 14px",
                        marginBottom: "14px",
                      }}
                    >
                      <div
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          gap: "12px",
                          flexWrap: "wrap",
                        }}
                      >
                        <div style={{ minWidth: 0 }}>
                          <b style={{ color: "var(--accent)", fontSize: "14px" }}>✨ AI 一键精修</b>
                          <div className="muted small" style={{ marginTop: "2px", lineHeight: 1.65 }}>
                            把下面 {refineTargets.length} 项未过问题一次性交给编辑：
                            先补缺的戏 → 把字数补到目标区间（±10%）→ 再改说明 → 最后删水。
                            完成后自动复检，并输出精修后的完整文章。
                          </div>
                        </div>
                        <button
                          className="primary"
                          onClick={handleAIRefine}
                          disabled={!!execBusy}
                          style={{ whiteSpace: "nowrap" }}
                        >
                          {execBusy === "refine" ? (
                            <Spinner label="精修并复检中…" />
                          ) : (
                            `✨ 一键精修全部 ${refineTargets.length} 项`
                          )}
                        </button>
                      </div>
                      {gateDetail?.route && gateDetail.route !== "editor" && (
                        <div className="muted small" style={{ marginTop: "8px", color: "var(--warn)" }}>
                          病灶在{ROUTE_LABEL[gateDetail.route] ?? gateDetail.route}：AI 会在正文里尽力补写，
                          但结构层缺的戏若补不出来，仍应按上面的路由回上游重出。
                        </div>
                      )}
                      {refineError && (
                        <div style={{ marginTop: "8px", fontSize: "12px", color: "var(--bad)", lineHeight: 1.6 }}>
                          ⚠️ {refineError}
                        </div>
                      )}
                    </div>
                  )}

                  {/* 本轮精修的结果摘要：改没改、过没过、还差哪几条 */}
                  {execCtx.refine_result && (() => {
                    const r = execCtx.refine_result!;
                    const ok = r.verdict_after === "PASS";
                    const broken = r.verdict_after === "REVIEW_FAILED";
                    const tone = !r.changed
                      ? "var(--warn)"
                      : ok
                        ? "var(--good)"
                        : broken
                          ? "var(--warn)"
                          : "var(--warn)";
                    return (
                      <div
                        style={{
                          background: "var(--panel)",
                          border: `1px solid ${tone}`,
                          borderRadius: "6px",
                          padding: "10px 12px",
                          marginBottom: "14px",
                          fontSize: "13px",
                        }}
                      >
                        <div
                          style={{
                            display: "flex",
                            justifyContent: "space-between",
                            gap: "10px",
                            flexWrap: "wrap",
                          }}
                        >
                          <b style={{ color: tone }}>
                            {r.guard
                              ? `🛡 AI 精修第 ${r.round} 轮：被护栏拦下`
                              : r.changed
                                ? `✨ AI 精修第 ${r.round} 轮完成`
                                : `✨ AI 精修第 ${r.round} 轮：没有产出改动`}
                          </b>
                          <span className="muted small">
                            字数 {r.before_words} → {r.after_words} · 复检 {r.verdict_after}
                            {r.cold_verdict ? ` · 冷读者 ${r.cold_verdict}` : ""}
                          </span>
                        </div>
                        <div style={{ color: "var(--text)", marginTop: "6px", lineHeight: 1.7 }}>
                          {r.note}
                        </div>
                        {r.targeted_checks.length > 0 && (
                          <div className="muted small" style={{ marginTop: "4px" }}>
                            本轮修：{r.targeted_checks.join("、")}
                            {r.remaining_checks.length > 0
                              ? ` · 仍未过：${r.remaining_checks.join("、")}`
                              : ""}
                          </div>
                        )}

                        {/* 走的是定点改写还是兜底全文重写——这决定了"病灶外有没有被动过"。
                            定点模式下，锚点之外的文字在代码里根本没被送去生成。 */}
                        {r.mode === "edits" && r.changed && (
                          <div className="muted small" style={{ marginTop: "4px" }}>
                            🎯 定点改写：应用 {r.edits_applied?.length ?? 0} 处
                            {(r.edits_skipped?.length ?? 0) > 0
                              ? `，丢弃 ${r.edits_skipped!.length} 处（锚点在正文里找不到）`
                              : ""}
                            {(r.edits_applied?.length ?? 0) > 0 && (
                              <span style={{ color: "var(--muted)" }}>
                                {" "}
                                ·{" "}
                                {r.edits_applied!
                                  .slice(0, 6)
                                  .map((e) => `${e.check_id || "?"}/${e.op}`)
                                  .join("，")}
                              </span>
                            )}
                          </div>
                        )}
                        {r.mode === "whole_text" && r.changed && (
                          <div className="small" style={{ marginTop: "4px", color: "var(--warn)" }}>
                            📝 兜底全文重写
                            {(r.off_target?.length ?? 0) > 0
                              ? ` · 检测到 ${r.off_target!.length} 处病灶外改动（见下）`
                              : " · 未检测到病灶外改动"}
                          </div>
                        )}
                        {(r.off_target?.length ?? 0) > 0 && (
                          <details style={{ marginTop: "6px" }}>
                            <summary
                              className="small"
                              style={{ cursor: "pointer", color: "var(--warn)" }}
                            >
                              查看被改到、但没有任何检查项指向的句子
                            </summary>
                            <ul
                              className="small"
                              style={{ margin: "6px 0 0", paddingLeft: "18px", color: "var(--muted)" }}
                            >
                              {r.off_target!.map((s, i) => (
                                <li key={i} style={{ marginBottom: "2px" }}>
                                  {s}
                                </li>
                              ))}
                            </ul>
                          </details>
                        )}
                      </div>
                    );
                  })()}

                  {execCtx.review_result && (
                    <>
                      {/* 9 项二值清单：未过的项必须带证据与修改指令 */}
                      {execCtx.review_result.checks?.length > 0 && (
                        <div style={{ display: "flex", flexDirection: "column", gap: "6px", marginBottom: "14px" }}>
                          {execCtx.review_result.checks.map((c) => (
                            <div
                              key={c.check_id}
                              style={{
                                background: c.passed ? "rgba(116, 191, 156, 0.10)" : "rgba(217, 124, 109, 0.10)",
                                border: `1px solid ${c.passed ? "var(--good)" : "var(--bad)"}`,
                                borderRadius: "6px",
                                padding: "8px 12px",
                                fontSize: "13px",
                              }}
                            >
                              <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                                <span style={{ color: c.passed ? "var(--good)" : "var(--bad)", fontWeight: 700 }}>
                                  {c.passed ? "✓" : "✗"}
                                </span>
                                <b style={{ color: "var(--text)" }}>{c.check_id}</b>
                                <span className="muted small">
                                  {CHECK_LABEL[c.check_id] ?? c.question ?? ""}
                                </span>
                              </div>
                              {!c.passed && c.evidence && (
                                <div style={{ marginTop: "4px", fontSize: "12px", color: "var(--bad)" }}>
                                  证据：{c.evidence}
                                </div>
                              )}
                              {!c.passed && c.fix && (
                                <div style={{ marginTop: "2px", fontSize: "12px", color: "var(--accent)" }}>
                                  怎么改：{c.fix}
                                </div>
                              )}
                            </div>
                          ))}
                        </div>
                      )}

                      {/* 分数只作趋势参考，可能为 null */}
                      {execCtx.review_result.scores && (
                        <div style={{ display: "grid", gridTemplateColumns: "repeat(3, 1fr)", gap: "10px", marginBottom: "14px" }}>
                          {([
                            ["钩子与悬念", execCtx.review_result.scores.hook_and_cliffhanger],
                            ["基调与情绪", execCtx.review_result.scores.tone_and_emotion_fit],
                            ["节奏与去水", execCtx.review_result.scores.pacing_and_anti_water],
                            ["爽点与张力", execCtx.review_result.scores.payoff_and_tension],
                            ["人物语言与防OOC", execCtx.review_result.scores.character_voice_and_ooc],
                            ["POV视角一致性", execCtx.review_result.scores.pov_consistency],
                          ] as [string, number][]).map(([label, value]) => (
                            <div key={label} style={{ background: "#1c202a", padding: "10px", borderRadius: "6px" }}>
                              <div className="muted small">{label}（仅参考）</div>
                              <b style={{ fontSize: "18px", color: value >= 7 ? "var(--good)" : "var(--bad)" }}>
                                {value} <span style={{ fontSize: "12px", color: "#888" }}>/ 10</span>
                              </b>
                            </div>
                          ))}
                        </div>
                      )}

                      {/* 定向精修的必补 / 必改 / 必删清单 */}
                      {execCtx.review_result.rewrite_brief && (
                        <div style={{ display: "grid", gap: "8px", marginBottom: "10px" }}>
                          {([
                            ["must_add", "必须补上", "var(--good)"],
                            ["must_change", "必须改写", "var(--warn)"],
                            ["must_cut", "必须删掉", "var(--bad)"],
                          ] as [string, string, string][]).map(([key, label, color]) => {
                            const items = (execCtx.review_result?.rewrite_brief as Record<string, string[] | undefined>)?.[key];
                            if (!items || items.length === 0) return null;
                            return (
                              <div key={key} style={{ background: "var(--panel)", borderLeft: `3px solid ${color}`, padding: "8px 12px", borderRadius: "4px", fontSize: "12px" }}>
                                <b style={{ color }}>{label}：</b>
                                <ul style={{ margin: "4px 0 0", paddingLeft: "18px", color: "var(--text)", lineHeight: 1.7 }}>
                                  {items.map((item, i) => (
                                    <li key={i}>{textOf(item)}</li>
                                  ))}
                                </ul>
                              </div>
                            );
                          })}
                        </div>
                      )}

                      {execCtx.editor_result && (
                        <div style={{ background: "rgba(201, 169, 107, 0.1)", border: "1px solid var(--accent)", padding: "8px 12px", borderRadius: "6px", marginBottom: "10px" }}>
                          <b style={{ color: "var(--accent)" }}>🛠️ ChapterEditor 定向精修闭环生效：</b>
                          <span className="muted small" style={{ marginLeft: "8px" }}>已针对病灶完成外科手术式改写 ({execCtx.editor_result.word_count} 字)</span>
                        </div>
                      )}

                      {/* 精修后的完整文章：就是复检用的那一份文本，不另存副本 */}
                      {execCtx.refine_result?.changed && execCtx.full_prose && (
                        <div
                          style={{
                            background: "var(--bg)",
                            border: "1px solid var(--line)",
                            borderRadius: "6px",
                            padding: "10px 12px",
                            marginBottom: "12px",
                          }}
                        >
                          <div
                            style={{
                              display: "flex",
                              justifyContent: "space-between",
                              alignItems: "center",
                              gap: "10px",
                              marginBottom: "8px",
                            }}
                          >
                            <b style={{ color: "var(--accent)", fontSize: "13px" }}>
                              📄 精修后的完整文章（{execCtx.current_chars} 字）
                            </b>
                            <button
                              type="button"
                              className="ghost small"
                              onClick={handleCopyRefined}
                            >
                              📋 复制全文
                            </button>
                          </div>
                          <div
                            style={{
                              maxHeight: "380px",
                              overflowY: "auto",
                              whiteSpace: "pre-wrap",
                              lineHeight: 1.9,
                              fontSize: "14px",
                              color: "var(--text)",
                              background: "#0c0f14",
                              borderRadius: "4px",
                              padding: "12px",
                            }}
                          >
                            {execCtx.full_prose}
                          </div>
                          <div className="muted small" style={{ marginTop: "6px" }}>
                            这是复检用的同一份文本。需要逐段比对时，可去「正文校审」看版本历史。
                          </div>
                        </div>
                      )}

                      <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: "8px", marginTop: "12px" }}>
                        {/* 闸门判死时先把话说清楚，而不是让作者点一次空转 */}
                        {gateBlocked && !commitError && (
                          <div
                            className="muted small"
                            style={{ fontSize: "12px", textAlign: "right", maxWidth: "620px", color: "var(--accent)", lineHeight: 1.6 }}
                          >
                            ⚠️ 质量闸门判 {String(gateDetail?.verdict ?? "未通过")}
                            {failedChecks.length > 0 ? `（${failedChecks.length} 项未过）` : ""}：
                            草稿已保存但未置为定稿版本，直接跨章结算会被拒绝。
                            点右侧按钮会先让你填放行理由；也可以先点「AI 一键精修」把问题改掉。
                          </div>
                        )}
                        {commitError && (
                          <div style={{ fontSize: "12px", textAlign: "right", maxWidth: "620px", color: "var(--bad)", lineHeight: 1.6 }}>
                            {commitError}
                          </div>
                        )}
                        <div style={{ display: "flex", justifyContent: "flex-end", gap: "10px" }}>
                          {!execCtx.is_committed && (
                            <button
                              className="primary"
                              onClick={gateBlocked ? handleOverrideThenCommit : () => handleCommitRollover()}
                              disabled={!!execBusy}
                              title={
                                gateBlocked
                                  ? "闸门未过：先人工放行（需填理由），再推进跨章结算"
                                  : "对账本章状态并提交 Canon 快照，推进跨章结算"
                              }
                              style={
                                gateBlocked
                                  ? { background: "rgba(217, 124, 109, 0.22)", borderColor: "var(--bad)" }
                                  : { background: "var(--good)", borderColor: "var(--good)" }
                              }
                            >
                              {execBusy === "commit" ? (
                                <Spinner label="对账提交中…" />
                              ) : execBusy === "override" ? (
                                <Spinner label="放行中…" />
                              ) : gateBlocked ? (
                                "🔓 人工放行并跨章结算"
                              ) : (
                                "🔒 确认定稿并跨章结算 (Commit & Rollover)"
                              )}
                            </button>
                          )}
                          <button className="ghost" onClick={onOpenManuscript}>
                            前往正文校审与导出 →
                          </button>
                        </div>
                      </div>
                    </>
                  )}
                </div>
              )}

              {/* 终稿状态对账与跨章提交结果报告 (ChapterStateCommitter) */}
              {execCtx && (execCtx.status === "finalized" || execCtx.reconciliation_result) && (
                <div style={{ background: "#151922", border: "1px solid var(--good)", borderRadius: "8px", padding: "18px", marginBottom: "20px" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "12px", borderBottom: "1px solid var(--line-soft)", paddingBottom: "10px" }}>
                    <div>
                      <h3 style={{ margin: 0, color: "var(--good)", display: "flex", alignItems: "center", gap: "8px" }}>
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
                      <button
                        className="primary"
                        onClick={gateBlocked ? handleOverrideThenCommit : () => void handleCommitRollover()}
                        disabled={!!execBusy}
                      >
                        {execBusy === "commit" ? <Spinner label="对账提交中…" /> : "🚀 立即执行终稿对账"}
                      </button>
                    )}
                  </div>

                  {execCtx.reconciliation_result && (
                    <div style={{ display: "grid", gap: "12px" }}>
                      {/* 1. 终稿客观事实摘要 & 物理衔接锚点 */}
                      <div style={{ background: "var(--panel-2)", padding: "12px", borderRadius: "6px", border: "1px solid var(--line-soft)" }}>
                        <div style={{ fontSize: "13px", fontWeight: 600, color: "var(--accent)", marginBottom: "4px" }}>
                          📖 本章客观正典摘要（Canon Summary · 存入长期记忆库）：
                        </div>
                        <div style={{ fontSize: "13px", color: "var(--text)", lineHeight: 1.6 }}>
                          {execCtx.reconciliation_result.chapter_canon_summary}
                        </div>
                        <div style={{ marginTop: "8px", fontSize: "12px", color: "var(--muted)" }}>
                          <span style={{ color: "var(--warn)", fontWeight: 600 }}>⚓ 下一章衔接物理画面锚点：</span>
                          <span style={{ color: "var(--text)", marginLeft: "4px" }}>{execCtx.reconciliation_result.chapter_ending_physical_anchor}</span>
                        </div>
                        <div style={{ marginTop: "4px", fontSize: "12px", color: "var(--muted)" }}>
                          <span style={{ color: "var(--good)", fontWeight: 600 }}>📍 终稿落脚场景：</span>
                          <span style={{ color: "var(--text)", marginLeft: "4px" }}>{execCtx.reconciliation_result.confirmed_final_location_name}</span>
                        </div>
                      </div>

                      {/* 2. 角色终局状态与伤势结算 */}
                      {execCtx.reconciliation_result.character_reconciliations?.length > 0 && (
                        <div style={{ background: "var(--panel-2)", padding: "12px", borderRadius: "6px", border: "1px solid var(--line-soft)" }}>
                          <div style={{ fontSize: "13px", fontWeight: 600, color: "var(--accent)", marginBottom: "8px" }}>
                            👥 角色终局状态与伤势核算：
                          </div>
                          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", gap: "8px" }}>
                            {execCtx.reconciliation_result.character_reconciliations.map((cr) => (
                              <div key={cr.character_id} style={{ background: "#11161f", padding: "8px 10px", borderRadius: "4px", fontSize: "12px" }}>
                                <div style={{ display: "flex", justifyContent: "space-between", marginBottom: "4px" }}>
                                  <b style={{ color: "var(--text)" }}>{cr.character_id}</b>
                                  <Badge tone={cr.actual_end_status === "alive" ? "good" : "bad"}>{cr.actual_end_status}</Badge>
                                </div>
                                <div style={{ color: "var(--muted)" }}>身体: <span style={{ color: "var(--text)" }}>{cr.actual_physical_condition || "健康平稳"}</span></div>
                                <div style={{ color: "var(--muted)" }}>情绪: <span style={{ color: "var(--text)" }}>{cr.actual_emotional_state}</span></div>
                              </div>
                            ))}
                          </div>
                        </div>
                      )}

                      {/* 3. 即兴物资与认知事实变化 */}
                      {((execCtx.reconciliation_result.emergent_inventory_changes?.length ?? 0) > 0 ||
                        (execCtx.reconciliation_result.emergent_knowledge_gains?.length ?? 0) > 0) && (
                        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "12px" }}>
                          <div style={{ background: "var(--panel-2)", padding: "10px", borderRadius: "6px" }}>
                            <div style={{ fontSize: "12px", fontWeight: 600, color: "var(--accent)", marginBottom: "6px" }}>
                              🎒 正文即兴物资变化：
                            </div>
                            {execCtx.reconciliation_result.emergent_inventory_changes?.length ? (
                              <ul style={{ margin: 0, paddingLeft: "16px", fontSize: "12px" }}>
                                {execCtx.reconciliation_result.emergent_inventory_changes.map((item, i) => (
                                  <li key={i} style={{ color: "var(--text)" }}>
                                    [{item.action === "gain" ? "获得" : "消耗/失去"}] {item.owner_character_id}: {item.item_name}
                                  </li>
                                ))}
                              </ul>
                            ) : (
                              <div className="muted small">无预期外物资变化</div>
                            )}
                          </div>

                          <div style={{ background: "var(--panel-2)", padding: "10px", borderRadius: "6px" }}>
                            <div style={{ fontSize: "12px", fontWeight: 600, color: "var(--accent)", marginBottom: "6px" }}>
                              🧠 正文即兴认知事实获取：
                            </div>
                            {execCtx.reconciliation_result.emergent_knowledge_gains?.length ? (
                              <ul style={{ margin: 0, paddingLeft: "16px", fontSize: "12px" }}>
                                {execCtx.reconciliation_result.emergent_knowledge_gains.map((kg, i) => (
                                  <li key={i} style={{ color: "var(--text)" }}>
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
                        <div style={{ background: "rgba(201, 169, 107, 0.1)", border: "1px solid rgba(201, 169, 107, 0.400)", padding: "10px", borderRadius: "6px", fontSize: "12px" }}>
                          <b style={{ color: "var(--accent)" }}>✨ 正文新诞生具名实体（已生成回流凭证）：</b>
                          <div style={{ display: "flex", flexWrap: "wrap", gap: "8px", marginTop: "6px" }}>
                            {execCtx.reconciliation_result.emergent_named_entities.map((ent, i) => (
                              <span key={i} style={{ background: "var(--panel-2)", padding: "4px 8px", borderRadius: "4px", border: "1px solid rgba(201, 169, 107, 0.267)", color: "var(--accent)" }}>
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
                    <h4 style={{ margin: 0, color: "var(--accent)" }}>
                      🎯 第 {execCtx.current_turn} 回合场景推进方案 (3选1)
                    </h4>
                    <button
                      className="ghost small"
                      onClick={handleRefreshOptions}
                      disabled={!!execBusy || !!execCtx.strategy_pending_selection}
                      title={
                        execCtx.strategy_pending_selection
                          ? "先定策略：三个方案要论证的东西还没确定，现在构思只能靠局部爽感取胜"
                          : "重新构思本回合的三个方案"
                      }
                    >
                      {execBusy === "options" ? <Spinner label="刷新中…" /> : "🎲 重新构思选项"}
                    </button>
                  </div>

                  {/* 策略已定、但场景方案没生成出来：必须显式说出来并给重试入口。
                      以前这种情况整个请求 422，前端丢掉响应，页面停在"选策略"那一屏，
                      作者看到的是"点了没反应"——而服务端策略其实已经存下了。 */}
                  {execCtx.option_generation_error && (
                    <div
                      style={{
                        background: "rgba(217, 124, 109, 0.12)",
                        border: "1px solid var(--bad)",
                        borderRadius: "8px",
                        padding: "12px 14px",
                        marginBottom: "12px",
                        fontSize: "13px",
                        color: "var(--bad)",
                      }}
                    >
                      <b>策略已生效，但场景方案没生成出来。</b>
                      <div style={{ marginTop: "6px", whiteSpace: "pre-wrap", lineHeight: 1.7 }}>
                        {execCtx.option_generation_error}
                      </div>
                      <button
                        type="button"
                        className="ghost small"
                        style={{ marginTop: "10px" }}
                        onClick={handleRefreshOptions}
                        disabled={!!execBusy}
                      >
                        {execBusy === "options" ? <Spinner label="重试中…" /> : "🎲 重新生成场景方案"}
                      </button>
                    </div>
                  )}

                  {(!execCtx.current_options || execCtx.current_options.length === 0) ? (
                    <div style={{ textAlign: "center", padding: "24px 16px", background: "var(--panel)", borderRadius: "8px", border: "1px dashed var(--line)" }}>
                      {execCtx.strategy_pending_selection ? (
                        // 策略没定就生成场景，等于让三个方案先于「这一章要论证什么」出现。
                        // 入口只留上方策略卡那一个按钮，避免两处同样的 CTA 打架。
                        <p className="muted" style={{ margin: 0 }}>
                          {execCtx.strategy_options?.length
                            ? "先在上方选定一组章节策略，再构思场景推进方案。"
                            : "先在上方生成并选定一组章节策略，再构思场景推进方案。"}
                        </p>
                      ) : (
                        <>
                          <p className="muted" style={{ margin: "0 0 12px" }}>当前回合暂无可用方案，点击下方按钮开始构思。</p>
                          <button type="button" className="primary small" onClick={handleRefreshOptions} disabled={!!execBusy}>
                            {execBusy === "options" ? <Spinner label="构思中…" /> : "🎲 立即构思场景推进方案"}
                          </button>
                        </>
                      )}
                    </div>
                  ) : (
                    <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
                      {execCtx.current_options.map((opt) => (
                      <div key={opt.option_id} style={{ background: "var(--panel)", border: "1px solid var(--line)", borderRadius: "8px", padding: "16px", transition: "border-color 0.2s" }}>
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", marginBottom: "10px" }}>
                          <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                            <span style={{ background: "var(--accent)", color: "#111", padding: "2px 8px", borderRadius: "4px", fontWeight: 700, fontSize: "13px" }}>
                              {opt.option_id}
                            </span>
                            <Badge tone={TYPE_TONE[opt.strategy_type] || "neutral"}>
                              {TYPE_LABEL[opt.strategy_type] || opt.strategy_type}
                            </Badge>
                            <b style={{ fontSize: "16px", color: "var(--text)" }}>{opt.title}</b>
                          </div>
                          <span className="muted small" style={{ background: "var(--panel-2)", padding: "2px 8px", borderRadius: "4px" }}>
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
                          <div style={{ color: "var(--accent)" }}>🎭 <b>冲突焦点：</b>{opt.dramatic_intent?.dramatic_goal}</div>
                          <div style={{ color: "var(--muted)" }}>🌊 <b>情绪走向：</b>{opt.dramatic_intent?.emotional_shift}</div>
                          {opt.dramatic_intent?.information_gap && (
                            <div style={{ color: "var(--accent)" }}>🔍 <b>信息差：</b>{opt.dramatic_intent.information_gap}</div>
                          )}
                          {opt.dramatic_intent?.dialogue_subtext && (
                            <div style={{ color: "var(--accent)" }}>💬 <b>潜台词：</b>{opt.dramatic_intent.dialogue_subtext}</div>
                          )}
                        </div>

                        {/* 代价与风险 */}
                        {opt.risk_or_cost && (
                          <div style={{ color: "var(--warn)", fontSize: "12px", marginBottom: "10px" }}>
                            ⚠️ <b>代价/隐患：</b>{opt.risk_or_cost}
                          </div>
                        )}

                        {/* 强类型状态增量 */}
                        {opt.state_deltas?.fulfills_waypoint_ids && opt.state_deltas.fulfills_waypoint_ids.length > 0 && (
                          <div style={{ fontSize: "12px", color: "var(--good)", marginBottom: "10px" }}>
                            🎯 <b>可能撞上的岔口：</b> {opt.state_deltas.fulfills_waypoint_ids.join(", ")}
                          </div>
                        )}

                        {/* Actor 微试演片段 */}
                        {actorPreviews[opt.option_id] && (
                          <div style={{ background: "rgba(201, 169, 107, 0.08)", border: "1px dashed #c9a96b", borderRadius: "6px", padding: "10px 14px", marginBottom: "12px", fontSize: "13px", lineHeight: 1.6, color: "var(--accent)" }}>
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

      {/* ------------------------------------------------ 右栏：本章的岔口与推进状态 */}
      <aside className="desk-col desk-right">
        <Card
          title="本章的岔口"
          subtitle="这一章里真实存在、可以被撞上的麻烦；没走到不是缺陷"
          actions={
            <button className="ghost small" onClick={loadExecutionContext} disabled={execLoading}>
              刷新
            </button>
          }
        >
          {(!execCtx || (!execCtx.completed_waypoints?.length && !execCtx.pending_waypoints?.length)) ? (
            <Empty>暂无岔口数据，章节蓝图加载完成后将展示这一章可以撞上的麻烦。</Empty>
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
                    <Badge tone="good">岔口 {wp.order || idx + 1} · 已撞上</Badge>
                    <span style={{ fontWeight: 600, color: "var(--good)" }}>{wp.objective}</span>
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
                    background: "var(--bg-soft)",
                    border: "1px solid var(--line)",
                    borderRadius: "6px",
                    padding: "8px 10px",
                    fontSize: "13px",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: "6px", marginBottom: "4px" }}>
                    <Badge tone="neutral">岔口 {wp.order || idx + 1} · 还没撞上</Badge>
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
