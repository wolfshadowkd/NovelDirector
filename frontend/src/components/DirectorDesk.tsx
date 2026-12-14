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
 * 内部 id → 作者能读的短标签。
 *
 * 局面要素的 label 是「名字：一段解释」，路标的 objective 是一整句事实；
 * 直接铺进锚点行会把卡片撑成一堵墙，所以只取冒号前的名字（或整句截断），
 * 完整文本放在 `title` 里。认不出时退回 id 本身——宁可露出 id，也不编一个名字。
 */
function shortLabel(text: string | undefined | null, fallback: string, limit = 18): string {
  const clean = (text ?? "").split("：")[0].trim();
  if (!clean) return fallback;
  return clean.length > limit ? `${clean.slice(0, limit)}…` : clean;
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

//: 方案卡左侧色条。只用来区分"这条路是什么性质"，配合小字类型名一起看；
//: 不承担任何评分含义（评分已经在选前整体删掉了）。
const STRATEGY_BAR_COLOR: Record<string, string> = {
  advance_main: "#c9a96b",
  character_growth: "#79c0ff",
  conflict_escalation: "#d97c6d",
  foreshadow: "#d2a8ff",
  relief_humor: "#7ee787",
  reversal: "#e3b341",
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
 * 长文本折叠：默认压到 N 行，**真溢出时**才给「展开」。
 *
 * 用 ResizeObserver 量而不是按字数估算：同样 40 个汉字，在 300px 的右栏里是
 * 3 行，在 900px 里是 1 行——字数阈值必然错一边。短文本也不该挂一个点了
 * 没反应的按钮。
 */
function ClampText({
  text,
  lines = 2,
  expandAll = false,
  style,
}: {
  text: string;
  lines?: number;
  expandAll?: boolean;
  style?: React.CSSProperties;
}) {
  const [expanded, setExpanded] = useState(false);
  const [overflowing, setOverflowing] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  // 外部的「展开全部 / 收起全部」是**命令**，不是状态镜像：点了就整体切一次。
  useEffect(() => {
    setExpanded(expandAll);
  }, [expandAll]);

  useEffect(() => {
    const el = ref.current;
    // 展开态下 scrollHeight === clientHeight，量出来永远是"没溢出"，
    // 会把「收起」按钮自己抹掉——所以展开时保留上一次的测量结果。
    if (!el || expanded) return;
    const measure = () => setOverflowing(el.scrollHeight - el.clientHeight > 1);
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [text, expanded, lines]);

  return (
    <div style={{ minWidth: 0 }}>
      <div
        ref={ref}
        style={{
          display: "-webkit-box",
          WebkitBoxOrient: "vertical",
          WebkitLineClamp: expanded ? undefined : lines,
          overflow: "hidden",
          overflowWrap: "anywhere",
          ...style,
        }}
      >
        {text}
      </div>
      {(overflowing || expanded) && (
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          style={{
            background: "none",
            border: "none",
            padding: 0,
            marginTop: 2,
            color: "var(--accent)",
            fontSize: 11,
            cursor: "pointer",
            opacity: 0.85,
          }}
        >
          {expanded ? "收起 ▴" : "展开 ▾"}
        </button>
      )}
    </div>
  );
}

/**
 * L1 压力包卡片：这一章"谁在拦 / 怎么拦 / 让我付什么 / 还剩多久"。
 *
 * 右栏只有 ~300px 可用，而模型写出来的「代价 / 到期后果 / 环境压力」常常是
 * 整段中文——铺开会把这张卡撑成一屏，作者反而看不到"还剩几张牌"。
 * 所以：长句一律压到 2 行（`ClampText`），牌面改成紧凑行，方法论收进
 * 「说明」折叠里。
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
  const [expandAll, setExpandAll] = useState(false);
  const [showNotes, setShowNotes] = useState(false);
  const exhausted = exhaustedFlag || !!pressure?.exhausted;

  const shell: React.CSSProperties = {
    background: "#161a22",
    border: "1px solid var(--line)",
    borderRadius: "8px",
    padding: "12px 14px",
    // 不自己留 marginBottom：右栏是 flex column + gap，再叠一层会上下不对称。
  };
  const row: React.CSSProperties = {
    display: "flex",
    gap: 8,
    alignItems: "flex-start",
    marginBottom: 10,
  };
  const rowLabel: React.CSSProperties = {
    flex: "0 0 42px",
    fontSize: "11px",
    color: "var(--muted)",
    letterSpacing: "0.04em",
    paddingTop: 2,
  };
  const rowBody: React.CSSProperties = {
    flex: "1 1 auto",
    minWidth: 0,
    fontSize: "12px",
    color: "var(--text)",
    lineHeight: 1.65,
  };

  const header = (
    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 10 }}>
      <span style={{ fontSize: "14px", fontWeight: 600, color: "var(--accent)", minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
        🗡️ 本章压力包
      </span>
      <button
        type="button"
        className="ghost small"
        onClick={onRegenerate}
        disabled={busy}
        title="牌打完了（PressureExhausted）或对手不够硬时，只重出这一章，不动同 arc 的其他章"
        style={{ flex: "0 0 auto", whiteSpace: "nowrap" }}
      >
        {busy ? <Spinner label="重出中…" /> : "🔄 重出"}
      </button>
    </div>
  );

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
        <div style={{ fontSize: "12px", color: "var(--bad)", marginBottom: 10, lineHeight: 1.6 }}>
          ⚠️ 牌已打完、阶梯也用完了。Director 这一拍只能硬编或重复上一张——点右上角换一批牌。
        </div>
      )}

      {/* 对手：它要什么、这一章它想达成什么 */}
      <div style={row}>
        <div style={rowLabel}>对手</div>
        <div style={rowBody}>
          {/* 只显示名字。`char_mengliu` / `ant_01` 是结构层主键，铺在名字后面
              对作者没有信息量，只是噪音；排查问题时需要它，所以放进 tooltip。 */}
          <div
            style={{ color: "var(--text)", fontWeight: 600 }}
            title={pressure.antagonist_id ? `对手 id：${pressure.antagonist_id}` : undefined}
          >
            {pressure.antagonist_name || "（未命名）"}
          </div>
          {pressure.antagonist_want && (
            // 前缀写进 text 里而不是另起一个 span：ClampText 的根节点是 block，
            // 分开写会让「要：」自己占一行。
            <ClampText
              text={`要：${pressure.antagonist_want}`}
              lines={2}
              expandAll={expandAll}
              style={{ color: "var(--muted)" }}
            />
          )}
          {pressure.antagonist_intent && (
            <ClampText
              text={`本章：${pressure.antagonist_intent}`}
              lines={2}
              expandAll={expandAll}
              style={{ color: "var(--muted)" }}
            />
          )}
        </div>
      </div>

      {/* 倒计时：剩余 / 可见信号 / 到期后果 */}
      {clock && (clock.name || clock.clock_id) && (
        <div style={row}>
          <div style={rowLabel}>倒计时</div>
          <div style={rowBody}>
            <div style={{ display: "flex", justifyContent: "space-between", gap: 8, alignItems: "baseline" }}>
              <span style={{ color: "var(--text)", fontWeight: 600, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {clock.name || clock.clock_id}
              </span>
              <span style={{ color: remain <= 0 ? "var(--bad)" : "var(--accent)", fontWeight: 600, flex: "0 0 auto" }}>
                剩 {remain.toFixed(1)}
                {total > 0 ? ` / ${total.toFixed(0)}` : ""}h
              </span>
            </div>
            {total > 0 && (
              <div style={{ height: "4px", background: "var(--line)", borderRadius: "2px", margin: "5px 0 4px", overflow: "hidden" }}>
                <div
                  style={{
                    width: `${pct * 100}%`,
                    height: "100%",
                    background: remain <= 0 ? "var(--bad)" : "var(--accent)",
                  }}
                />
              </div>
            )}
            {clock.visible_signal && (
              <div style={{ color: "var(--muted)", fontSize: 11 }}>
                <ClampText text={`信号：${clock.visible_signal}`} lines={2} expandAll={expandAll} />
              </div>
            )}
            {clock.on_expire && (
              <div style={{ color: "var(--warn)", fontSize: 11 }}>
                <ClampText text={`到期：${clock.on_expire}`} lines={2} expandAll={expandAll} />
              </div>
            )}
          </div>
        </div>
      )}

      {/* 可打的牌：打过的划掉而不是隐藏——"还剩什么"要能一眼看出来。
          牌面以「代价 + 触发场景」为主，id 只进 tooltip：代价 id 可能是模型
          自造的（canon 里没有），既没有展示名，长度也不可控。 */}
      <div style={row}>
        <div style={rowLabel}>
          牌
          <div style={{ color: usedCount > 0 ? "var(--warn)" : "var(--muted)" }}>
            {usedCount}/{pressure.costs.length}
          </div>
        </div>
        <div style={{ ...rowBody, display: "flex", flexDirection: "column", gap: 6 }}>
          {pressure.costs.length === 0 && <div style={{ fontSize: 12 }}>（本章无可用代价）</div>}
          {pressure.costs.map((c) => {
            // 未登记的 id 在解析时会被当成文案本身（cost === cost_id）。
            // 这时如实标一下，作者才知道不是页面坏了。
            const unregistered = !!c.cost_id && c.cost === c.cost_id;
            return (
              <div
                key={c.cost_id || c.action}
                title={c.cost_id ? `代价 id：${c.cost_id}` : undefined}
                style={{
                  borderLeft: `3px solid ${c.spent ? "var(--line)" : "var(--accent)"}`,
                  paddingLeft: 8,
                  opacity: c.spent ? 0.55 : 1,
                  minWidth: 0,
                }}
              >
                <div style={{ display: "flex", gap: 6, alignItems: "baseline", minWidth: 0 }}>
                  <div style={{ flex: "1 1 auto", minWidth: 0 }}>
                    <ClampText
                      text={c.cost || c.cost_id || "（无描述）"}
                      lines={2}
                      expandAll={expandAll}
                      style={{
                        color: c.spent ? "var(--muted)" : "var(--text)",
                        textDecoration: c.spent ? "line-through" : "none",
                        fontSize: 12,
                      }}
                    />
                  </div>
                  {unregistered && (
                    <span style={{ flex: "0 0 auto", color: "var(--muted)", fontSize: 10 }}>未登记</span>
                  )}
                  {c.spent && (
                    <span
                      style={{
                        flex: "0 0 auto",
                        color: "var(--muted)",
                        fontSize: 10,
                        border: "1px solid var(--line)",
                        borderRadius: 4,
                        padding: "0 4px",
                      }}
                    >
                      已用
                    </span>
                  )}
                </div>
                {((c.action && c.action !== c.cost) || c.irreversible) && (
                  <div style={{ display: "flex", gap: 6, alignItems: "baseline", color: "var(--muted)", fontSize: 11, lineHeight: 1.6 }}>
                    <div style={{ flex: "1 1 auto", minWidth: 0 }}>
                      {c.action && c.action !== c.cost && (
                        <ClampText text={`触发：${c.action}`} lines={1} expandAll={expandAll} />
                      )}
                    </div>
                    {c.irreversible && (
                      <span style={{ flex: "0 0 auto", color: "var(--bad)", fontSize: 10 }}>不可逆</span>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>

      {/* 已打过的牌：判重依据。没有就整段不出现，避免空标题 */}
      {pressure.spent.length > 0 && (
        <div style={row}>
          <div style={rowLabel}>已打过</div>
          <div style={{ ...rowBody, display: "flex", flexDirection: "column", gap: 4 }}>
            {pressure.spent.map((s, i) => (
              <div key={`spent-${s.turn_no}-${i}`} style={{ display: "flex", gap: 6, alignItems: "baseline", fontSize: 12, color: "var(--muted)", lineHeight: 1.6 }}>
                <span style={{ color: "var(--accent)", flex: "0 0 auto" }}>T{s.turn_no}</span>
                <div style={{ flex: "1 1 auto", minWidth: 0 }}>
                  <ClampText text={`${s.actor || "—"} / ${s.method || "—"} / ${s.cost || "—"}`} lines={2} expandAll={expandAll} />
                </div>
              </div>
            ))}
            {/* 早期账本只存了模型写的描述文本，没存代价 id，对不上具体牌面。
                这里如实说明，否则「已打过 1」配「已用 0/2」看起来像记账坏了。 */}
            {pressure.spent.length > usedCount && (
              <div style={{ fontSize: 11, color: "var(--muted)", lineHeight: 1.6 }}>
                其中 {pressure.spent.length - usedCount} 条是早期记录（只有描述文本、没有代价 id），对不上具体牌面。
              </div>
            )}
          </div>
        </div>
      )}

      {/* 升级阶梯：只显示下一级 + 总数，全列出来会把卡片撑成文档 */}
      {pressure.next_escalation && (
        <div style={{ ...row, marginBottom: 8 }}>
          <div style={rowLabel}>下一级</div>
          <div style={{ ...rowBody, color: "var(--accent)" }}>
            <div style={{ display: "flex", gap: 6, alignItems: "flex-start" }}>
              <span style={{ color: "var(--warn)", fontWeight: 600, flex: "0 0 auto" }}>L{pressure.next_escalation.level}</span>
              <div style={{ flex: "1 1 auto", minWidth: 0 }}>
                <ClampText text={pressure.next_escalation.new_pressure} lines={2} expandAll={expandAll} />
              </div>
            </div>
            {pressure.next_escalation.new_cost && (
              <div style={{ color: "var(--muted)", fontSize: 11 }}>
                <ClampText text={`新增代价：${pressure.next_escalation.new_cost}`} lines={1} expandAll={expandAll} />
              </div>
            )}
            <div style={{ color: "var(--muted)", fontSize: 11 }}>
              触发：{pressure.next_escalation.trigger || "本章常规代价用完"}
              {pressure.escalation_ladder.length > 1 && `　共 ${pressure.escalation_ladder.length} 级`}
            </div>
          </div>
        </div>
      )}

      {/* 环境压力：「这个世界怎么杀人」。具体道具不在这里列成必现清单——
          道具属于本章局面要素，作者碰到才写，碰不到不强求。 */}
      {pressure.kill_rules.length > 0 && (
        <div style={{ ...row, marginBottom: 8 }}>
          <div style={rowLabel}>环境</div>
          <div style={{ ...rowBody, color: "var(--muted)", fontSize: 11 }}>
            <ClampText text={pressure.kill_rules.join("　·　")} lines={2} expandAll={expandAll} />
          </div>
        </div>
      )}

      {/* 底部工具行：整体展开 + 方法论说明（默认收起，它不是数据） */}
      <div style={{ display: "flex", alignItems: "center", gap: 10, marginTop: 4, borderTop: "1px solid var(--line-soft)", paddingTop: 8 }}>
        <button
          type="button"
          onClick={() => setExpandAll((v) => !v)}
          style={{ background: "none", border: "none", padding: 0, color: "var(--accent)", fontSize: 11, cursor: "pointer" }}
        >
          {expandAll ? "收起全部 ▴" : "展开全部 ▾"}
        </button>
        <button
          type="button"
          onClick={() => setShowNotes((v) => !v)}
          style={{ background: "none", border: "none", padding: 0, color: "var(--muted)", fontSize: 11, cursor: "pointer" }}
        >
          ⓘ 这套牌怎么来的
        </button>
      </div>
      {showNotes && (
        <div className="muted small" style={{ marginTop: 6, lineHeight: 1.7, fontSize: 11 }}>
          对手、手段、代价与倒计时由 L0 压力法则派生，Director 每回合从中选一张<b>没打过</b>的牌；
          牌打完时必须升级，而不是重复上一张。
        </div>
      )}
    </div>
  );
}

/**
 * 局面要素：摆在桌上的东西，**可以碰也可以不碰**，没有先后。
 *
 * 这里不标「第 1 / 2 / 3 步」——标了它就变成待办清单，作者会以为必须按序走完。
 * 打过的用 ✅ 而不是隐藏：「还剩什么」要能一眼看出来。
 */
function AffordanceChips({ execCtx }: { execCtx: ChapterExecutionContextView }) {
  const done = execCtx.completed_waypoints ?? [];
  const pending = execCtx.pending_waypoints ?? [];
  if (done.length === 0 && pending.length === 0) return null;

  const chipStyle = (landed: boolean): React.CSSProperties => ({
    background: landed ? "rgba(116, 191, 156, 0.15)" : "rgba(212, 169, 85, 0.15)",
    border: `1px solid ${landed ? "var(--good)" : "var(--warn)"}`,
    color: landed ? "var(--good)" : "var(--warn)",
    padding: "3px 7px",
    borderRadius: "4px",
    fontSize: "12px",
    lineHeight: 1.55,
    cursor: "help",
    maxWidth: "100%",
    overflowWrap: "anywhere",
  });
  const titleOf = (wp: { kind?: string | null; detail?: string | null; trigger?: string | null }) =>
    [wp.kind, wp.detail, wp.trigger && `触发：${wp.trigger}`].filter(Boolean).join("\n");

  return (
    <div style={{ display: "flex", flexWrap: "wrap", gap: "6px" }}>
      {done.map((wp, i) => (
        <span key={`comp-${i}`} title={titleOf(wp)} style={chipStyle(true)}>
          ✅ {wp.objective}
        </span>
      ))}
      {pending.map((wp, i) => (
        <span key={`pend-${i}`} title={titleOf(wp)} style={chipStyle(false)}>
          ○ {wp.objective}
        </span>
      ))}
    </div>
  );
}

/**
 * 右栏「本章局面」：这一章要论证什么、什么时候可以收、桌上摆着什么。
 *
 * 这三样都是**读一次就够**的背景，不是每回合都要点的动作——所以它们从
 * 中栏搬到了右栏。中栏只留「现在该做什么」。
 */
function ChapterSituationCard({ execCtx }: { execCtx: ChapterExecutionContextView }) {
  const strategy = execCtx.chapter_strategy;
  const slots = strategy ? (strategy.slot_plan ?? strategy.scene_slots) : [];
  const hasChips =
    (execCtx.pending_waypoints?.length ?? 0) + (execCtx.completed_waypoints?.length ?? 0) > 0;

  if (!strategy && !hasChips) return null;

  return (
    <Card title="🧭 本章局面" subtitle="策略由局面卡派生；要素无序，碰不碰由你决定">
      {execCtx.convergence && (
        <div style={{ marginBottom: 8 }}>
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
        </div>
      )}

      {strategy && (
        <div style={{ fontSize: 12, lineHeight: 1.75, display: "flex", flexDirection: "column", gap: 6 }}>
          <div>
            <span className="muted">🎯 目标　</span>
            <b>{strategy.chapter_goal}</b>
          </div>
          <div>
            <span className="muted">⚔️ 冲突　</span>
            {strategy.central_conflict}
          </div>
          <div>
            <span className="muted">
              🎬 功能位
              {execCtx.convergence
                ? `（第 ${execCtx.convergence.next_scene} / ${execCtx.convergence.scene_budget} 场）`
                : `（${strategy.scene_budget} 场）`}
              ：
            </span>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 4, marginTop: 4 }}>
              {slots.map((slot) => {
                const active = execCtx.convergence?.next_scene === slot.index;
                return (
                  <span
                    key={slot.index}
                    title={slot.function}
                    style={{
                      padding: "1px 6px",
                      borderRadius: 4,
                      border: `1px solid ${active ? "var(--accent)" : "var(--line)"}`,
                      color: active ? "var(--accent)" : "var(--muted)",
                      fontSize: 11,
                    }}
                  >
                    {slot.index}.{slot.label ?? slot.kind}
                  </span>
                );
              })}
            </div>
          </div>
          {execCtx.anchor_closure && !execCtx.anchor_closure.all_must_hit_landed && (
            <div style={{ color: "var(--warn)" }}>
              🪝 没拿到（转成章末压力）：
              {execCtx.anchor_closure.carried_to_hook.map((x) => x.label || x.anchor_id).join("；")}
            </div>
          )}
          {execCtx.exit_state && (
            <div
              style={{ color: execCtx.exit_state.can_close ? "var(--good)" : "var(--muted)" }}
              title={execCtx.exit_state.hook_reasons.join("；")}
            >
              📐 {execCtx.exit_state.current_chars} / {execCtx.exit_state.word_window.min}~
              {execCtx.exit_state.word_window.max} 字 ·{" "}
              {execCtx.exit_state.can_close ? "可以把这一章收在这里" : execCtx.exit_state.reason}
            </div>
          )}
        </div>
      )}

      {hasChips && (
        <div style={{ marginTop: strategy ? 10 : 0 }}>
          <div className="muted small" style={{ marginBottom: 6 }}>
            🎲 桌面上的要素：
          </div>
          <AffordanceChips execCtx={execCtx} />
        </div>
      )}
    </Card>
  );
}

/** 本章节拍账本：让作者一眼看到「已经演过什么」，也是判重的依据。 */
function BeatsLedger({ beats }: { beats: ChapterExecutionContextView["beats"] }) {
  if (!beats || beats.length === 0) return null;
  return (
    <Card title={`🧭 已演过的拍（${beats.length}）`} subtitle="重复的拍会在渲染前被拦下">
      <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
        {beats.map((b) => (
          // 两行卡片而不是五列平铺：动作和结果都是整句中文，平铺时
          // 五列会互相挤到看不清（结果一度是 300 字的整段摘要）。
          <div
            key={`beat-${b.turn_no}`}
            style={{
              display: "grid",
              gridTemplateColumns: "44px minmax(0, 1fr)",
              gap: "8px",
              padding: "8px 10px",
              background: "var(--bg)",
              border: "1px solid var(--line)",
              borderRadius: "6px",
              fontSize: "12px",
              lineHeight: 1.7,
            }}
          >
            <div style={{ textAlign: "center", borderRight: "1px solid var(--line)", paddingRight: "6px" }}>
              <div style={{ color: "var(--accent)", fontWeight: 700 }}>T{b.turn_no}</div>
              <div
                title={b.actor}
                style={{ color: "var(--muted)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
              >
                {b.actor || "—"}
              </div>
            </div>
            <div style={{ minWidth: 0, color: "var(--text)", overflowWrap: "anywhere" }}>
              <div>{b.action || "（未标注）"}</div>
              <div style={{ color: "var(--muted)" }}>↳ {b.result || "（未记录）"}</div>
              <div style={{ color: "var(--warn)" }}>↳ 代价：{b.cost || "无"}</div>
            </div>
          </div>
        ))}
      </div>
    </Card>
  );
}

/**
 * 回合方案（3 选 1）。
 *
 * # 为什么这么"轻"
 *
 * 这是导演台上唯一要作者动手的地方，也是最容易把阅读打断的地方。以前每张卡
 * 都带序号徽章、标题、类型徽章、地点标签、「这一步打算做什么」框、机会与风险、
 * 微试演按钮和渲染按钮——八层信息压在一个只用来"选一条路"的控件上，正文被
 * 挤到屏幕外。
 *
 * 现在的规则：
 * - 卡片默认只给**一句行动意图**和**发生地点**，其余全部收起；
 * - 三张卡都没有按钮。点中一张，才展开它自己的风险详情与唯一的动作按钮；
 * - 「机会与风险」只在 hover / 聚焦时以浮层出现；浮层弹向远离正文的一侧。
 *
 * 风险为什么不直接写在卡上：三条路的区分度本来就靠它，写在卡上等于把答案摊开，
 * 沉浸感立刻消失。做成按需浮层，是在"不剧透"和"选得动"之间取的交点。
 */
function OptionsDeck({
  execCtx,
  execBusy,
  selectedOptionId,
  onSelect,
  onRefreshOptions,
  onSelectAndRender,
  stakesSide = "up",
}: {
  execCtx: ChapterExecutionContextView;
  execBusy: string | null;
  selectedOptionId: string | null;
  onSelect: (optionId: string | null) => void;
  onRefreshOptions: () => void;
  onSelectAndRender: (optionId: string) => void;
  /** 风险浮层往哪边弹：选项在正文上方时往上，在正文下方时往下。 */
  stakesSide?: "up" | "down";
}) {
  if (execCtx.status !== "in_progress") return null;

  return (
    <div className="v3-options-deck" style={{ marginBottom: "24px" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "10px" }}>
        <h4 style={{ margin: 0, color: "var(--accent)", fontSize: "15px", fontWeight: 600 }}>
          第 {execCtx.current_turn} 回合 · 接下来怎么走
        </h4>
        <button
          className="ghost small"
          onClick={onRefreshOptions}
          disabled={!!execBusy}
          title="重新构思本回合的三个方案"
          style={{ fontSize: "12px", opacity: 0.7 }}
        >
          {execBusy === "options" ? <Spinner label="刷新中…" /> : "🎲 换一批"}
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
            onClick={onRefreshOptions}
            disabled={!!execBusy}
          >
            {execBusy === "options" ? <Spinner label="重试中…" /> : "🎲 重新生成"}
          </button>
        </div>
      )}

      {!execCtx.current_options || execCtx.current_options.length === 0 ? (
        <div style={{ textAlign: "center", padding: "24px 16px", background: "var(--panel)", borderRadius: "8px", border: "1px dashed var(--line)" }}>
          <p className="muted" style={{ margin: "0 0 12px" }}>当前回合暂无可用方案，点击下方按钮开始构思。</p>
          <button type="button" className="primary small" onClick={onRefreshOptions} disabled={!!execBusy}>
            {execBusy === "options" ? <Spinner label="构思中…" /> : "🎲 立即构思"}
          </button>
        </div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
          {execCtx.current_options.map((opt) => {
            const active = selectedOptionId === opt.option_id;
            const busy = execBusy === `render-${opt.option_id}`;
            return (
              <div
                key={opt.option_id}
                className={`v3-option-card${active ? " is-active" : ""}${
                  stakesSide === "down" ? " is-stakes-down" : ""
                }`}
                role="button"
                tabIndex={0}
                aria-pressed={active}
                onClick={() => onSelect(active ? null : opt.option_id)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    onSelect(active ? null : opt.option_id);
                  }
                }}
                style={{
                  position: "relative",
                  background: active ? "var(--bg-soft)" : "var(--panel)",
                  border: `1px solid ${active ? "var(--accent)" : "var(--line)"}`,
                  borderLeft: `3px solid ${STRATEGY_BAR_COLOR[opt.strategy_type] || "var(--line)"}`,
                  borderRadius: "8px",
                  padding: "12px 14px",
                  cursor: "pointer",
                  transition: "background 120ms, border-color 120ms",
                }}
              >
                {/* 地点 + 类型：一行小字，是选路的第一判据，不该藏。
                    `option_id` 只留在 tooltip 里——作者看的是"在哪儿、做什么"。 */}
                <div
                  className="muted small"
                  title={`方案 id：${opt.option_id}`}
                  style={{ display: "flex", gap: 10, alignItems: "center", marginBottom: 4, fontSize: "12px" }}
                >
                  <span>📍 {opt.scene_location || "现场"}</span>
                  <span style={{ opacity: 0.7 }}>
                    {TYPE_LABEL[opt.strategy_type] || opt.strategy_type}
                  </span>
                </div>

                {/* 唯一的主文案。不再套「这一步打算做什么：」的标签框。 */}
                <div style={{ lineHeight: 1.7, color: active ? "var(--text)" : "#ccd" }}>
                  {opt.action_intent || "（这一条没写清楚要做什么，建议换一批）"}
                </div>

                {/* 风险浮层：hover / 键盘聚焦时出现。弹的方向跟着选项区的位置走：
                    选项在正文之前（第 1 回合）向上弹，在正文之后（已写过回合）向下弹，
                    两边都保证不盖住正文。 */}
                {opt.stakes_and_risk && (
                  <div className="v3-option-stakes">
                    <span className="v3-option-stakes-trigger" tabIndex={0} aria-label="机会与风险">
                      ⓘ
                    </span>
                    <div className="v3-option-stakes-popover" role="tooltip">
                      <b>机会与风险</b>
                      <div>{opt.stakes_and_risk}</div>
                    </div>
                  </div>
                )}

                {/* 展开区：只有被选中的那一张才有按钮。三张卡同时挂按钮，是
                    "选项太重"最主要的原因——它让每一次阅读都像在填表。 */}
                {active && (
                  <div
                    style={{
                      display: "flex",
                      justifyContent: "flex-end",
                      gap: "10px",
                      marginTop: "12px",
                      borderTop: "1px solid var(--line-soft)",
                      paddingTop: "10px",
                    }}
                  >
                    <button
                      type="button"
                      className="primary"
                      onClick={(e) => {
                        e.stopPropagation();
                        onSelectAndRender(opt.option_id);
                      }}
                      disabled={!!execBusy}
                      style={{ background: "#c9a96b", color: "#111", fontWeight: 600 }}
                    >
                      {busy ? <Spinner label="写下去…" /> : "✍️ 写下去"}
                    </button>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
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
  /** 复盘区是否展开（默认收起，见下方 reviewAttention 的自动展开） */
  const [reviewOpen, setReviewOpen] = useState(false);
  const [execError, setExecError] = useState<string | null>(null);
  const [execBusy, setExecBusy] = useState<string | null>(null);
  /** 精修失败原因就地显示在按钮下面：报告区在页面底部，顶部那条 notice 常常在视野外，
   *  于是"点了没反应"实际上是"错误提示在屏幕上方"。 */
  const [refineError, setRefineError] = useState<string | null>(null);
  const [selectedOptionId, setSelectedOptionId] = useState<string | null>(null);
  /** 闸门没过时的缺项清单（来自 409 GATE_FAILED 的 details，或视图里的 gate_detail） */
  const [gateDetail, setGateDetail] = useState<ChapterGateDetail | null>(null);
  /** 最近一次 409 的针对性提示，比笼统的 errorText 更有用 */
  const [execHint, setExecHint] = useState<string | null>(null);
  const [streamStage, setStreamStage] = useState<string | null>(null);
  const [renderMode, setRenderMode] = useState<"polish" | "verbatim_light">("polish");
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

  /**
   * 岔口/锚点的内部 id → 作者能读的名字。
   *
   * 优先级：本章局面要素的名字（`objective`）→ 锚点池标签 → id 本身。
   * `divergence.fulfillments` 与 `anchor_states` 都是结构层的主键，直接铺进界面
   * 只会看到 `af_exit_huidong`。认不出就保留 id，不编名字。
   */
  function anchorLabelOf(anchorId: string): string {
    const waypoints = [...(execCtx?.pending_waypoints ?? []), ...(execCtx?.completed_waypoints ?? [])];
    const waypoint = waypoints.find((w) => w.waypoint_id === anchorId);
    if (waypoint?.objective) return shortLabel(waypoint.objective, anchorId, 24);
    const anchor = execCtx?.anchor_pool?.find((a) => a.anchor_id === anchorId);
    return shortLabel(anchor?.label, anchorId, 24);
  }

  /**
   * 角色 id → 名字。
   *
   * 结算回执、物资变化、认知获取带的都是主键；Bible 不在前端，映射只能由后端给
   * （`execCtx.character_names`）。认不出就原样显示 id——宁可露出主键，也不编名字。
   */
  function nameOfCharacter(characterId: string | undefined | null): string {
    const id = (characterId ?? "").trim();
    if (!id) return "—";
    return execCtx?.character_names?.[id] ?? id;
  }

  /**
   * 能不能重排这一章的局面卡。
   *
   * 局面卡换了、正文还是按旧卡写的——两边对不上，而作者多半没意识到这一点。
   * 所以已经演过回合 / 写过正文 / 已定稿的章一律不给重排，并把原因写在按钮旁边，
   * 而不是让按钮点下去再报错。
   */
  const planLockedReason = useMemo(() => {
    if (chapter.status === "finalized" || chapter.status === "published") {
      return "本章已定稿入库，重排会让正文与局面卡对不上";
    }
    if (!execCtx) return "";
    if (
      (execCtx.beats?.length ?? 0) > 0 ||
      execCtx.current_chars > 0 ||
      execCtx.current_turn > 1
    ) {
      return "本章已经演过回合，重排会让已写的内容与局面卡对不上";
    }
    return "";
  }, [chapter.status, execCtx]);

  /** 「最新一次拉取」的序号：谁后发谁赢。
   *
   * 自动巡航期间每 3 秒拉一次视图。没有序号的话，一次在回合提交**之前**发出的
   * 轮询可能晚于提交后的响应返回，把新正文又盖回旧正文——页面上就是「刷新了
   * 一下又跳回去」。 */
  const ctxSeqRef = useRef(0);

  /**
   * 真正的拉取。`silent` 只影响 loading 与错误横幅：轮询是背景动作，不能把
   * 整页切回「加载中」，也不能因为一次网络抖动就把错误盖在作者正在读的正文上。
   */
  const pullExecutionContext = useCallback(
    async (silent: boolean) => {
      const seq = ++ctxSeqRef.current;
      try {
        const ctx = await api.getExecutionContext(projectId, chapter.id);
        if (seq !== ctxSeqRef.current) return; // 有更新的一次请求在路上，丢弃这次
        setExecCtx(ctx);
        // 方案集合可能被换掉（换一批 / 推进后重新生成）：选中的那条如果已经
        // 不在新集合里，就必须失效。否则卡片看着能点，点开却没有按钮。
        setSelectedOptionId((prev) =>
          prev && (ctx.current_options ?? []).some((o) => o.option_id === prev)
            ? prev
            : null
        );
        // 视图里的 gate_detail 是落库的闸门快照：刷新/重启后靠它恢复缺项清单，
        // 否则「未通过的检查项」整块会消失，只剩 9 项清单。
        if (ctx.gate_detail) setGateDetail(ctx.gate_detail);
      } catch (err) {
        const msg = errorText(err);
        console.warn("加载执行上下文失败:", err);
        if (!silent) setExecError(msg);
      }
    },
    [projectId, chapter.id]
  );

  const loadExecutionContext = useCallback(
    async (opts?: { silent?: boolean }) => {
      const silent = opts?.silent === true;
      if (!silent) {
        if (inFlightRef.current) return;
        inFlightRef.current = true;
        setExecLoading(true);
        setExecError(null);
      }
      try {
        await pullExecutionContext(silent);
      } finally {
        if (!silent) {
          inFlightRef.current = false;
          setExecLoading(false);
        }
      }
    },
    [pullExecutionContext]
  );

  /** 用一次接口响应直接覆盖视图；顺手作废在途轮询，避免旧响应把它盖回去。 */
  const applyExecutionContext = useCallback((ctx: ChapterExecutionContextView) => {
    ctxSeqRef.current += 1;
    setExecCtx(ctx);
    if (ctx.gate_detail) setGateDetail(ctx.gate_detail);
  }, []);

  /**
   * 跑一个耗时动作，期间持续静默刷新视图。
   *
   * 自动巡航 / 单回合渲染 / 终审都是「一次请求里跑几十秒到几分钟」，而每推完
   * 一回合后端就把新状态写进缓存与断点。不轮询的话，从开演到收尾作者看到的是
   * 同一份旧数据：回合数不动、正文不增、选项还是上一批，看着像卡死。
   *
   * 收尾后再拉一次由调用方负责（轮询可能停在最后一回合提交之前）。
   */
  const withLiveRefresh = useCallback(
    async <T,>(task: () => Promise<T>, intervalMs = 3000): Promise<T> => {
      const timer = window.setInterval(() => {
        void loadExecutionContext({ silent: true });
      }, intervalMs);
      try {
        return await task();
      } finally {
        window.clearInterval(timer);
      }
    },
    [loadExecutionContext]
  );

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

  async function handleSelectAndRender(optionId: string) {
    setExecBusy(`render-${optionId}`);
    setExecHint(null);
    setStreamStage("正在结算行动与生成轻演绎...");
    try {
      // 一次请求跑完「确定性结算 + 这一拍轻演绎」，几十秒起步。后端只在回合
      // 落库后回上下文，中间没有可推进度，所以这里只置忙、不轮询。
      const nextCtx = await api.selectAndRenderTurn(projectId, chapter.id, {
        option_id: optionId,
        // 乐观锁：双击「选定并渲染」时第二次会被 409 挡住，不会渲染两遍同一拍
        expected_state_version: execCtx?.state_version,
      });
      applyExecutionContext(nextCtx);
      // 新一批方案落地后旧选中项已不存在：不清掉的话下一次点开会落在
      // 一个不存在的 option_id 上，按钮永远出不来。
      setSelectedOptionId(null);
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
      setStreamStage(null);
    }
  }

  async function handleRenderChapterFromScenes(mode: "polish" | "verbatim_light") {
    setExecBusy(`render-chapter-${mode}`);
    setExecHint(null);
    try {
      const started = await api.renderFromScenes(projectId, chapter.id, {
        render_mode: mode,
      });
      const jobId = started.render_job_id;
      for (let i = 0; i < 90; i++) {
        await new Promise((r) => setTimeout(r, 1500));
        const job = await api.renderJob(projectId, chapter.id, jobId);
        if (job.status === "succeeded") {
          await loadExecutionContext({ silent: true });
          onChanged();
          setLocalNotice(
            mode === "verbatim_light"
              ? "🎭 已按「原味实录模式」完成整章轻量衔接成稿，可前往「正文与校审」查看或直接触发质检。"
              : "✨ 已按「小说精修模式」完成整章统筹精修成稿，可前往「正文与校审」查看或直接触发质检。"
          );
          return;
        }
        if (job.status === "failed" || job.status === "cancelled") {
          throw new Error(job.error || "整章成稿任务失败或已取消");
        }
      }
      throw new Error("整章成稿超时，请稍后刷新查看。");
    } catch (err) {
      setLocalNotice(errorText(err));
    } finally {
      setExecBusy(null);
    }
  }

  async function handleRunAutopilot() {
    setExecBusy("autopilot");
    setExecHint(null);
    try {
      // 巡航一次请求跑完整章（可能几分钟、十几回合）。以前这里只在**全部跑完**
      // 之后才 `loadExecutionContext()`，于是整个过程中作者盯着一个转圈的按钮，
      // 回合数、正文、选项一样不动——分不清「在写」和「卡死」。
      const autoRes = await withLiveRefresh(() =>
        api.runAutopilot(projectId, chapter.id, { max_edits: 1 })
      );
      setLocalNotice(
        `🚀 自动巡航已完成本章全部推演！共推进 ${autoRes.turns_executed} 回合，正文已达 ${autoRes.final_word_count} 字。`
      );
    } catch (err) {
      setLocalNotice(errorText(err));
    } finally {
      setExecBusy(null);
      // 收尾再拉一次：轮询可能停在最后一次提交之前，闸门与精修的结果要这一次才齐。
      await loadExecutionContext({ silent: true });
      onChanged();
    }
  }

  async function handleFinalizeGate() {
    setExecBusy("gate");
    setExecHint(null);
    setCommitError(null);
    try {
      const finalCtx = await withLiveRefresh(() =>
        api.finalizeChapterGate(projectId, chapter.id, 1)
      );
      applyExecutionContext(finalCtx);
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
      const next = await withLiveRefresh(() => api.refineChapterWithAI(projectId, chapter.id));
      applyExecutionContext(next);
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
      const res = await withLiveRefresh(() =>
        api.regenerateChapterPressure(projectId, chapter.id, {
          reason,
          keep_spent: true,
        })
      );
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
   * 重排这一章的局面卡（单元剧情弧 + 桌面上的要素）。
   *
   * 顺序由后端保证：先判这一章涉及的 Bible 模块扩写完没有，没写完先补扩写，
   * 再排卡。所以这个按钮可能一次跑好几分钟——它挂在任务面板里，可以中途终止。
   */
  async function handleRegeneratePlan() {
    if (
      !window.confirm(
        "重新生成本章规划会换掉这一章的局面卡（靶心 / 要素 / 章末钩子），" +
          "已生成的回合方案作废。\n" +
          "如果这一章涉及的 Bible 还没扩写完，会先补扩写——可能要跑几分钟。\n\n" +
          "继续？"
      )
    ) {
      return;
    }
    setExecBusy("plan");
    try {
      const res = await withLiveRefresh(() =>
        api.regenerateChapterPlan(projectId, chapter.id)
      );
      if (!res.ok) {
        setLocalNotice(`重排失败：${res.error}`);
        return;
      }
      const parts = [`🔄 已重排本章规划${res.title ? `：《${res.title}》` : ""}`];
      if (res.bible_wave_labels.length > 0) {
        parts.push(`先补了故事圣经扩写（${res.bible_wave_labels.join(" / ")}）`);
      }
      if (res.bible_error) {
        parts.push(`⚠️ 扩写失败，已按现有档案排卡：${res.bible_error}`);
      }
      if (res.warnings.length > 0) {
        parts.push(`降级交付 ${res.warnings.length} 条，见局面卡警告`);
      }
      setLocalNotice(parts.join("；"));
      await loadExecutionContext();
      onChanged();
    } catch (err) {
      setLocalNotice(errorText(err));
    } finally {
      setExecBusy(null);
    }
  }

  /**
   * 就地补齐本章的演出卡。
   *
   * 开章排局面卡时已经自动跑过一次（新章）；这里服务的是**预补上线前就开着的章**——
   * 那条「演出卡还缺」原来只叫作者去故事圣经手填，于是它一直挂着。补完直接把最新
   * 缺口写回视图，不重新拉整个上下文（那会把作者正在看的回合方案也刷掉）。
   */
  async function handlePrepareCast() {
    setExecBusy("cast");
    try {
      const res = await withLiveRefresh(() => api.prepareChapterCast(projectId, chapter.id));
      if (res.error && !res.written) {
        setLocalNotice(`补全失败：${res.error}`);
        return;
      }
      const names = res.filled.map((f) => f.name || f.entity_id).join("、");
      // 缺口清单是"还缺什么"，不是"补了什么"：补完还剩人缺字段时要说清楚，
      // 否则作者看到提示没消失，会以为按钮没生效（而实际上模型只补了其中几个）。
      const left = res.performance_gaps?.length ?? 0;
      const base =
        res.written > 0
          ? `🎭 已补齐 ${res.written} 个实体的演出卡：${names}`
          : "🎭 没有需要补的字段。";
      setLocalNotice(
        left > 0 ? `${base} 还有 ${left} 个实体缺字段，可再点一次补齐。` : base
      );
      if (res.performance_gaps) {
        setExecCtx((prev) =>
          prev ? { ...prev, performance_gaps: res.performance_gaps } : null
        );
      }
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

  /* 复盘区（质量闸门 / 精修 / 终稿对账）默认收起：写第一场时它一个字都用不上，
     却占了中栏将近一半的高度。章节走到需要复盘的节点时自动展开一次，
     之后作者可以自己收起来。 */
  const reviewAttention =
    execCtx?.status === "turns_completed" ||
    execCtx?.status === "needs_human" ||
    execCtx?.status === "finalized" ||
    !!execCtx?.review_result;

  useEffect(() => {
    if (reviewAttention) setReviewOpen(true);
  }, [reviewAttention]);

  const reviewSummary = execCtx?.review_result
    ? execCtx.review_result.overall_pass
      ? "终审通过"
      : `${execCtx.review_result.checks?.filter((c) => !c.passed).length ?? 0} 项未过`
    : execCtx?.status === "finalized"
      ? "已定稿"
      : execCtx?.status === "turns_completed"
        ? "待终审"
        : execCtx?.status === "needs_human"
          ? "待你定夺"
          : "未开始";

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

          {/* V3 Execution Action Header
              两行布局：标题 + 版本徽标一行，副标题在下面**换行**而不是被
              省略成「基…」。按钮组用 flex-wrap 掉到第二行，不跟副标题抢
              横向空间——窄屏时先牺牲排版密度，不牺牲信息。 */}
          <div
            style={{
              display: "flex",
              flexWrap: "wrap",
              alignItems: "center",
              gap: "10px 12px",
              marginBottom: "14px",
              background: "var(--bg-soft)",
              padding: "10px 14px",
              borderRadius: "8px",
              border: "1px solid var(--line)",
            }}
          >
            <div style={{ flex: "1 1 220px", minWidth: 0 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
                <span
                  style={{
                    fontWeight: 700,
                    color: "var(--accent)",
                    fontSize: 14,
                    whiteSpace: "nowrap",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                  }}
                >
                  🚀 动态场景回合推演台
                </span>
                <Badge tone="accent">Director v3.0</Badge>
              </div>
              <div className="muted" style={{ fontSize: 12, lineHeight: 1.55, marginTop: 2 }}>
                先定这一章怎么打，再逐场选路：局面卡给方向，三张方案卡给分岔。
              </div>
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 10, flexShrink: 0, marginLeft: "auto" }}>
              {/* 重排按钮常驻：锁住时也留着，让作者看得到「为什么不能重排」，
                  而不是按钮凭空消失。锁的原因放在下面单独一行，不跟按钮抢横向空间。 */}
              <button
                type="button"
                className="ghost small"
                onClick={handleRegeneratePlan}
                disabled={!!execBusy || !!planLockedReason}
                title={
                  planLockedReason ||
                  "重排这一章的局面卡（单元剧情弧 + 桌面要素 + 章末钩子）。若本章涉及的 Bible 还没扩写完，会先补扩写再排卡"
                }
                style={{ whiteSpace: "nowrap", flexShrink: 0 }}
              >
                {execBusy === "plan" ? (
                  <Spinner label="重排中…" />
                ) : planLockedReason ? (
                  "🔒 无法重排"
                ) : (
                  "🔄 重新生成本章规划"
                )}
              </button>
              {execCtx && (
                <button
                  type="button"
                  className="primary"
                  onClick={handleRunAutopilot}
                  disabled={!!execBusy || execCtx.status === "finalized" || chapter.status === "finalized"}
                  title="从当前回合起自动选路、渲染，一路跑到本章收尾"
                  style={{
                    background:
                      execCtx.status === "finalized" || chapter.status === "finalized"
                        ? "var(--line-soft)"
                        : "linear-gradient(135deg, var(--accent), #a8894f)",
                    border: "none",
                    color: execCtx.status === "finalized" || chapter.status === "finalized" ? "var(--muted)" : "#111",
                    fontWeight: 700,
                    whiteSpace: "nowrap",
                    flexShrink: 0,
                  }}
                >
                  {execBusy === "autopilot" ? (
                    <Spinner label="巡航跑完全章中…" />
                  ) : execCtx.status === "finalized" || chapter.status === "finalized" ? (
                    "🔒 本章已定稿入库"
                  ) : (
                    "🚀 自动巡航跑完全章"
                  )}
                </button>
              )}
            </div>
          </div>

          {/* 巡航进行中的实时进度。按钮上只有一个转圈图标，作者看不出跑到哪了；
              这些数字来自 3 秒一次的静默轮询，会随着后端每推完一回合往上走。 */}
          {execBusy === "autopilot" && execCtx && (
            <p className="muted small" style={{ margin: "4px 0 12px", paddingLeft: "2px" }}>
              🚀 正在巡演：第 {execCtx.current_turn} 回合，正文 {execCtx.current_chars} 字。
              每推完一回合自动刷新，请勿关闭页面。
            </p>
          )}

          {/* 重排被挡的原因单独一行：塞进上面那行会把它挤成两行高，而且窄屏时
              会把巡航按钮压成竖排字。 */}
          {planLockedReason && (
            <p className="muted small" style={{ margin: "-8px 0 12px", paddingLeft: "2px" }}>
              🔒 重新生成本章规划已锁定：{planLockedReason}
            </p>
          )}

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
                  <button type="button" className="primary small" onClick={() => void loadExecutionContext()}>
                    🔄 重试加载推演台
                  </button>
                </div>
              )}

              {/* 引力坐标系与时钟标头 */}
              {execCtx && (
                <div style={{ background: "var(--panel)", border: "1px solid #c9a96b", borderRadius: "8px", padding: "12px 14px", marginBottom: "14px" }}>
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

                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "10px", fontSize: "12px" }}>
                    <div style={{ background: "var(--bg-soft)", padding: "6px 10px", borderRadius: "6px", lineHeight: 1.6 }}>
                      <span style={{ color: "var(--accent)", fontWeight: 600 }}>🎨 自由推演空间：</span>
                      <span style={{ color: "#ccc" }}>{execCtx.freedom_space || "作者与导演临场博弈策略"}</span>
                    </div>
                    <div style={{ background: "var(--bg-soft)", padding: "6px 10px", borderRadius: "6px", lineHeight: 1.6 }}>
                      <span style={{ color: "var(--warn)", fontWeight: 600 }}>🪝 章末钩子要求：</span>
                      {/* 钩子只定性质，不定那一帧的画面：写死画面等于替作者决定结局 */}
                      <span style={{ color: "#ccc" }}>
                        {execCtx.commercial_guardrails?.hook_requirement || "必须卡在一个更坏的局面上"}
                      </span>
                    </div>
                  </div>

                  {/* 局面要素 chips 已搬到右栏「本章局面」：它们是背景，不是每回合
                      都要点的动作。中栏这一条只留「第几场 / 预算 / 已写字数」，
                      一屏之内不换行。 */}
                </div>
              )}

              {/* 本章策略（目标 / 冲突 / 功能位 / 收尾判定）已搬到右栏「本章局面」。
                  它是一章读一次的背景，不是每回合都要点的动作；留在中栏会把
                  真正的动作区（回合方案）挤到第 10 屏。 */}

              {/* 针对性提示：409 的具体原因（哪一拍重复了 / 版本已过期） */}
              {execHint && (
                <div style={{ background: "#241d10", border: "1px solid var(--warn)", borderRadius: "8px", padding: "12px 16px", marginBottom: "16px", display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: "12px" }}>
                  <div style={{ fontSize: "13px", color: "var(--accent)", lineHeight: 1.7 }}>{execHint}</div>
                  <button type="button" className="ghost small" onClick={() => setExecHint(null)}>
                    知道了
                  </button>
                </div>
              )}

              {/* 当前舞台搬到「待处理」之后、回合方案之前：它是选路的前提
                  （这一关的边界、出口、在走的钟），不是一条待办。 */}

              {/* 演出卡缺口：本章上场的角色缺外貌/声线时，正文里的写手会自己现编，
                  下一章就对不上。只提示、不阻断——就地可以补，补不上也照写。 */}
              {execCtx && (execCtx.performance_gaps?.length ?? 0) > 0 && (
                <div style={{ background: "var(--panel)", border: "1px solid var(--warn)", borderRadius: "8px", padding: "12px 16px", marginBottom: "16px" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: "12px" }}>
                    <div style={{ flex: "1 1 auto", minWidth: 0 }}>
                      <div style={{ fontSize: "14px", fontWeight: 600, color: "var(--warn)", marginBottom: "6px" }}>
                        🎭 本章上场角色的演出卡还缺
                      </div>
                      <div style={{ fontSize: "12px", color: "var(--text)", lineHeight: 1.8 }}>
                        {execCtx.performance_gaps!.map((g) => (
                          <div key={`${g.module}:${g.entity_id}`} style={{ overflowWrap: "anywhere" }}>
                            {g.name || g.entity_id}：{g.missing.join("、")}
                          </div>
                        ))}
                        <div style={{ color: "var(--muted)", marginTop: "4px" }}>
                          缺这些也能写，但正文会临场现编外观与口吻，后面几章容易对不上。
                          点右边一次补齐（只填空，不覆盖你已经写过的字）。
                        </div>
                      </div>
                    </div>
                    <button
                      type="button"
                      className="ghost small"
                      onClick={handlePrepareCast}
                      disabled={!!execBusy}
                      title="按本章上场清单补全外貌 / 口吻 / 地点感官 / 道具外观，只写空字段"
                      style={{ flex: "0 0 auto" }}
                    >
                      {execBusy === "cast" ? <Spinner label="补全中…" /> : "🎭 补齐演出卡"}
                    </button>
                  </div>
                </div>
              )}

              {/* 压力包与节拍账本已搬到右栏「对抗 / 进度」。它们回答的是
                  「这一章在和谁打、已经打过什么」，不是「现在该点哪个」。 */}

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

              {/* 当前舞台：三个方案是在这一关里挑路，不是在往同一个结局上赶。
                  放在动作区正上方——边界 / 出口 / 在走的钟是选路的前提。 */}
              {execCtx?.sandbox && <SandboxCard sandbox={execCtx.sandbox} />}

              {/* 选项区位置按"读到哪"决定，而不是固定一处：
                  - **第 1 回合还没写正文**：前面没有任何可读的东西，选项必须在上方，
                    否则一进页面看到的是一堆历史空卡片；
                  - **已经有写过的回合**：先让作者把上一拍读完，紧接着才是"接下来怎么走"。
                    读 → 选，不断裂。 */}
              {execCtx && !(execCtx.turn_history && execCtx.turn_history.length > 0) && (
                <OptionsDeck
                  execCtx={execCtx}
                  execBusy={execBusy}
                  selectedOptionId={selectedOptionId}
                  onSelect={setSelectedOptionId}
                  onRefreshOptions={handleRefreshOptions}
                  onSelectAndRender={handleSelectAndRender}
                />
              )}

              {streamStage && (
                <div
                  style={{
                    background: "rgba(163, 113, 247, 0.1)",
                    border: "1px solid rgba(163, 113, 247, 0.35)",
                    borderRadius: "8px",
                    padding: "10px 14px",
                    marginBottom: "14px",
                    display: "flex",
                    alignItems: "center",
                    gap: "10px",
                    fontSize: "13px",
                    color: "#d2a8ff",
                  }}
                >
                  <Spinner label={streamStage} />
                </div>
              )}

              {execCtx && execCtx.turn_history && execCtx.turn_history.length > 0 && (
                <div style={{ display: "flex", flexDirection: "column", gap: "16px", marginBottom: "20px" }}>
                  <div style={{ fontSize: "14px", fontWeight: 600, color: "var(--accent)" }}>
                    📖 本章轻演绎互动流 ({execCtx.turn_history.length} 个回合)
                  </div>
                  {execCtx.turn_history.map((th) => {
                    const invOps = th.state_deltas?.inventory_ops ?? [];
                    const charUpdates = th.state_deltas?.character_updates ?? [];
                    const relUpdates = th.state_deltas?.relationship_updates ?? [];
                    const knowGains = th.state_deltas?.knowledge_gains ?? [];
                    const hasBubbles =
                      invOps.length > 0 ||
                      charUpdates.length > 0 ||
                      relUpdates.length > 0 ||
                      knowGains.length > 0;

                    return (
                      <div key={th.turn_no} style={{ background: "var(--panel)", border: "1px solid var(--line)", borderRadius: "8px", padding: "16px" }}>
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", borderBottom: "1px solid var(--line-soft)", paddingBottom: "8px", marginBottom: "12px", gap: "8px", flexWrap: "wrap" }}>
                          <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                            <Badge tone="accent">第 {th.turn_no} 回合</Badge>
                            <b style={{ fontSize: "15px", color: "var(--accent)" }}>{th.selected_option?.title || `回合 ${th.turn_no}`}</b>
                            <span className="muted small">📍 {th.selected_option?.scene_location || "现场"}</span>
                          </div>
                          <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                            <span className="muted small">{th.word_count} 字</span>
                          </div>
                        </div>
                        {/* 这一拍真的碰到了什么。以前这个信息藏在选项的 state_deltas 里，
                            选前就剧透；现在只在结算之后，从 resolution 里读。 */}
                        {(th.fulfills_affordance_ids ?? []).length > 0 && (
                          <div style={{ fontSize: "12px", color: "var(--good)", marginBottom: "10px" }}>
                            🎯 <b>这一拍碰到：</b>{" "}
                            {(th.fulfills_affordance_ids ?? []).map((aid) => (
                              <span key={aid} title={`岔口 id：${aid}`} style={{ marginRight: "8px" }}>
                                {anchorLabelOf(aid)}
                              </span>
                            ))}
                          </div>
                        )}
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

                        {hasBubbles && (
                          <div style={{ display: "flex", flexWrap: "wrap", gap: "6px", marginTop: "12px", paddingTop: "10px", borderTop: "1px dashed var(--line-soft)" }}>
                            {invOps.map((op, i) => (
                              <span
                                key={`inv-${i}`}
                                style={{
                                  fontSize: "11px",
                                  padding: "2px 8px",
                                  borderRadius: "999px",
                                  background: op.action === "gain" ? "rgba(63, 185, 80, 0.14)" : "rgba(210, 153, 34, 0.14)",
                                  border: `1px solid ${op.action === "gain" ? "rgba(63, 185, 80, 0.4)" : "rgba(210, 153, 34, 0.4)"}`,
                                  color: op.action === "gain" ? "#7ee787" : "#e3b341",
                                }}
                              >
                                {op.action === "gain" ? "🎒 +获得" : op.action === "lose" ? "📤 -失去" : "🔧 使用"}：{op.item_name}
                              </span>
                            ))}
                            {relUpdates.map((rel, i) => (
                              <span
                                key={`rel-${i}`}
                                style={{
                                  fontSize: "11px",
                                  padding: "2px 8px",
                                  borderRadius: "999px",
                                  background: "rgba(163, 113, 247, 0.14)",
                                  border: "1px solid rgba(163, 113, 247, 0.4)",
                                  color: "#d2a8ff",
                                }}
                              >
                                💬 关系变化：{rel.new_dynamic || `${rel.character_ids.join("⇄")} (好感${rel.affinity_delta >= 0 ? "+" : ""}${rel.affinity_delta})`}
                              </span>
                            ))}
                            {charUpdates
                              .filter((cu) => cu.emotional_state || cu.status)
                              .map((cu, i) => (
                                <span
                                  key={`char-${i}`}
                                  style={{
                                    fontSize: "11px",
                                    padding: "2px 8px",
                                    borderRadius: "999px",
                                    background: "rgba(88, 166, 255, 0.12)",
                                    border: "1px solid rgba(88, 166, 255, 0.35)",
                                    color: "#79c0ff",
                                  }}
                                >
                                  🎭 {cu.character_id}：{cu.emotional_state || cu.status}
                                </span>
                              ))}
                            {knowGains.map((kg, i) => (
                              <span
                                key={`know-${i}`}
                                style={{
                                  fontSize: "11px",
                                  padding: "2px 8px",
                                  borderRadius: "999px",
                                  background: "rgba(201, 169, 107, 0.14)",
                                  border: "1px solid rgba(201, 169, 107, 0.4)",
                                  color: "#e3c78a",
                                }}
                              >
                                💡 情报：{kg.fact}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    );
                  })}

                  {/* 已写过回合时，选项区接在正文后面：上一拍刚读完，"接下来怎么走"
                      就在眼前，不必滚回页面顶部重新找路。风险浮层因此改向下弹。 */}
                  {execCtx && (
                    <OptionsDeck
                      execCtx={execCtx}
                      execBusy={execBusy}
                      selectedOptionId={selectedOptionId}
                      onSelect={setSelectedOptionId}
                      onRefreshOptions={handleRefreshOptions}
                      onSelectAndRender={handleSelectAndRender}
                      stakesSide="down"
                    />
                  )}

                  {/* 整章统筹成稿操作栏：支持「小说精修」与「原味实录」双模式 */}
                  {execCtx.status !== "finalized" && !execCtx.is_committed && (
                    <div
                      style={{
                        background: "var(--bg-soft)",
                        border: "1px solid var(--line)",
                        borderRadius: "8px",
                        padding: "12px 14px",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        flexWrap: "wrap",
                        gap: "10px",
                      }}
                    >
                      <div style={{ fontSize: "12px", color: "var(--muted)", lineHeight: 1.5 }}>
                        <b style={{ color: "var(--text)", fontSize: "13px" }}>🎬 整章成稿渲染</b>
                        <div>交互推演完成后，可按全局视角一次统稿出章（跨回合去重 + 打磨章末钩子）。</div>
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
                        <select
                          value={renderMode}
                          onChange={(e) => setRenderMode(e.target.value as "polish" | "verbatim_light")}
                          disabled={!!execBusy}
                          style={{ fontSize: "12px", padding: "5px 8px", borderRadius: "6px" }}
                        >
                          <option value="polish">✨ 小说精修模式（2500~2800字）</option>
                          <option value="verbatim_light">🎭 原味实录模式（保留轻演绎）</option>
                        </select>
                        <button
                          type="button"
                          className="primary small"
                          onClick={() => handleRenderChapterFromScenes(renderMode)}
                          disabled={!!execBusy}
                        >
                          {execBusy?.startsWith("render-chapter-") ? (
                            <Spinner label="整章渲染中…" />
                          ) : (
                            "📜 生成本章正文"
                          )}
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              )}

              {/* 复盘区：质量闸门 / 精修 / 终稿对账。默认收起——写第一场时这些
                  一个都用不上，却占了中栏将近一半高度；章节走到 turns_completed /
                  needs_human / finalized，或已有 review_result 时自动展开。 */}
              {execCtx && (
                <div style={{ marginBottom: 16 }}>
                  <button
                    type="button"
                    onClick={() => setReviewOpen((v) => !v)}
                    style={{
                      width: "100%",
                      display: "flex",
                      alignItems: "center",
                      gap: 10,
                      justifyContent: "space-between",
                      background: "var(--bg-soft)",
                      border: "1px solid var(--line)",
                      borderRadius: 8,
                      padding: "10px 14px",
                      cursor: "pointer",
                      color: "var(--text)",
                      fontSize: 14,
                      fontWeight: 600,
                      textAlign: "left",
                    }}
                  >
                    <span>🧾 复盘与交付 · 质量闸门 / 精修 / 终稿对账</span>
                    <span style={{ display: "flex", alignItems: "center", gap: 10, fontWeight: 400 }}>
                      <span className="muted small">{reviewSummary}</span>
                      <span style={{ color: "var(--accent)" }}>{reviewOpen ? "收起 ▴" : "展开 ▾"}</span>
                    </span>
                  </button>
                </div>
              )}

              {reviewOpen && (
                <>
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
                                  <b
                                    style={{ color: "var(--text)" }}
                                    title={`角色 id：${cr.character_id}`}
                                  >
                                    {nameOfCharacter(cr.character_id)}
                                  </b>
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
                                    [{item.action === "gain" ? "获得" : "消耗/失去"}] {nameOfCharacter(item.owner_character_id)}: {item.item_name}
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
                                    {nameOfCharacter(kg.character_id)}: {kg.fact}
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
                </>
              )}

            </div>
        </Card>
      </div>

      {/* ------------------------------------------------ 右栏：进度 / 局面 / 对抗 */}
      <aside className="desk-col desk-right">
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

        {/* 本章局面：这一章要论证什么、什么时候可以收、桌上摆着什么 */}
        {execCtx && <ChapterSituationCard execCtx={execCtx} />}

        {/* 对抗：对手 / 手段 / 代价 / 倒计时 / 已打过的牌 */}
        {execCtx && (
          <PressurePackCard
            pressure={execCtx.pressure}
            busy={execBusy === "pressure"}
            exhaustedFlag={!!execCtx.gate_detail?.pressure_exhausted}
            onRegenerate={handleRegeneratePressure}
          />
        )}

        {/* 进度：已经演过哪些拍（判重依据） */}
        {execCtx && <BeatsLedger beats={execCtx.beats} />}
      </aside>
    </div>
  );
}
