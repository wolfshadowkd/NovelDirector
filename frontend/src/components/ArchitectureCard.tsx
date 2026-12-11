import React from "react";
import type {
  ArchitectureBoundary,
  ArchitectureDocument,
  ArchitectureItem,
  ArchitectureStatus,
  ArchitectureThread,
} from "../types";
import { Badge, PANEL_STYLE } from "./ui";

/**
 * Narrative Architecture 的展示与确认（Stage 7）。
 *
 * 这一步定的是**全书结构**：故事由哪些线构成、怎么互相推动、谜题按什么层级
 * 揭、最后必须兑现什么。它不进状态库（不参与 `S_n = Genesis + Σ Delta_i`），
 * 但下游的黄金三章细纲是照着它写的。
 *
 * 所以这张卡要让作者在确认之前看见四件事：
 *
 * 1. 哪些是已确认事实（confirmed）、哪些是 AI 的候选设计（proposed）、
 *    哪些还没定（unknown）——把推断当事实是这一阶段最严重的错误；
 * 2. 主线有几条、各自的目标与**完成条件**——没有完成条件的主线写到一半会悬着；
 * 3. 谜题里哪些承诺「最终必须回答」——埋了不填就是烂尾；
 * 4. 哪些事作者还没决定（未决事项）——那是下一阶段不许替他拍板的清单。
 *
 * 界面刻意把 `unknown` 写成「未定」而不是留空：空白看起来像「没有」，
 * 而「没有」与「还没定」在写作时是完全不同的两件事。
 */

const CARD: React.CSSProperties = PANEL_STYLE;

const MUTED: React.CSSProperties = { color: "var(--muted)", fontSize: 11, lineHeight: 1.7 };
const BODY: React.CSSProperties = { color: "var(--text)", fontSize: 12, lineHeight: 1.7 };
const MONO: React.CSSProperties = {
  fontFamily: "ui-monospace, monospace",
  fontSize: 10,
  color: "var(--muted)",
};

const STATUS_LABEL: Record<ArchitectureStatus, { text: string; color: string }> = {
  confirmed: { text: "已确认", color: "var(--good)" },
  proposed: { text: "候选", color: "var(--warn)" },
  unknown: { text: "未定", color: "var(--muted)" },
};

const THREAD_LABEL: Record<string, { text: string; color: string }> = {
  main: { text: "主线", color: "#f778ba" },
  secondary: { text: "支线", color: "var(--accent)" },
  supporting: { text: "辅线", color: "var(--muted)" },
};

const INTERACTION_LABEL: Record<string, string> = {
  cause: "因果",
  conflict: "冲突",
  resource: "资源",
  information: "信息",
  character: "人物",
  other: "其他",
};

const BOUNDARY_LABEL: Record<string, { text: string; color: string }> = {
  required: { text: "必须", color: "var(--good)" },
  default: { text: "默认", color: "var(--warn)" },
  allowed: { text: "允许", color: "var(--accent)" },
  prohibited: { text: "禁止", color: "var(--bad)" },
  undecided: { text: "未定", color: "var(--muted)" },
};

const PRIORITY_LABEL: Record<string, { text: string; color: string }> = {
  high: { text: "高", color: "var(--bad)" },
  medium: { text: "中", color: "var(--warn)" },
  low: { text: "低", color: "var(--muted)" },
};

const VERDICT_LABEL: Record<string, { text: string; color: string }> = {
  pass: { text: "通过", color: "var(--good)" },
  warning: { text: "待深化", color: "var(--warn)" },
  fail: { text: "不通过", color: "var(--bad)" },
};

const VERDICT_FIELD: Record<string, string> = {
  contract_compliance: "契约一致",
  causal_coherence: "因果连贯",
  thread_coherence: "叙事线完整",
  mystery_coherence: "谜题自洽",
};

/**
 * 折叠状态的全局开关。`null` 表示「各节自己管自己」——作者点开哪节看哪节；
 * 一旦按下「展开全部」，就由这个 context 强制打开所有节，省得点十下。
 */
const ArchSectionOpenCtx = React.createContext<boolean | null>(null);

const Section: React.FC<{ title: string; hint?: string; children: React.ReactNode }> = ({
  title,
  hint,
  children,
}) => {
  const forced = React.useContext(ArchSectionOpenCtx);
  const [localOpen, setLocalOpen] = React.useState(false);
  const open = forced ?? localOpen;
  return (
    <div className="arch-section">
      <button
        type="button"
        className={`arch-section-head${open ? " is-open" : ""}`}
        onClick={() => setLocalOpen((v) => !v)}
      >
        <span className="arch-section-caret">{open ? "▾" : "▸"}</span>
        <span className="arch-section-title">{title}</span>
        {hint && <span className="arch-section-hint">{hint}</span>}
      </button>
      {open && <div className="arch-section-body">{children}</div>}
    </div>
  );
};

const Empty: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <div style={{ ...MUTED, color: "var(--muted)", fontSize: 12 }}>{children}</div>
);

/** 一条设计项：内容 + 可信度。`unknown` 明说「未定」，不留空。 */
const DesignLine: React.FC<{
  item: ArchitectureItem;
  prefix?: string;
  showStatus?: boolean;
}> = ({ item, prefix, showStatus = true }) => {
  const status = STATUS_LABEL[item.status] ?? STATUS_LABEL.unknown;
  return (
    <div
      style={{ ...BODY, display: "flex", gap: 6, alignItems: "baseline", flexWrap: "wrap" }}
    >
      {prefix && <span style={MONO}>{prefix}</span>}
      {item.content ? (
        <span>{item.content}</span>
      ) : (
        <span style={{ color: "var(--muted)" }}>未定</span>
      )}
      {showStatus && (
        <span style={{ color: status.color, fontSize: 10 }}>{status.text}</span>
      )}
    </div>
  );
};

const Field: React.FC<{ label: string; value: string | null; strong?: boolean }> = ({
  label,
  value,
  strong = false,
}) => (
  <div style={{ ...BODY, fontSize: strong ? 12 : 11, color: strong ? "var(--text)" : "var(--muted)" }}>
    <span style={{ color: "var(--muted)" }}>{label}：</span>
    {value ? value : <span style={{ color: "var(--muted)" }}>未定</span>}
  </div>
);

const ThreadBlock: React.FC<{ thread: ArchitectureThread }> = ({ thread }) => {
  const kind = THREAD_LABEL[thread.thread_type] ?? THREAD_LABEL.secondary;
  const status = STATUS_LABEL[thread.status] ?? STATUS_LABEL.unknown;
  return (
    <div
      style={{
        backgroundColor: "var(--panel)",
        border: "1px solid var(--line)",
        borderLeft: `3px solid ${kind.color}`,
        borderRadius: 6,
        padding: "8px 10px",
        marginBottom: 8,
      }}
    >
      <div style={{ display: "flex", gap: 8, alignItems: "baseline", flexWrap: "wrap" }}>
        <span style={{ ...BODY, fontWeight: 600 }}>{thread.name || thread.local_key}</span>
        <span style={{ color: kind.color, fontSize: 10 }}>{kind.text}</span>
        <span style={{ color: status.color, fontSize: 10 }}>{status.text}</span>
        <span style={{ flex: 1 }} />
        <span style={MONO}>{thread.local_key}</span>
      </div>
      <Field label="戏剧目标" value={thread.dramatic_goal} strong />
      <Field label="推动力" value={thread.driving_force} />
      <Field label="推进方式" value={thread.progression_pattern} />
      <Field label="完成条件" value={thread.completion_condition} strong />
      {thread.related_threads.length > 0 && (
        <div style={{ ...MUTED, fontSize: 10 }}>
          关联：<span style={MONO}>{thread.related_threads.join(" / ")}</span>
        </div>
      )}
    </div>
  );
};

const BoundaryLine: React.FC<{ boundary: ArchitectureBoundary }> = ({ boundary }) => {
  const label = BOUNDARY_LABEL[boundary.boundary_type] ?? BOUNDARY_LABEL.undecided;
  return (
    <div style={{ ...BODY, display: "flex", gap: 6, alignItems: "baseline", marginBottom: 3 }}>
      <span style={{ color: label.color, fontSize: 10, minWidth: 28 }}>{label.text}</span>
      <span>{boundary.description || "未定"}</span>
      {boundary.boundary_type === "default" && (
        <span style={{ ...MUTED, fontSize: 10 }}>（倾向，读者可走另一条路）</span>
      )}
    </div>
  );
};

export const ArchitectureCard: React.FC<{
  document: ArchitectureDocument;
  problems?: Array<{ field?: string; issue: string }>;
  characters?: Array<{ id?: string; character_id?: string; name: string }>;
  /** 确认草案。确认之后不再显示这个按钮。 */
  onConfirm?: () => void;
  busy?: boolean;
  /**
   * 嵌进 `StageBlock` 时只渲染内容，不渲染自己的标题头。
   *
   * 6A 与成书后的「叙事架构」页读的是同一份文档：外层已经给了标题与状态，
   * 卡片再写一遍「全书的叙事架构 / 只读」就是两层标题打架。
   */
  embedded?: boolean;
  /**
   * 默认只给摘要，正文（故事骨架 / 单元弧 / 叙事线 / 谜题 / 边界…）折叠在
   * 「展开完整架构」后面。
   *
   * 为什么需要：立项页的 6A 与成书后的「叙事架构」页渲染的是同一份文档、同一个
   * 组件，展开状态下等于同一张长卡出现两次。作者在 6A 真正要做的是「确认」，
   * 不是重读一遍几十屏细节；但完全不给他看也不行——确认一份没看过的设计，比
   * 重复展示更糟。所以默认收成摘要，想核对时一键摊开。
   */
  collapsible?: boolean;
}> = ({
  document,
  problems = [],
  characters = [],
  onConfirm,
  busy = false,
  embedded = false,
  collapsible = false,
}) => {
  const confirmed = document.design_status === "confirmed";
  /** null = 各节自己管；true/false = 全部展开/全部收起。 */
  const [expandAll, setExpandAll] = React.useState<boolean | null>(null);
  /** `collapsible` 时正文是否摊开。默认收起，只留摘要。 */
  const [bodyOpen, setBodyOpen] = React.useState(false);
  const showBody = !collapsible || bodyOpen;
  const threads = document.narrative_threads ?? [];
  const mainThreads = threads.filter((thread) => thread.thread_type === "main");
  const mysteries = document.mystery_architecture?.mysteries ?? [];
  const requiredMysteries = mysteries.filter((item) => item.final_answer_required);
  const validation = document.architecture_validation;
  const verdicts = [
    ["contract_compliance", validation?.contract_compliance],
    ["causal_coherence", validation?.causal_coherence],
    ["thread_coherence", validation?.thread_coherence],
    ["mystery_coherence", validation?.mystery_coherence],
  ] as const;

  const charMap: Record<string, string> = {};
  for (const c of characters) {
    const id = c.character_id || c.id;
    if (id && c.name) charMap[id] = c.name;
  }
  const getCharName = (id: string) => charMap[id] || id;

  return (
    <ArchSectionOpenCtx.Provider value={expandAll}>
    <div style={{ display: "grid", gap: 12 }}>
      {/* 头部：嵌进 StageBlock 时由外层承担标题与状态，避免两层标题；
          但 `collapsible` 需要摘要，所以那种情况仍要渲染头部。 */}
      {(!embedded || collapsible) && (
      <div
        style={{
          ...CARD,
          borderColor: confirmed ? "var(--good)" : "var(--warn)",
          boxShadow: confirmed ? "0 0 0 1px rgba(116, 191, 156, 0.200)" : "0 0 0 1px rgba(212, 169, 85, 0.200)",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <span
            style={{
              color: confirmed ? "var(--good)" : "var(--warn)",
              fontWeight: 600,
              fontSize: 13,
            }}
          >
            全书的叙事架构
          </span>
          {/* 「只读」只在没有确认入口时成立：6A 拿到的是一份待确认草案，
              给它盖「只读」的章等于告诉作者这份东西不能动。 */}
          {!onConfirm && <Badge tone="neutral">🔒 只读</Badge>}
          <span style={{ flex: 1 }} />
          {showBody && (
            <button
              type="button"
              className="ghost"
              style={{ fontSize: 11, padding: "2px 10px" }}
              onClick={() => setExpandAll((v) => (v === true ? false : true))}
            >
              {expandAll === true ? "全部收起" : "全部展开"}
            </button>
          )}
          {collapsible && (
            <button
              type="button"
              className="ghost"
              style={{ fontSize: 11, padding: "2px 10px" }}
              onClick={() => setBodyOpen((v) => !v)}
              aria-expanded={bodyOpen}
            >
              {bodyOpen ? "收起完整架构" : "展开完整架构"}
            </button>
          )}
          <Badge tone={confirmed ? "good" : "warn"}>
            {confirmed ? "架构已确认" : "架构草案"}
          </Badge>
          <Badge tone="neutral">v{document.schema_version}</Badge>
        </div>

        <div style={{ marginTop: 8, ...BODY, fontSize: 13 }}>
          {document.story_spine?.central_dramatic_question?.content || "（未定核心戏剧问题）"}
        </div>
        {document.metadata?.confirmed_at && (
          <div style={{ ...MUTED, marginTop: 2 }}>
            确认于 {new Date(document.metadata.confirmed_at).toLocaleString("zh-CN")}
          </div>
        )}

        <div style={{ display: "flex", gap: 14, flexWrap: "wrap", marginTop: 8, ...MUTED }}>
          <span>
            主线 <b style={{ color: "var(--text)" }}>{mainThreads.length}</b>
          </span>
          <span>
            叙事线 <b style={{ color: "var(--text)" }}>{threads.length}</b>
          </span>
          <span>
            谜题 <b style={{ color: "var(--text)" }}>{mysteries.length}</b>
            <span style={{ color: "var(--muted)" }}>（必答 {requiredMysteries.length}）</span>
          </span>
          <span>
            因果链 <b style={{ color: "var(--text)" }}>
              {document.story_spine?.core_causal_chain?.length ?? 0}
            </b>{" "}
            环
          </span>
          <span>
            未决 <b
              style={{
                color: document.unresolved_decisions?.length ? "var(--warn)" : "var(--good)",
              }}
            >
              {document.unresolved_decisions?.length ?? 0}
            </b>{" "}
            项
          </span>
        </div>

        {collapsible && !bodyOpen && (
          <div style={{ ...MUTED, marginTop: 6 }}>
            类型杠杆、幕、叙事线、谜题与边界条件的全量条目收在「展开完整架构」后面；
            建书后在「叙事架构」页可以随时回看同一份文档。
          </div>
        )}
      </div>
      )}

      {problems.length > 0 && (
        <div style={{ ...CARD, borderColor: "rgba(217, 124, 109, 0.333)" }}>
          <div style={{ ...MUTED, color: "var(--bad)", marginBottom: 4 }}>
            确定性自检（不阻断确认，但这几条会让后面几十章跟着错）
          </div>
          {problems.map((problem, index) => (
            <div key={`${problem.field}-${index}`} style={{ ...BODY, marginBottom: 4 }}>
              {problem.field && <span style={MONO}>{problem.field} </span>}
              {problem.issue}
            </div>
          ))}
        </div>
      )}

      {/* 正文：`collapsible` 时默认收起，只留上面的摘要与下面的确认入口。 */}
      {showBody && (
        <>
      {/* 故事骨架 */}
      <div style={CARD}>
        <Section title="故事骨架" hint="因果推进，不是事件罗列">
          <div style={{ ...MUTED, fontSize: 10, marginBottom: 4 }}>核心戏剧问题</div>
          <DesignLine item={document.story_spine.central_dramatic_question} />
          <div style={{ ...MUTED, fontSize: 10, marginTop: 8, marginBottom: 4 }}>
            因果链
          </div>
          {document.story_spine.core_causal_chain.length === 0 ? (
            <Empty>未记录</Empty>
          ) : (
            <div style={{ display: "grid", gap: 4 }}>
              {document.story_spine.core_causal_chain.map((step, index) => {
                const status = STATUS_LABEL[step.status] ?? STATUS_LABEL.unknown;
                return (
                  <div
                    key={step.local_key || index}
                    style={{
                      backgroundColor: "var(--panel)",
                      borderRadius: 6,
                      padding: "6px 8px",
                    }}
                  >
                    <div style={{ display: "flex", gap: 6, alignItems: "baseline" }}>
                      <span style={MONO}>{index + 1}</span>
                      <span style={{ ...BODY, flex: 1 }}>{step.content || "未定"}</span>
                      <span style={{ color: status.color, fontSize: 10 }}>{status.text}</span>
                    </div>
                    <div style={{ ...MUTED, fontSize: 10 }}>
                      {step.causal_role || "未写作用"}
                      {step.depends_on.length > 0 && (
                        <>
                          {" · 依赖 "}
                          <span style={MONO}>{step.depends_on.join("、")}</span>
                        </>
                      )}
                      <span style={{ marginLeft: 6, ...MONO }}>{step.local_key}</span>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
          <div style={{ marginTop: 8 }}>
            <div style={{ ...MUTED, fontSize: 10, marginBottom: 4 }}>推进逻辑</div>
            <DesignLine item={document.story_spine.progression_logic} />
          </div>
        </Section>
      </div>

      {/* 单元剧情弧切片 (Story Arcs) */}
      {Boolean(document.story_arcs && document.story_arcs.length > 0) && (
        <div style={{ ...CARD, borderColor: "rgba(201, 169, 107, 0.53)" }}>
          <Section
            title="幕（Story Arcs · 当前幕 + 升级层级）"
            hint="当前幕只写「要打通什么、此刻有什么可用、满足什么条件就算走完」；后续只给宏观压力方向，不排章数、不写解法"
          >
            <div style={{ display: "grid", gap: 10 }}>
              {document.story_arcs?.map((arc) => (
                <div
                  key={arc.arc_id}
                  style={{
                    backgroundColor: "var(--panel)",
                    border: "1px solid var(--line)",
                    borderRadius: 6,
                    padding: "10px 12px",
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
                    <strong style={{ color: "var(--accent)", fontSize: 13 }}>
                      {arc.arc_id}：{arc.arc_name}
                    </strong>
                    {arc.current ? (
                      <Badge tone="accent">当前幕</Badge>
                    ) : (
                      <Badge tone="neutral">升级层级 {arc.order_hint}</Badge>
                    )}
                  </div>
                  <div style={{ ...BODY, fontSize: 12, marginBottom: 4 }}>
                    <strong>要打通：</strong>{arc.arc_goal}
                  </div>
                  <div style={{ ...BODY, fontSize: 12, marginBottom: 4 }}>
                    <strong>核心张力：</strong>{arc.central_tension}
                  </div>
                  {arc.current && arc.entry_leverage.length > 0 && (
                    <div style={{ ...MUTED, fontSize: 11, marginBottom: 2 }}>
                      🧩 <strong>可用条件（怎么用由你决定）：</strong>
                      {arc.entry_leverage.join("；")}
                    </div>
                  )}
                  {arc.exit_conditions.length > 0 && (
                    <div style={{ ...MUTED, fontSize: 11, marginBottom: 2 }}>
                      🚪 <strong>{arc.current ? "幕的退出条件（满足其一即结束）：" : "走到这一档的状态条件："}</strong>
                      {arc.exit_conditions.join("；")}
                    </div>
                  )}
                  {arc.current && arc.soft_span?.max_chapters && (
                    <div style={{ ...MUTED, fontSize: 11, marginBottom: 2 }}>
                      ⏳ <strong>软时长：</strong>
                      {arc.soft_span.min_chapters ?? 0}~{arc.soft_span.max_chapters} 章（本幕节奏上限，不是全书预算）
                    </div>
                  )}
                  {arc.tone_and_relief_beat && (
                    <div style={{ ...MUTED, fontSize: 11, marginBottom: 2 }}>
                      🎭 <strong>调剂节拍：</strong>{arc.tone_and_relief_beat}
                    </div>
                  )}
                  {arc.exit_state_shift && (
                    <div style={{ ...MUTED, fontSize: 11 }}>
                      🔄 <strong>幕末位移：</strong>{arc.exit_state_shift}
                    </div>
                  )}
                </div>
              ))}
            </div>
          </Section>
        </div>
      )}

      {/* 外部压力升级时钟 (World Escalation Clock) */}
      {Boolean(document.world_escalation_clock && document.world_escalation_clock.length > 0) && (
        <div style={{ ...CARD, borderColor: "rgba(217, 124, 109, 0.400)" }}>
          <Section
            title="外部压力升级时钟（World Escalation Clock）"
            hint="独立于主角主观行动之外的外部危机自恶化机制，确保剧情不跑偏"
          >
            <div style={{ display: "grid", gap: 8 }}>
              {document.world_escalation_clock?.map((wc) => (
                <div
                  key={wc.clock_step}
                  style={{
                    backgroundColor: "var(--panel)",
                    padding: "8px 12px",
                    borderRadius: 6,
                    borderLeft: "3px solid var(--bad)",
                    fontSize: 11,
                  }}
                >
                  <div style={{ display: "flex", gap: 6, alignItems: "center", marginBottom: 2 }}>
                    <Badge tone="bad">Step {wc.clock_step}</Badge>
                    <strong style={{ color: "var(--text)" }}>{wc.pressure_source}</strong>
                  </div>
                  <div style={{ color: "var(--muted)" }}>
                    ⚠️ 倒逼影响：{wc.escalation_effect}
                  </div>
                </div>
              ))}
            </div>
          </Section>
        </div>
      )}

      {/* 人物阶段弧光 (Character Arcs) */}
      {Boolean(document.character_arcs && document.character_arcs.length > 0) && (
        <div style={{ ...CARD, borderColor: "rgba(201, 169, 107, 0.400)" }}>
          <Section
            title="人物阶段弧光（Character Arcs · 心理与行为蜕变链）"
            hint="分阶段设计心理/行为蜕变，为后续推演节点锚定人物成长"
          >
            <div style={{ display: "grid", gap: 12 }}>
              {document.character_arcs?.map((ca) => (
                <div
                  key={ca.character_id}
                  style={{
                    backgroundColor: "var(--panel)",
                    borderRadius: 6,
                    padding: "10px 12px",
                    border: "1px solid var(--line)",
                  }}
                >
                  <div style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 6, flexWrap: "wrap" }}>
                    <span style={{ fontWeight: 600, color: "var(--text)", fontSize: 13 }}>
                      👤 角色：{getCharName(ca.character_id)}
                    </span>
                    <span style={{ fontFamily: "monospace", fontSize: 11, color: "var(--muted)" }}>
                      ({ca.character_id})
                    </span>
                    <Badge tone="neutral">{ca.narrative_role}</Badge>
                  </div>
                  <div style={{ ...MUTED, fontSize: 11, marginBottom: 8 }}>
                    <strong>起点缺陷/行为惯性：</strong>{ca.starting_flaw_or_baseline}
                  </div>
                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    {ca.arc_stages.map((st, sIdx) => (
                      <div
                        key={st.stage_id || sIdx}
                        style={{
                          backgroundColor: "var(--bg)",
                          padding: "6px 10px",
                          borderRadius: 4,
                          borderLeft: "3px solid var(--accent)",
                          fontSize: 11,
                        }}
                      >
                        <div style={{ color: "var(--accent)", fontWeight: 600, marginBottom: 2 }}>
                          {st.stage_id} · {st.stage_name}
                        </div>
                        <div style={{ color: "var(--text)", marginBottom: 2 }}>
                          ⚡ <strong>触发催化：</strong>{st.trigger_event}
                        </div>
                        <div style={{ color: "var(--muted)" }}>
                          🔄 <strong>转变表现：</strong>{st.behavioral_and_emotional_shift}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          </Section>
        </div>
      )}

      {/* 叙事线 */}
      <div style={CARD}>
        <Section
          title="叙事线"
          hint="多条主线是并列关系：不能把其中一条降级成另一条的附属剧情"
        >
          {threads.length === 0 ? (
            <Empty>未记录</Empty>
          ) : (
            threads.map((thread) => (
              <ThreadBlock key={thread.local_key} thread={thread} />
            ))
          )}
        </Section>

        <Section title="线间交互" hint="没有交互的多条线只是并排的几个故事">
          {document.thread_interactions.length === 0 ? (
            <Empty>未记录</Empty>
          ) : (
            document.thread_interactions.map((item) => (
              <div key={item.local_key} style={{ ...BODY, marginBottom: 6 }}>
                <div style={{ display: "flex", gap: 6, alignItems: "baseline" }}>
                  <span style={MONO}>{item.threads.join(" × ")}</span>
                  <span style={{ color: "var(--accent)", fontSize: 10 }}>
                    {INTERACTION_LABEL[item.interaction_type] ?? item.interaction_type}
                  </span>
                </div>
                <div>{item.description || "未定"}</div>
                {item.dramatic_effect && (
                  <div style={{ ...MUTED, fontSize: 10 }}>作用：{item.dramatic_effect}</div>
                )}
              </div>
            ))
          )}
        </Section>
      </div>

      {/* 谜题 */}
      <div style={{ ...CARD, borderColor: "rgba(201, 169, 107, 0.267)" }}>
        <Section
          title="谜题架构"
          hint="读者认知 / 人物认知 / 客观真相必须分开：混起来就会出现「读者刚知道，人物已经在用」"
        >
          {document.mystery_architecture.core_mystery && (
            <div style={{ ...BODY, marginBottom: 8 }}>
              {document.mystery_architecture.core_mystery}
            </div>
          )}
          {mysteries.length === 0 ? (
            <Empty>未记录</Empty>
          ) : (
            mysteries.map((mystery) => (
              <div
                key={mystery.local_key}
                style={{
                  backgroundColor: "var(--panel)",
                  border: "1px solid var(--line)",
                  borderRadius: 6,
                  padding: "8px 10px",
                  marginBottom: 8,
                }}
              >
                <div style={{ display: "flex", gap: 8, alignItems: "baseline", flexWrap: "wrap" }}>
                  <span style={{ ...BODY, fontWeight: 600, flex: 1 }}>
                    {mystery.question || "未定"}
                  </span>
                  {mystery.final_answer_required && (
                    <Badge tone="bad">必须最终回答</Badge>
                  )}
                  <span style={MONO}>{mystery.local_key}</span>
                </div>
                {mystery.known_facts.length > 0 && (
                  <div style={{ ...MUTED, marginTop: 4 }}>
                    已知：{mystery.known_facts.join("；")}
                  </div>
                )}
                {mystery.unknowns.length > 0 && (
                  <div style={{ ...MUTED }}>
                    未知：{mystery.unknowns.join("；")}
                  </div>
                )}
                {mystery.dependencies.length > 0 && (
                  <div style={{ ...MUTED, fontSize: 10 }}>
                    关联谜题：<span style={MONO}>{mystery.dependencies.join("、")}</span>
                  </div>
                )}
                <div
                  style={{
                    borderLeft: "2px solid rgba(201, 169, 107, 0.333)",
                    paddingLeft: 8,
                    marginTop: 6,
                  }}
                >
                  <div style={{ ...BODY, fontSize: 11 }}>
                    开局可见异常：{mystery.initial_anomaly || "未定"}
                  </div>
                  <div style={{ ...MUTED, fontSize: 10 }}>
                    三层揭示剧本由「故事圣经」的 reveal_plan 负责，这里只登记读者此刻在想什么
                  </div>
                </div>
              </div>
            ))
          )}
          {document.mystery_architecture.information_policy?.description && (
            <div style={{ ...MUTED, marginTop: 4 }}>
              信息策略：{document.mystery_architecture.information_policy.description}
            </div>
          )}
        </Section>
      </div>

      {/* 人物 */}
      <div style={CARD}>
        <Section
          title="人物叙事功能"
          hint="落不到 Bible 人物上的 character_ref，下游绑不上真实人物行"
        >
          {document.character_architecture.length === 0 ? (
            <Empty>未记录</Empty>
          ) : (
            document.character_architecture.map((character) => {
              const status = STATUS_LABEL[character.status] ?? STATUS_LABEL.unknown;
              return (
                <div key={character.character_ref} style={{ marginBottom: 8 }}>
                  <div style={{ display: "flex", gap: 8, alignItems: "baseline" }}>
                    <span style={{ ...BODY, fontWeight: 600 }}>
                      {character.character_ref}
                    </span>
                    <span style={{ color: status.color, fontSize: 10 }}>{status.text}</span>
                  </div>
                  <Field label="叙事功能" value={character.narrative_role} strong />
                  <Field label="戏剧目标" value={character.dramatic_goal} />
                  <Field label="内部冲突" value={character.internal_conflict} />
                  <Field label="发展方向" value={character.development_direction} />
                  {character.relationship_dynamics.length > 0 && (
                    <Field
                      label="关系走向"
                      value={character.relationship_dynamics.join("；")}
                    />
                  )}
                  {character.story_function.length > 0 && (
                    <div style={{ ...MUTED, fontSize: 10 }}>
                      作用：{character.story_function.join("、")}
                    </div>
                  )}
                </div>
              );
            })
          )}
        </Section>
      </div>

      {/* 戏剧推进 */}
      <div style={CARD}>
        <Section title="冲突升级与回报" hint="没有铺垫的回报等于机械降神">
          <Field
            label="升级逻辑"
            value={document.dramatic_progression.escalation_logic}
            strong
          />
          {document.dramatic_progression.progression_dimensions.length > 0 && (
            <div style={{ marginTop: 6 }}>
              <div style={{ ...MUTED, fontSize: 10, marginBottom: 2 }}>推进维度</div>
              {document.dramatic_progression.progression_dimensions.map((item) => (
                <div key={item.dimension} style={{ ...BODY, fontSize: 11, marginBottom: 3 }}>
                  <span style={{ color: "var(--accent)" }}>{item.dimension}</span>
                  <span style={{ color: "var(--muted)" }}> · </span>
                  {item.progression || "未定"}
                </div>
              ))}
            </div>
          )}
          {document.dramatic_progression.payoff_strategy.length > 0 && (
            <div style={{ marginTop: 6 }}>
              <div style={{ ...MUTED, fontSize: 10, marginBottom: 2 }}>回报设计</div>
              {document.dramatic_progression.payoff_strategy.map((item) => (
                <div key={item.local_key} style={{ ...BODY, fontSize: 11, marginBottom: 4 }}>
                  <div>{item.payoff || "未定"}</div>
                  {item.required_setup.length > 0 && (
                    <div style={{ ...MUTED, fontSize: 10 }}>
                      需要先铺垫：{item.required_setup.join("；")}
                    </div>
                  )}
                  {item.emotional_effect && (
                    <div style={{ ...MUTED, fontSize: 10 }}>
                      情绪效果：{item.emotional_effect}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
          <Field label="防重复" value={document.dramatic_progression.repetition_control} />
        </Section>
      </div>

      {/* 结局要求 */}
      <div style={{ ...CARD, borderColor: "rgba(217, 124, 109, 0.267)" }}>
        <Section
          title="结局要求"
          hint="这一阶段只能定义「必须解决什么」，不能替作者决定结局"
        >
          <div style={{ ...MUTED, fontSize: 10, marginBottom: 4 }}>必须回答的问题</div>
          {document.ending_requirements.required_resolutions.length === 0 ? (
            <Empty>未记录</Empty>
          ) : (
            document.ending_requirements.required_resolutions.map((item, index) => (
              <div key={`${item.question}-${index}`} style={{ ...BODY, marginBottom: 4 }}>
                <div>· {item.question || "未定"}</div>
                {item.resolution_requirement && (
                  <div style={{ ...MUTED, fontSize: 10, paddingLeft: 10 }}>
                    标准：{item.resolution_requirement}
                  </div>
                )}
              </div>
            ))
          )}
          <div style={{ ...MUTED, fontSize: 10, marginTop: 8, marginBottom: 4 }}>
            结局边界
          </div>
          {document.ending_requirements.outcome_boundaries.length === 0 ? (
            <Empty>未记录</Empty>
          ) : (
            document.ending_requirements.outcome_boundaries.map((item, index) => (
              <BoundaryLine key={`${item.description}-${index}`} boundary={item} />
            ))
          )}
          <div style={{ marginTop: 8 }}>
            <div style={{ ...MUTED, fontSize: 10, marginBottom: 4 }}>整体取向</div>
            <DesignLine item={document.ending_requirements.ending_direction} />
          </div>
        </Section>
      </div>

      {/* 未决事项 */}
      <div style={{ ...CARD, borderColor: "rgba(212, 169, 85, 0.267)" }}>
        <div style={{ ...MUTED, color: "var(--warn)", marginBottom: 4 }}>
          仍需你决定的事 —— 不是失败清单，是「下一步必须先问作者什么」
        </div>
        {document.unresolved_decisions.length === 0 ? (
          <Empty>没有未决事项</Empty>
        ) : (
          document.unresolved_decisions.map((item, index) => {
            const priority = PRIORITY_LABEL[item.decision_priority] ?? PRIORITY_LABEL.medium;
            return (
              <div key={`${item.question}-${index}`} style={{ ...BODY, marginBottom: 6 }}>
                <div style={{ display: "flex", gap: 6, alignItems: "baseline" }}>
                  <span style={{ color: priority.color, fontSize: 10, minWidth: 16 }}>
                    {priority.text}
                  </span>
                  <span>{item.question}</span>
                </div>
                {item.impact && (
                  <div style={{ ...MUTED, fontSize: 10, paddingLeft: 22 }}>
                    影响：{item.impact}
                  </div>
                )}
              </div>
            );
          })
        )}
        <div style={{ ...MUTED, marginTop: 8, color: "var(--muted)" }}>
          确认之后，下一步生成黄金三章细纲时会把这些当作「不许替你拍板」的清单：
          细纲里不会给出这些问题的答案。
        </div>
      </div>

      {/* 自评 */}
      <div style={CARD}>
        <div style={{ ...MUTED, marginBottom: 6 }}>结构自评</div>
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fill, minmax(140px, 1fr))",
            gap: 6,
          }}
        >
          {verdicts.map(([key, verdict]) => {
            const label = VERDICT_LABEL[verdict] ?? VERDICT_LABEL.warning;
            return (
              <div
                key={key}
                style={{
                  backgroundColor: "var(--panel)",
                  border: "1px solid var(--line)",
                  borderRadius: 6,
                  padding: "6px 8px",
                }}
              >
                <div style={{ ...MONO, color: "var(--muted)" }}>{VERDICT_FIELD[key] ?? key}</div>
                <div style={{ color: label.color, fontSize: 11 }}>{label.text}</div>
              </div>
            );
          })}
        </div>
        {validation?.missing_dependencies?.length > 0 && (
          <div style={{ ...MUTED, marginTop: 8 }}>
            后续设计前必须补齐：
            {validation.missing_dependencies.join("；")}
          </div>
        )}
        {validation?.issues?.length > 0 && (
          <div style={{ ...MUTED, marginTop: 6 }}>
            {validation.issues.map((issue, index) => (
              <div key={index}>· {issue}</div>
            ))}
          </div>
        )}
      </div>
        </>
      )}

      {!confirmed && onConfirm && (
        <div
          style={{ ...CARD, display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}
        >
          <button
            className="primary"
            onClick={onConfirm}
            disabled={busy}
            style={{ padding: "6px 16px" }}
          >
            就按这份架构写下去
          </button>
          <span style={{ ...MUTED, flex: 1, minWidth: 220 }}>
            确认后这份架构成为后续细纲与 Core Bible 的依据，不能再被新草案覆盖；
            要改只能开修订版本。未决事项会原样传给下一阶段，不会被自动补全。
          </span>
        </div>
      )}
    </div>
    </ArchSectionOpenCtx.Provider>
  );
};

/** 卡片之外也要用：草稿里那份是不是一份可渲染的叙事架构。 */
export function isArchitectureDocument(value: unknown): value is ArchitectureDocument {
  if (!value || typeof value !== "object") return false;
  const record = value as Record<string, unknown>;
  return Array.isArray(record.narrative_threads) && !!record.story_spine;
}
