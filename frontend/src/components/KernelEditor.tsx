import React from "react";
import type { KernelOpenQuestion, KernelPayoff, KernelPendingDecision, StoryKernel } from "../types";
import { EditableFieldCard } from "./EditableFieldCard";
import { Badge } from "./ui";

/**
 * Story Kernel 的编辑表单（定稿版）。
 *
 * 文档是纯值的：这里改的就是最终会被下游读取的业务值，没有逐字段的状态徽标。
 * 唯一的状态是文档级的 `lifecycle_status`，由服务端在「保存 / 确认」时写。
 */

const INPUT: React.CSSProperties = {
  width: "100%",
  background: "var(--bg)",
  border: "1px solid var(--line)",
  borderRadius: 6,
  color: "var(--text)",
  fontSize: 13,
  lineHeight: 1.6,
  padding: "6px 10px",
  boxSizing: "border-box",
  fontFamily: "inherit",
  resize: "vertical",
};

const LABEL: React.CSSProperties = { fontSize: 12, color: "var(--muted)", fontWeight: 500 };
const HINT: React.CSSProperties = { fontSize: 11, color: "var(--muted)", marginTop: 3, lineHeight: 1.4 };
const SECTION: React.CSSProperties = {
  fontSize: 13,
  color: "var(--text)",
  fontWeight: 600,
  marginBottom: 12,
  display: "flex",
  alignItems: "center",
  gap: 8,
  borderBottom: "1px solid var(--line-soft)",
  paddingBottom: 6,
};
const CARD: React.CSSProperties = {
  backgroundColor: "var(--panel)",
  border: "1px solid var(--line)",
  borderRadius: 8,
  padding: "14px 16px",
  marginBottom: 14,
};
const ROW: React.CSSProperties = { display: "flex", gap: 6, alignItems: "center" };

/** 列表条目右侧的删除按钮 */
const REMOVE_BUTTON: React.CSSProperties = {
  padding: "3px 6px",
  fontSize: 11,
  color: "var(--bad)",
  border: "1px solid rgba(217, 124, 109, 0.200)",
  borderRadius: 4,
  background: "transparent",
  cursor: "pointer",
  flexShrink: 0,
};

/** 旧草稿（三段式 / 缺字段）读进来时收敛成纯值，避免整页读 undefined 崩掉。 */
const asText = (value: unknown): string => {
  if (typeof value === "string") return value;
  if (value && typeof value === "object" && "value" in value) {
    const inner = (value as { value?: unknown }).value;
    return typeof inner === "string" ? inner : "";
  }
  return "";
};

const asStrings = (value: unknown): string[] =>
  Array.isArray(value) ? value.map(asText).filter((item) => item.length > 0) : [];

const asPayoffs = (value: unknown): KernelPayoff[] => {
  if (!Array.isArray(value)) return [];
  const out: KernelPayoff[] = [];
  for (let i = 0; i < value.length; i++) {
    const item = value[i];
    if (!item || typeof item !== "object") continue;
    const record = item as Record<string, unknown>;
    const payoff = asText(record.payoff);
    if (!payoff) continue;
    const cat = asText(record.category).toLowerCase();
    const category: KernelPayoff["category"] =
      cat === "plot" || cat === "mystery" || cat === "character" || cat === "emotional" || cat === "genre"
        ? cat
        : "plot";
    out.push({
      payoff_id: asText(record.payoff_id) || `p${i + 1}`,
      payoff,
      category,
      reader_expectation: asText(record.reader_expectation) || `期待看到${payoff}`,
      completion_criteria: asStrings(record.completion_criteria).length > 0
        ? asStrings(record.completion_criteria)
        : [`实现${payoff}`],
    });
  }
  return out;
};

const asOpenQuestions = (value: unknown): KernelOpenQuestion[] => {
  if (!Array.isArray(value)) return [];
  const out: KernelOpenQuestion[] = [];
  for (let i = 0; i < value.length; i++) {
    const item = value[i];
    if (!item || typeof item !== "object") continue;
    const record = item as Record<string, unknown>;
    const question = asText(record.question);
    const reason = asText(record.reason);
    if (!question && !reason) continue;
    const imp = asText(record.importance).toLowerCase();
    const importance: "high" | "medium" | "low" =
      imp === "high" || imp === "medium" || imp === "low" ? imp : "medium";
    out.push({
      question_id: asText(record.question_id) || `q${i + 1}`,
      question: question || reason,
      importance,
      reason: reason || "留待后续阶段明确",
      related_fields: asStrings(record.related_fields),
    });
  }
  return out;
};

const asDecisions = (value: unknown): KernelPendingDecision[] => {
  if (!Array.isArray(value)) return [];
  return value
    .map((item) => {
      if (!item || typeof item !== "object") return null;
      const record = item as Record<string, unknown>;
      const field = asText(record.field);
      const reason = asText(record.reason);
      return field && reason ? { field, reason } : null;
    })
    .filter((item): item is KernelPendingDecision => item !== null);
};

const blankKernel = (): StoryKernel => ({
  kernel_version: "1.0",
  lifecycle_status: "draft",
  story_identity: {
    title: null,
    primary_genre: "",
    secondary_genres: [],
    narrative_mechanisms: [],
    narrative_tone: [],
  },
  story_premise: "",
  protagonist_core: {
    role: "",
    primary_goal: "",
    core_motivation: "",
    stakes: "",
  },
  central_conflict: "",
  dramatic_question: "",
  narrative_engine: {
    core_mechanism: "",
    progression_mechanism: "",
    escalation_mechanism: "",
  },
  reader_promise: {
    core_experience: "",
    emotional_experience: "",
  },
  core_payoffs: [],
  resolution_direction: null,
  ending_direction: null,
  creative_boundaries: { must_preserve: [], must_avoid: [] },
  open_questions: [],
  pending_decisions: [],
});

const TextField: React.FC<{
  label: string;
  value: string;
  onChange: (value: string) => void;
  multiline?: boolean;
  rows?: number;
  hint?: string;
  placeholder?: string;
  maxLength?: number;
  style?: React.CSSProperties;
}> = ({
  label,
  value,
  onChange,
  multiline = false,
  rows = 2,
  hint,
  placeholder,
  maxLength = 300,
  style,
}) => (
  <div style={{ marginBottom: 8, ...style }}>
    <div style={{ ...LABEL, marginBottom: 4 }}>{label}</div>
    {multiline ? (
      <textarea
        rows={rows}
        maxLength={maxLength}
        style={INPUT}
        value={value}
        placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
      />
    ) : (
      <input
        style={INPUT}
        maxLength={maxLength}
        value={value}
        placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
      />
    )}
    {hint && <div style={HINT}>{hint}</div>}
  </div>
);

/** 一组纯值字符串：可改、可加、可删。 */
const ListEditor: React.FC<{
  label?: string;
  hint?: string;
  items: string[];
  onChange: (items: string[]) => void;
  placeholder?: string;
  badge?: React.ReactNode;
  /** 单条内容偏长（如特殊叙事机制）时用多行输入，否则单行只看得见前半句。 */
  itemRows?: number;
}> = ({ label, hint, items, onChange, placeholder, badge, itemRows }) => (
  <div style={{ marginBottom: label ? 8 : 2 }}>
    {label && (
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
        <div style={{ ...LABEL, marginBottom: 0 }}>{label}</div>
        {badge}
      </div>
    )}
    {items.length === 0 && (
      <div style={{ ...HINT, marginBottom: 6, fontStyle: "italic" }}>（暂无条目）</div>
    )}
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      {items.map((item, index) => (
        <div key={`item-${index}`} style={ROW}>
          {itemRows ? (
            <textarea
              rows={itemRows}
              style={{ ...INPUT, padding: "5px 8px", fontSize: 12 }}
              value={item}
              placeholder={placeholder}
              onChange={(e) => {
                const next = [...items];
                next[index] = e.target.value;
                onChange(next);
              }}
            />
          ) : (
            <input
              style={{ ...INPUT, padding: "5px 8px", fontSize: 12 }}
              value={item}
              placeholder={placeholder}
              onChange={(e) => {
                const next = [...items];
                next[index] = e.target.value;
                onChange(next);
              }}
            />
          )}
          <button
            type="button"
            className="ghost"
            style={REMOVE_BUTTON}
            title="删除此条"
            onClick={() => onChange(items.filter((_, i) => i !== index))}
          >
            ✕
          </button>
        </div>
      ))}
    </div>
    <button
      type="button"
      className="ghost"
      style={{
        padding: "3px 8px",
        fontSize: 11,
        color: "var(--accent)",
        border: "1px dashed rgba(201, 169, 107, 0.267)",
        borderRadius: 4,
        marginTop: 6,
        cursor: "pointer",
        background: "transparent",
      }}
      onClick={() => onChange([...items, ""])}
    >
      + 添加一条
    </button>
    {hint && <div style={HINT}>{hint}</div>}
  </div>
);

export const KernelEditor: React.FC<{
  kernel: StoryKernel;
  onChange: (kernel: StoryKernel) => void;
  projectId?: string;
  fieldSources?: Record<string, "user_input" | "user_edited">;
  workingVersion?: number;
  onRefreshEnvelope?: () => void;
}> = ({
  kernel: incoming,
  onChange,
  projectId,
  fieldSources = {},
  workingVersion = 1,
  onRefreshEnvelope,
}) => {
  const blank = blankKernel();
  const identity = incoming.story_identity ?? blank.story_identity;
  const core = incoming.protagonist_core ?? blank.protagonist_core;
  const engine = incoming.narrative_engine ?? blank.narrative_engine;
  const promise = incoming.reader_promise ?? blank.reader_promise;
  const boundaries = incoming.creative_boundaries ?? blank.creative_boundaries;

  const rawPayoffs = incoming.core_payoffs ?? promise.core_payoffs;

  const kernel: StoryKernel = {
    ...blank,
    ...incoming,
    kernel_version: incoming.kernel_version || "1.0",
    lifecycle_status:
      incoming.lifecycle_status === "confirmed" ? "confirmed" : "draft",
    story_identity: {
      title: asText(identity.title) || null,
      primary_genre: asText(identity.primary_genre),
      secondary_genres: asStrings(identity.secondary_genres),
      narrative_mechanisms: asStrings(identity.narrative_mechanisms),
      narrative_tone: asStrings(identity.narrative_tone),
      tone_execution: asText(identity.tone_execution),
    },
    story_premise: asText(incoming.story_premise),
    protagonist_core: {
      role: asText(core.role),
      temperament: asText(core.temperament),
      primary_goal: asText(core.primary_goal),
      core_motivation: asText(core.core_motivation),
      stakes: asText(core.stakes),
    },
    central_conflict: asText(incoming.central_conflict),
    dramatic_question: asText(incoming.dramatic_question),
    narrative_engine: {
      core_mechanism: asText(engine.core_mechanism),
      progression_mechanism: asText(engine.progression_mechanism),
      escalation_mechanism: asText(engine.escalation_mechanism),
    },
    reader_promise: {
      core_experience: asText(promise.core_experience),
      emotional_experience: asText(promise.emotional_experience || promise.emotional_arc),
    },
    core_payoffs: asPayoffs(rawPayoffs),
    resolution_direction: asText(incoming.resolution_direction) || null,
    ending_direction: asText(incoming.ending_direction) || null,
    creative_boundaries: {
      must_preserve: asStrings(boundaries.must_preserve),
      must_avoid: asStrings(boundaries.must_avoid),
    },
    open_questions: asOpenQuestions(incoming.open_questions ?? incoming.pending_decisions),
    pending_decisions: asDecisions(incoming.pending_decisions),
  };

  const set = <K extends keyof StoryKernel>(key: K, value: StoryKernel[K]) =>
    onChange({ ...kernel, [key]: value });

  const setIdentity = <K extends keyof StoryKernel["story_identity"]>(
    key: K,
    value: StoryKernel["story_identity"][K],
  ) => set("story_identity", { ...kernel.story_identity, [key]: value });

  const setCore = <K extends keyof StoryKernel["protagonist_core"]>(
    key: K,
    value: StoryKernel["protagonist_core"][K],
  ) => set("protagonist_core", { ...kernel.protagonist_core, [key]: value });

  const setEngine = <K extends keyof StoryKernel["narrative_engine"]>(
    key: K,
    value: StoryKernel["narrative_engine"][K],
  ) => set("narrative_engine", { ...kernel.narrative_engine, [key]: value });

  const setPromise = <K extends keyof StoryKernel["reader_promise"]>(
    key: K,
    value: StoryKernel["reader_promise"][K],
  ) => set("reader_promise", { ...kernel.reader_promise, [key]: value });

  const setBoundaries = <K extends keyof StoryKernel["creative_boundaries"]>(
    key: K,
    value: StoryKernel["creative_boundaries"][K],
  ) => set("creative_boundaries", { ...kernel.creative_boundaries, [key]: value });

  const patchPayoff = (index: number, patch: Partial<KernelPayoff>) => {
    const next = kernel.core_payoffs.map((item, i) =>
      i === index ? { ...item, ...patch } : item,
    );
    onChange({ ...kernel, core_payoffs: next });
  };

  const patchQuestion = (index: number, patch: Partial<KernelOpenQuestion>) => {
    const list = kernel.open_questions ?? [];
    const next = list.map((item, i) =>
      i === index ? { ...item, ...patch } : item,
    );
    onChange({ ...kernel, open_questions: next });
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {/* 1. 作品身份与题材调性 */}
      <div style={CARD}>
        <div style={SECTION}>
          <span>🏷️ 作品身份与题材调性</span>
          <Badge tone="accent">✎ 可编辑</Badge>
          <span style={{ fontSize: 11, color: "var(--muted)", fontWeight: "normal", marginLeft: "auto" }}>
            书名、核心题材、复合元素与风格基调
          </span>
        </div>

        {/* Row 1: 书名 (1fr) + 主题材 (1fr) 居中等宽分布 */}
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 14, marginBottom: 12 }}>
          {projectId ? (
            <>
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="story_identity.title"
                label="小说书名"
                value={kernel.story_identity.title ?? ""}
                sourceType={fieldSources["story_identity.title"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                hint="AI 自动推演（无冒号），支持随时修改或清空"
                onChange={(val) => setIdentity("title", val.trim() ? val : null)}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
              />
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="story_identity.primary_genre"
                label="主要题材"
                value={kernel.story_identity.primary_genre ?? ""}
                sourceType={fieldSources["story_identity.primary_genre"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                onChange={(val) => setIdentity("primary_genre", val)}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
              />
            </>
          ) : (
            <>
              <TextField
                label="书名"
                value={kernel.story_identity.title ?? ""}
                placeholder="AI 自动推演（无冒号），支持手动清空"
                hint="AI 自动推演生成，支持随时修改或清空"
                maxLength={120}
                onChange={(value) => setIdentity("title", value.trim() ? value : null)}
                style={{ marginBottom: 0 }}
              />
              <TextField
                label="主要题材"
                value={kernel.story_identity.primary_genre ?? ""}
                maxLength={60}
                onChange={(value) => setIdentity("primary_genre", value)}
                style={{ marginBottom: 0 }}
              />
            </>
          )}
        </div>

        {/* Row 2: 辅助题材 (1/3) + 特殊叙事机制 (1/3) + 叙事风格与基调 (1/3) */}
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))", gap: 12 }}>
          {projectId ? (
            <>
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="story_identity.secondary_genres"
                label="辅助题材 / 复合元素"
                value={kernel.story_identity.secondary_genres}
                sourceType={fieldSources["story_identity.secondary_genres"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
                onCancel={(original) => setIdentity("secondary_genres", original)}
                customEditor={
                  <ListEditor
                    items={kernel.story_identity.secondary_genres}
                    placeholder="如：时间循环、赛博朋克"
                    onChange={(items) => setIdentity("secondary_genres", items)}
                  />
                }
              />
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="story_identity.narrative_mechanisms"
                label="特殊叙事机制"
                value={kernel.story_identity.narrative_mechanisms ?? []}
                sourceType={fieldSources["story_identity.narrative_mechanisms"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
                onCancel={(original) => setIdentity("narrative_mechanisms", original)}
                customEditor={
                  <ListEditor
                    items={kernel.story_identity.narrative_mechanisms ?? []}
                    placeholder="如：无限流、双线叙事"
                    itemRows={2}
                    onChange={(items) => setIdentity("narrative_mechanisms", items)}
                  />
                }
              />
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="story_identity.narrative_tone"
                label="叙事风格与情感基调"
                value={kernel.story_identity.narrative_tone}
                sourceType={fieldSources["story_identity.narrative_tone"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
                onCancel={(original) => setIdentity("narrative_tone", original)}
                customEditor={
                  <ListEditor
                    items={kernel.story_identity.narrative_tone}
                    placeholder="如：黑色幽默、冷峻硬核"
                    onChange={(items) => setIdentity("narrative_tone", items)}
                  />
                }
              />
            </>
          ) : (
            <>
              <ListEditor
                label="辅助题材 / 复合元素"
                items={kernel.story_identity.secondary_genres}
                placeholder="如：时间循环、赛博朋克"
                onChange={(items) => setIdentity("secondary_genres", items)}
              />
              <ListEditor
                label="特殊叙事机制"
                items={kernel.story_identity.narrative_mechanisms ?? []}
                placeholder="如：无限流、双线叙事"
                itemRows={2}
                onChange={(items) => setIdentity("narrative_mechanisms", items)}
              />
              <ListEditor
                label="叙事风格与情感基调"
                items={kernel.story_identity.narrative_tone}
                placeholder="如：黑色幽默、冷峻硬核"
                onChange={(items) => setIdentity("narrative_tone", items)}
              />
            </>
          )}
        </div>
      </div>

      {/* 2. 故事核心前提与悬念动力 */}
      <div style={CARD}>
        <div style={SECTION}>
          <span>🎯 故事核心前提与悬念动力</span>
          <Badge tone="accent">✎ 可编辑</Badge>
          <span style={{ fontSize: 11, color: "var(--muted)", fontWeight: "normal", marginLeft: "auto" }}>
            一句话核心设定、全书对抗焦点与终极悬念
          </span>
        </div>

        {/* 顶部通栏：故事核心前提 */}
        <div style={{ marginBottom: 12 }}>
          {projectId ? (
            <EditableFieldCard
              projectId={projectId}
              docType="kernel"
              fieldPath="story_premise"
              label="一句话故事核心前提（起因 + 核心机制 + 核心困局）"
              value={kernel.story_premise}
              sourceType={fieldSources["story_premise"]}
              isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
              workingVersion={workingVersion}
              multiline
              rows={3}
              hint="完整概括故事核心前提，绝对忠实原文事实"
              onChange={(val) => set("story_premise", val)}
              onUpdated={onRefreshEnvelope}
              style={{ marginBottom: 0 }}
            />
          ) : (
            <TextField
              label="一句话故事核心前提（起因 + 核心机制 + 核心困局）"
              value={kernel.story_premise}
              multiline
              rows={3}
              maxLength={500}
              hint="完整概括故事核心前提，绝对忠实原文事实"
              onChange={(value) => set("story_premise", value)}
              style={{ marginBottom: 0 }}
            />
          )}
        </div>

        {/* 下方双列：矛盾焦点 vs 核心悬念问句 */}
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          {projectId ? (
            <>
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="central_conflict"
                label="贯穿全书的核心对抗双方与矛盾焦点"
                value={kernel.central_conflict ?? ""}
                sourceType={fieldSources["central_conflict"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                multiline
                rows={3}
                onChange={(val) => set("central_conflict", val)}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
              />
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="dramatic_question"
                label="全书核心悬念问句（牵引追更的终极问题）"
                value={kernel.dramatic_question ?? ""}
                sourceType={fieldSources["dramatic_question"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                multiline
                rows={3}
                onChange={(val) => set("dramatic_question", val)}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
              />
            </>
          ) : (
            <>
              <TextField
                label="贯穿全书的核心对抗双方与矛盾焦点"
                value={kernel.central_conflict ?? ""}
                multiline
                rows={3}
                onChange={(value) => set("central_conflict", value)}
                style={{ marginBottom: 0 }}
              />
              <TextField
                label="全书核心悬念问句（牵引追更的终极问题）"
                value={kernel.dramatic_question ?? ""}
                multiline
                rows={3}
                onChange={(value) => set("dramatic_question", value)}
                style={{ marginBottom: 0 }}
              />
            </>
          )}
        </div>
      </div>

      {/* 3. 主角核心设定档案 (2x2 Grid) */}
      <div style={CARD}>
        <div style={SECTION}>
          <span>👤 主角核心设定档案</span>
          <Badge tone="accent">✎ 可编辑</Badge>
          <span style={{ fontSize: 11, color: "var(--muted)", fontWeight: "normal", marginLeft: "auto" }}>
            开局定位、主线行动目标、深层动机与失败代价
          </span>
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          {projectId ? (
            <>
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="protagonist_core.role"
                label="主角身份定位（开局定位）"
                value={kernel.protagonist_core.role ?? ""}
                sourceType={fieldSources["protagonist_core.role"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                onChange={(val) => setCore("role", val)}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
              />
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="protagonist_core.primary_goal"
                label="主角贯穿全书主线的核心行动目标"
                value={kernel.protagonist_core.primary_goal ?? ""}
                sourceType={fieldSources["protagonist_core.primary_goal"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                onChange={(val) => setCore("primary_goal", val)}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
              />
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="protagonist_core.core_motivation"
                label="主角深层动机（支持手动修改或清空）"
                value={kernel.protagonist_core.core_motivation ?? ""}
                sourceType={fieldSources["protagonist_core.core_motivation"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                onChange={(val) => setCore("core_motivation", val)}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
              />
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="protagonist_core.stakes"
                label="失去 / 失败的核心代价"
                value={kernel.protagonist_core.stakes ?? ""}
                sourceType={fieldSources["protagonist_core.stakes"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                hint="成败涉及的核心利害关系，不得虚构宏观危机"
                onChange={(val) => setCore("stakes", val)}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
              />
            </>
          ) : (
            <>
              <TextField
                label="主角身份定位（开局定位）"
                value={kernel.protagonist_core.role ?? ""}
                onChange={(value) => setCore("role", value)}
                style={{ marginBottom: 0 }}
              />
              <TextField
                label="贯穿全书主线的核心行动目标"
                value={kernel.protagonist_core.primary_goal ?? ""}
                onChange={(value) => setCore("primary_goal", value)}
                style={{ marginBottom: 0 }}
              />
              <TextField
                label="主角深层动机（支持手动修改或清空）"
                value={kernel.protagonist_core.core_motivation ?? ""}
                placeholder="AI 已自动推演，支持手动修改或清空"
                onChange={(value) => setCore("core_motivation", value.trim() ? value : null)}
                style={{ marginBottom: 0 }}
              />
              <TextField
                label="失去 / 失败的核心代价"
                value={kernel.protagonist_core.stakes ?? ""}
                hint="成败涉及的核心利害关系，不得虚构宏观危机"
                onChange={(value) => setCore("stakes", value)}
                style={{ marginBottom: 0 }}
              />
            </>
          )}
        </div>
      </div>

      {/* 4. 叙事运转引擎 (3 Columns) */}
      <div style={CARD}>
        <div style={SECTION}>
          <span>⚙️ 叙事运转引擎</span>
          <Badge tone="accent">✎ 可编辑</Badge>
          <span style={{ fontSize: 11, color: "var(--muted)", fontWeight: "normal", marginLeft: "auto" }}>
            基础规则运作、推进驱动与危机升级三支柱
          </span>
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: 12 }}>
          {projectId ? (
            <>
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="narrative_engine.core_mechanism"
                label="基础机制（运转规则）"
                value={kernel.narrative_engine.core_mechanism ?? ""}
                sourceType={fieldSources["narrative_engine.core_mechanism"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                multiline
                rows={3}
                hint="持续产生剧情的基本规则与运作模式"
                onChange={(val) => setEngine("core_mechanism", val)}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
              />
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="narrative_engine.progression_mechanism"
                label="推进机制（驱动动力）"
                value={kernel.narrative_engine.progression_mechanism ?? ""}
                sourceType={fieldSources["narrative_engine.progression_mechanism"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                multiline
                rows={3}
                hint="信息、行动、关系或局势推进方式"
                onChange={(val) => setEngine("progression_mechanism", val)}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
              />
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="narrative_engine.escalation_mechanism"
                label="升级机制（压力提升）"
                value={kernel.narrative_engine.escalation_mechanism ?? ""}
                sourceType={fieldSources["narrative_engine.escalation_mechanism"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                multiline
                rows={3}
                hint="危机加深、阻力升级、代价提高机制"
                onChange={(val) => setEngine("escalation_mechanism", val)}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
              />
            </>
          ) : (
            <>
              <TextField
                label="基础机制（运转规则）"
                value={kernel.narrative_engine.core_mechanism ?? ""}
                multiline
                rows={3}
                hint="持续产生剧情的基本规则与运作模式"
                onChange={(value) => setEngine("core_mechanism", value)}
                style={{ marginBottom: 0 }}
              />
              <TextField
                label="推进机制（驱动动力）"
                value={kernel.narrative_engine.progression_mechanism ?? ""}
                multiline
                rows={3}
                hint="信息、行动、关系或局势推进方式"
                onChange={(value) => setEngine("progression_mechanism", value)}
                style={{ marginBottom: 0 }}
              />
              <TextField
                label="升级机制（压力提升）"
                value={kernel.narrative_engine.escalation_mechanism ?? ""}
                multiline
                rows={3}
                hint="危机加深、阻力升级、代价提高机制"
                onChange={(value) => setEngine("escalation_mechanism", value)}
                style={{ marginBottom: 0 }}
              />
            </>
          )}
        </div>
      </div>

      {/* 5. 读者承诺与情绪体验 (2 Columns) */}
      <div style={CARD}>
        <div style={SECTION}>
          <span>✨ 读者承诺与情绪体验</span>
          <Badge tone="accent">✎ 可编辑</Badge>
          <span style={{ fontSize: 11, color: "var(--muted)", fontWeight: "normal", marginLeft: "auto" }}>
            核心体感爽点与情绪曲线张力
          </span>
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          {projectId ? (
            <>
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="reader_promise.core_experience"
                label="主导阅读体验（核心爽点）"
                value={kernel.reader_promise.core_experience ?? ""}
                sourceType={fieldSources["reader_promise.core_experience"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                multiline
                rows={3}
                hint="读者持续获得的主导阅读体感与爽点"
                onChange={(val) => setPromise("core_experience", val)}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
              />
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="reader_promise.emotional_experience"
                label="情绪体验与情感基调"
                value={kernel.reader_promise.emotional_experience ?? ""}
                sourceType={fieldSources["reader_promise.emotional_experience"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                multiline
                rows={3}
                hint="阅读情绪曲线与情感基调体验，支持修改或清空"
                onChange={(val) => setPromise("emotional_experience", val.trim() ? val : null)}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
              />
            </>
          ) : (
            <>
              <TextField
                label="主导阅读体验（核心爽点）"
                value={kernel.reader_promise.core_experience ?? ""}
                multiline
                rows={3}
                hint="读者持续获得的主导阅读体感与爽点"
                onChange={(value) => setPromise("core_experience", value)}
                style={{ marginBottom: 0 }}
              />
              <TextField
                label="情绪体验与情感基调"
                value={kernel.reader_promise.emotional_experience ?? ""}
                multiline
                rows={3}
                placeholder="AI 已自动推演，支持手动修改或清空"
                hint="阅读情绪曲线与情感基调体验，支持修改或清空"
                onChange={(value) => setPromise("emotional_experience", value.trim() ? value : null)}
                style={{ marginBottom: 0 }}
              />
            </>
          )}
        </div>
      </div>

      {/* 6. 核心戏剧回报 (Core Payoffs) */}
      <div style={CARD}>
        <div style={SECTION}>
          <span>🎁 核心戏剧回报模式清单</span>
          <Badge tone="accent">✎ 可编辑</Badge>
          <span style={{ fontSize: 11, color: "var(--muted)", fontWeight: "normal", marginLeft: "auto" }}>
            2~4 项阶段性爽点、揭秘与高光验收标准
          </span>
        </div>
        {projectId ? (
          <EditableFieldCard
            projectId={projectId}
            docType="kernel"
            fieldPath="core_payoffs"
            label="核心戏剧回报模式列表（2~4项）"
            value={kernel.core_payoffs}
            sourceType={fieldSources["core_payoffs"]}
            isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
            workingVersion={workingVersion}
            hint="根据全书规模与题材推演的核心戏剧回报，支持作者手动修改、增删或点击 ✨ AI调整 重新定向推演"
            onUpdated={onRefreshEnvelope}
            style={{ marginBottom: 0 }}
            renderView={
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {kernel.core_payoffs.length === 0 && (
                  <div style={{ fontSize: 12, color: "var(--muted)", fontStyle: "italic", padding: "6px 8px" }}>
                    （暂无戏剧回报条目，点击进入编辑添加）
                  </div>
                )}
                {kernel.core_payoffs.map((item, index) => (
                  <div
                    key={`view-payoff-${index}`}
                    style={{
                      border: "1px solid var(--line-soft)",
                      borderRadius: 6,
                      padding: "8px 12px",
                      backgroundColor: "rgba(14, 15, 17, 0.400)",
                      display: "grid",
                      gridTemplateColumns: "1fr 1fr",
                      gap: 12,
                    }}
                  >
                    <div>
                      <div style={{ display: "flex", alignItems: "center", gap: 6, marginBottom: 4 }}>
                        <span style={{ fontSize: 12, fontWeight: 600, color: "var(--accent)" }}>
                          回报 {item.payoff_id || `p${index + 1}`}
                        </span>
                        <span style={{ fontSize: 10, color: "var(--muted)", backgroundColor: "var(--panel-2)", padding: "1px 6px", borderRadius: 3 }}>
                          {item.category}
                        </span>
                      </div>
                      <div style={{ fontSize: 13, color: "var(--text)", lineHeight: 1.5 }}>
                        {item.payoff || "（未填写具体回报模式）"}
                      </div>
                      {item.reader_expectation && (
                        <div style={{ fontSize: 11, color: "var(--muted)", marginTop: 4 }}>
                          🎯 读者期待：{item.reader_expectation}
                        </div>
                      )}
                    </div>
                    <div>
                      <div style={{ fontSize: 11, color: "var(--muted)", marginBottom: 4 }}>验收标准：</div>
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                        {(item.completion_criteria ?? []).length === 0 ? (
                          <span style={{ fontSize: 11, color: "var(--muted)" }}>（无）</span>
                        ) : (
                          (item.completion_criteria ?? []).map((c, cIdx) => (
                            <span
                              key={cIdx}
                              style={{
                                backgroundColor: "var(--panel-2)",
                                border: "1px solid var(--line)",
                                borderRadius: 4,
                                padding: "1px 6px",
                                fontSize: 11,
                                color: "var(--text)",
                              }}
                            >
                              ✓ {c}
                            </span>
                          ))
                        )}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            }
            onCancel={(original) => set("core_payoffs", original)}
            customEditor={
              <div>
                {kernel.core_payoffs.map((item, index) => (
                  <div
                    key={`payoff-${index}`}
                    style={{
                      border: "1px solid var(--line-soft)",
                      borderRadius: 6,
                      padding: "10px 14px",
                      marginBottom: 10,
                      backgroundColor: "var(--bg)",
                    }}
                  >
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        marginBottom: 8,
                        borderBottom: "1px solid var(--line-soft)",
                        paddingBottom: 4,
                      }}
                    >
                      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                        <span style={{ fontSize: 12, fontWeight: 600, color: "var(--accent)" }}>
                          回报 {item.payoff_id || `p${index + 1}`}
                        </span>
                        <span style={{ fontSize: 11, color: "var(--muted)" }}>
                          [{item.category}]
                        </span>
                      </div>
                      <button
                        type="button"
                        className="ghost"
                        style={{ padding: "2px 8px", fontSize: 11, color: "var(--bad)" }}
                        onClick={() =>
                          onChange({
                            ...kernel,
                            core_payoffs: kernel.core_payoffs.filter((_, i) => i !== index),
                          })
                        }
                      >
                        删除
                      </button>
                    </div>

                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
                      <div>
                        <TextField
                          label="具体回报模式"
                          value={item.payoff}
                          multiline
                          rows={2}
                          onChange={(value) => patchPayoff(index, { payoff: value })}
                        />
                        <TextField
                          label="前置调动的读者期待"
                          value={item.reader_expectation ?? ""}
                          onChange={(value) => patchPayoff(index, { reader_expectation: value })}
                        />
                      </div>
                      <div>
                        <div style={{ marginBottom: 8 }}>
                          <div style={{ ...LABEL, marginBottom: 4 }}>回报类型</div>
                          <select
                            style={INPUT}
                            value={item.category}
                            onChange={(e) =>
                              patchPayoff(index, {
                                category: e.target.value as KernelPayoff["category"],
                              })
                            }
                          >
                            <option value="plot">plot · 情节反转/破局</option>
                            <option value="mystery">mystery · 悬念揭晓/解谜</option>
                            <option value="character">character · 人物高光/蜕变</option>
                            <option value="emotional">emotional · 情感宣泄/释然</option>
                            <option value="genre">genre · 题材爽点/特质</option>
                          </select>
                        </div>
                        <ListEditor
                          label="验收标准（1~3条）"
                          items={item.completion_criteria ?? []}
                          placeholder="如：解除危机、获得核心线索"
                          onChange={(items) => patchPayoff(index, { completion_criteria: items })}
                        />
                      </div>
                    </div>
                  </div>
                ))}
                <button
                  type="button"
                  className="ghost"
                  style={{
                    padding: "4px 12px",
                    fontSize: 12,
                    color: "var(--accent)",
                    border: "1px dashed rgba(201, 169, 107, 0.267)",
                    borderRadius: 4,
                  }}
                  onClick={() =>
                    onChange({
                      ...kernel,
                      core_payoffs: [
                        ...kernel.core_payoffs,
                        {
                          payoff_id: `p${kernel.core_payoffs.length + 1}`,
                          payoff: "",
                          category: "plot",
                          reader_expectation: "",
                          completion_criteria: [""],
                        },
                      ],
                    })
                  }
                >
                  + 加一条回报
                </button>
              </div>
            }
          />
        ) : (
          <div>
            {kernel.core_payoffs.map((item, index) => (
              <div
                key={`payoff-${index}`}
                style={{
                  border: "1px solid var(--line-soft)",
                  borderRadius: 6,
                  padding: "10px 14px",
                  marginBottom: 10,
                  backgroundColor: "var(--bg)",
                }}
              >
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    marginBottom: 8,
                    borderBottom: "1px solid var(--line-soft)",
                    paddingBottom: 4,
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <span style={{ fontSize: 12, fontWeight: 600, color: "var(--accent)" }}>
                      回报 {item.payoff_id || `p${index + 1}`}
                    </span>
                    <span style={{ fontSize: 11, color: "var(--muted)" }}>
                      [{item.category}]
                    </span>
                  </div>
                  <button
                    type="button"
                    className="ghost"
                    style={{ padding: "2px 8px", fontSize: 11, color: "var(--bad)" }}
                    onClick={() =>
                      onChange({
                        ...kernel,
                        core_payoffs: kernel.core_payoffs.filter((_, i) => i !== index),
                      })
                    }
                  >
                    删除
                  </button>
                </div>

                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
                  <div>
                    <TextField
                      label="具体回报模式"
                      value={item.payoff}
                      multiline
                      rows={2}
                      onChange={(value) => patchPayoff(index, { payoff: value })}
                    />
                    <TextField
                      label="前置调动的读者期待"
                      value={item.reader_expectation ?? ""}
                      onChange={(value) => patchPayoff(index, { reader_expectation: value })}
                    />
                  </div>
                  <div>
                    <div style={{ marginBottom: 8 }}>
                      <div style={{ ...LABEL, marginBottom: 4 }}>回报类型</div>
                      <select
                        style={INPUT}
                        value={item.category}
                        onChange={(e) =>
                          patchPayoff(index, {
                            category: e.target.value as KernelPayoff["category"],
                          })
                        }
                      >
                        <option value="plot">plot · 情节反转/破局</option>
                        <option value="mystery">mystery · 悬念揭晓/解谜</option>
                        <option value="character">character · 人物高光/蜕变</option>
                        <option value="emotional">emotional · 情感宣泄/释然</option>
                        <option value="genre">genre · 题材爽点/特质</option>
                      </select>
                    </div>
                    <ListEditor
                      label="验收标准（1~3条）"
                      items={item.completion_criteria ?? []}
                      placeholder="如：解除危机、获得核心线索"
                      onChange={(items) => patchPayoff(index, { completion_criteria: items })}
                    />
                  </div>
                </div>
              </div>
            ))}
            <button
              type="button"
              className="ghost"
              style={{
                padding: "4px 12px",
                fontSize: 12,
                color: "var(--accent)",
                border: "1px dashed rgba(201, 169, 107, 0.267)",
                borderRadius: 4,
              }}
              onClick={() =>
                onChange({
                  ...kernel,
                  core_payoffs: [
                    ...kernel.core_payoffs,
                    {
                      payoff_id: `p${kernel.core_payoffs.length + 1}`,
                      payoff: "",
                      category: "plot",
                      reader_expectation: "",
                      completion_criteria: [""],
                    },
                  ],
                })
              }
            >
              + 加一条回报
            </button>
          </div>
        )}
      </div>

      {/* 7. 矛盾破局与终局走向 (2 Columns) */}
      <div style={CARD}>
        <div style={SECTION}>
          <span>🏁 矛盾破局与终局走向</span>
          <Badge tone="accent">✎ 可编辑</Badge>
          <span style={{ fontSize: 11, color: "var(--muted)", fontWeight: "normal", marginLeft: "auto" }}>
            全书核心矛盾破局路径与结局情感落点
          </span>
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          {projectId ? (
            <>
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="resolution_direction"
                label="核心矛盾破局与解决方向"
                value={kernel.resolution_direction ?? ""}
                sourceType={fieldSources["resolution_direction"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                multiline
                rows={3}
                emptyText="未定（留待后续阶段决定）"
                hint="核心矛盾破局路径，支持手动修改或清空"
                onChange={(val) => set("resolution_direction", val.trim() ? val : null)}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
              />
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="ending_direction"
                label="全书结局走向与终局情感落点"
                value={kernel.ending_direction ?? ""}
                sourceType={fieldSources["ending_direction"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                multiline
                rows={3}
                emptyText="未定（留待后续阶段决定）"
                hint="全书结局走向与情感落点，支持手动修改或清空"
                onChange={(val) => set("ending_direction", val.trim() ? val : null)}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
              />
            </>
          ) : (
            <>
              <TextField
                label="核心矛盾破局与解决方向"
                value={kernel.resolution_direction ?? ""}
                multiline
                rows={3}
                placeholder="能从核心机制推出方向时自动填上；未填表示留待后续阶段决定"
                hint="核心矛盾破局路径，支持手动修改或清空"
                onChange={(value) => set("resolution_direction", value.trim() ? value : null)}
                style={{ marginBottom: 0 }}
              />
              <TextField
                label="全书结局走向与终局情感落点"
                value={kernel.ending_direction ?? ""}
                multiline
                rows={3}
                placeholder="短篇/中篇会给出方向；长篇未定可以留空，留到架构阶段再定"
                hint="全书结局走向与情感落点，支持手动修改或清空"
                onChange={(value) => set("ending_direction", value.trim() ? value : null)}
                style={{ marginBottom: 0 }}
              />
            </>
          )}
        </div>
      </div>

      {/* 8. 创作边界与硬护栏 (2 Columns) */}
      <div style={CARD}>
        <div style={SECTION}>
          <span>🛡️ 创作边界与硬护栏</span>
          <Badge tone="accent">✎ 可编辑</Badge>
          <span style={{ fontSize: 11, color: "var(--muted)", fontWeight: "normal", marginLeft: "auto" }}>
            不可篡改的核心事实（左）与严格禁止的创作雷区（右）
          </span>
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          {projectId ? (
            <>
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="creative_boundaries.must_preserve"
                label="📌 必须保留（原文硬边界·不可篡改）"
                value={kernel.creative_boundaries.must_preserve}
                sourceType={fieldSources["creative_boundaries.must_preserve"]}
                protectedField
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                hint="忠实于用户原始事实与指令，AI 绝不篡改"
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
                onCancel={(original) => setBoundaries("must_preserve", original)}
                customEditor={
                  <ListEditor
                    items={kernel.creative_boundaries.must_preserve}
                    onChange={(items) => setBoundaries("must_preserve", items)}
                  />
                }
              />
              <EditableFieldCard
                projectId={projectId}
                docType="kernel"
                fieldPath="creative_boundaries.must_avoid"
                label="🚫 必须避免（创作雷区·避坑禁区）"
                value={kernel.creative_boundaries.must_avoid}
                sourceType={fieldSources["creative_boundaries.must_avoid"]}
                isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
                workingVersion={workingVersion}
                hint="作者明确禁止的雷区与避坑毒点"
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
                onCancel={(original) => setBoundaries("must_avoid", original)}
                customEditor={
                  <ListEditor
                    items={kernel.creative_boundaries.must_avoid}
                    onChange={(items) => setBoundaries("must_avoid", items)}
                  />
                }
              />
            </>
          ) : (
            <>
              <ListEditor
                label="📌 必须保留（原文硬边界·不可篡改）"
                hint="忠实于用户原始事实与指令，AI 绝不篡改"
                items={kernel.creative_boundaries.must_preserve}
                onChange={(items) => setBoundaries("must_preserve", items)}
              />
              <ListEditor
                label="🚫 必须避免（创作雷区·避坑禁区）"
                hint="作者明确禁止的雷区与避坑毒点"
                items={kernel.creative_boundaries.must_avoid}
                onChange={(items) => setBoundaries("must_avoid", items)}
              />
            </>
          )}
        </div>
      </div>

      {/* 9. 关键未知问题 (Open Questions - Responsive 2-Col Grid) */}
      <div style={CARD}>
        <div style={SECTION}>
          <span>❓ 关键未知问题 (Open Questions)</span>
          <Badge tone="accent">✎ 可编辑</Badge>
          <span style={{ fontSize: 11, color: "var(--muted)", fontWeight: "normal", marginLeft: "auto" }}>
            影响后续世界观与架构的关键留白事项
          </span>
        </div>
        {projectId ? (
          <EditableFieldCard
            projectId={projectId}
            docType="kernel"
            fieldPath="open_questions"
            label="关键未知问题列表（Open Questions）"
            value={kernel.open_questions}
            sourceType={fieldSources["open_questions"]}
            isConfirmedDoc={kernel.lifecycle_status === "confirmed"}
            workingVersion={workingVersion}
            hint="影响后续架构的关键未知事项，保持留白并标注重要程度。支持手动增删修改或点击 ✨ AI调整"
            onUpdated={onRefreshEnvelope}
            style={{ marginBottom: 0 }}
            renderView={
              <div>
                {(kernel.open_questions ?? []).length === 0 && (
                  <div style={{ fontSize: 12, color: "var(--muted)", fontStyle: "italic", padding: "6px 8px" }}>
                    （暂无关键未知问题，全书核心要素均已确立）
                  </div>
                )}
                <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))", gap: 10 }}>
                  {(kernel.open_questions ?? []).map((item, index) => {
                    const badgeColor =
                      item.importance === "high" ? "var(--bad)" : item.importance === "medium" ? "var(--warn)" : "var(--muted)";
                    const badgeText =
                      item.importance === "high" ? "🔴 核心" : item.importance === "medium" ? "🟡 中等" : "⚪ 次要";
                    return (
                      <div
                        key={`view-q-${index}`}
                        style={{
                          border: "1px solid var(--line-soft)",
                          borderRadius: 6,
                          padding: "8px 12px",
                          backgroundColor: "rgba(14, 15, 17, 0.400)",
                        }}
                      >
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
                          <span style={{ fontSize: 12, fontWeight: 600, color: "var(--accent)" }}>
                            问题 {item.question_id || `q${index + 1}`}
                          </span>
                          <span style={{ fontSize: 10, color: badgeColor, border: `1px solid ${badgeColor}44`, padding: "1px 6px", borderRadius: 3 }}>
                            {badgeText}
                          </span>
                        </div>
                        <div style={{ fontSize: 13, color: "var(--text)", lineHeight: 1.5, marginBottom: 4 }}>
                          {item.question || "（未填写具体问题）"}
                        </div>
                        {item.reason && (
                          <div style={{ fontSize: 11, color: "var(--muted)", marginBottom: 4 }}>
                            留白原因：{item.reason}
                          </div>
                        )}
                        {(item.related_fields ?? []).length > 0 && (
                          <div style={{ display: "flex", flexWrap: "wrap", gap: 4, marginTop: 4 }}>
                            {(item.related_fields ?? []).map((rf, rfIdx) => (
                              <span
                                key={rfIdx}
                                style={{
                                  backgroundColor: "var(--panel)",
                                  border: "1px solid var(--line)",
                                  borderRadius: 3,
                                  padding: "1px 6px",
                                  fontSize: 10,
                                  color: "var(--good)",
                                  fontFamily: "monospace",
                                }}
                              >
                                {rf}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            }
            onCancel={(original) => set("open_questions", original)}
            customEditor={
              <div>
                {(kernel.open_questions ?? []).length === 0 && (
                  <div style={{ fontSize: 12, color: "var(--muted)", marginBottom: 8, fontStyle: "italic" }}>
                    （暂无关键未知问题，全书核心要素均已确立）
                  </div>
                )}
                <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))", gap: 10 }}>
                  {(kernel.open_questions ?? []).map((item, index) => (
                    <div
                      key={`question-${index}`}
                      style={{
                        border: "1px solid var(--line-soft)",
                        borderRadius: 6,
                        padding: "10px 12px",
                        backgroundColor: "var(--bg)",
                      }}
                    >
                      <div
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          marginBottom: 8,
                          borderBottom: "1px solid var(--line-soft)",
                          paddingBottom: 4,
                        }}
                      >
                        <span style={{ fontSize: 12, fontWeight: 600, color: "var(--accent)" }}>
                          问题 {item.question_id || `q${index + 1}`}
                        </span>
                        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                          <select
                            style={{ ...INPUT, width: "auto", padding: "2px 6px", fontSize: 11 }}
                            value={item.importance}
                            onChange={(e) =>
                              patchQuestion(index, {
                                importance: e.target.value as "high" | "medium" | "low",
                              })
                            }
                          >
                            <option value="high">🔴 high (核心)</option>
                            <option value="medium">🟡 medium (中等)</option>
                            <option value="low">⚪ low (次要)</option>
                          </select>
                          <button
                            type="button"
                            className="ghost"
                            style={{ padding: "2px 6px", fontSize: 11, color: "var(--bad)" }}
                            onClick={() =>
                              onChange({
                                ...kernel,
                                open_questions: (kernel.open_questions ?? []).filter((_, i) => i !== index),
                              })
                            }
                          >
                            删除
                          </button>
                        </div>
                      </div>
                      <TextField
                        label="待明确的关键问题"
                        value={item.question}
                        onChange={(value) => patchQuestion(index, { question: value })}
                      />
                      <TextField
                        label="留白原因（为何此时不宜拍板）"
                        value={item.reason}
                        multiline
                        rows={2}
                        onChange={(value) => patchQuestion(index, { reason: value })}
                      />
                      <ListEditor
                        label="涉及的字段"
                        items={item.related_fields ?? []}
                        placeholder="如：narrative_engine.core_mechanism"
                        onChange={(fields) => patchQuestion(index, { related_fields: fields })}
                      />
                    </div>
                  ))}
                </div>
                <button
                  type="button"
                  className="ghost"
                  style={{
                    padding: "4px 12px",
                    fontSize: 12,
                    color: "var(--accent)",
                    border: "1px dashed rgba(201, 169, 107, 0.267)",
                    borderRadius: 4,
                    marginTop: 10,
                  }}
                  onClick={() =>
                    onChange({
                      ...kernel,
                      open_questions: [
                        ...(kernel.open_questions ?? []),
                        {
                          question_id: `q${(kernel.open_questions ?? []).length + 1}`,
                          question: "",
                          importance: "medium",
                          reason: "",
                          related_fields: [],
                        },
                      ],
                    })
                  }
                >
                  + 加一个关键问题
                </button>
              </div>
            }
          />
        ) : (
          <div>
            {(kernel.open_questions ?? []).length === 0 && (
              <div style={{ fontSize: 12, color: "var(--muted)", marginBottom: 8, fontStyle: "italic" }}>
                （暂无关键未知问题，全书核心要素均已确立）
              </div>
            )}
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))", gap: 10 }}>
              {(kernel.open_questions ?? []).map((item, index) => (
                <div
                  key={`question-${index}`}
                  style={{
                    border: "1px solid var(--line-soft)",
                    borderRadius: 6,
                    padding: "10px 12px",
                    backgroundColor: "var(--bg)",
                  }}
                >
                  <div
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      marginBottom: 8,
                      borderBottom: "1px solid var(--line-soft)",
                      paddingBottom: 4,
                    }}
                  >
                    <span style={{ fontSize: 12, fontWeight: 600, color: "var(--accent)" }}>
                      问题 {item.question_id || `q${index + 1}`}
                    </span>
                    <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      <select
                        style={{ ...INPUT, width: "auto", padding: "2px 6px", fontSize: 11 }}
                        value={item.importance}
                        onChange={(e) =>
                          patchQuestion(index, {
                            importance: e.target.value as "high" | "medium" | "low",
                          })
                        }
                      >
                        <option value="high">🔴 high (核心)</option>
                        <option value="medium">🟡 medium (中等)</option>
                        <option value="low">⚪ low (次要)</option>
                      </select>
                      <button
                        type="button"
                        className="ghost"
                        style={{ padding: "2px 6px", fontSize: 11, color: "var(--bad)" }}
                        onClick={() =>
                          onChange({
                            ...kernel,
                            open_questions: (kernel.open_questions ?? []).filter((_, i) => i !== index),
                          })
                        }
                      >
                        删除
                      </button>
                    </div>
                  </div>
                  <TextField
                    label="待明确的关键问题"
                    value={item.question}
                    onChange={(value) => patchQuestion(index, { question: value })}
                  />
                  <TextField
                    label="留白原因（为何此时不宜拍板）"
                    value={item.reason}
                    multiline
                    rows={2}
                    onChange={(value) => patchQuestion(index, { reason: value })}
                  />
                  <ListEditor
                    label="涉及的字段"
                    items={item.related_fields ?? []}
                    placeholder="如：narrative_engine.core_mechanism"
                    onChange={(fields) => patchQuestion(index, { related_fields: fields })}
                  />
                </div>
              ))}
            </div>
            <button
              type="button"
              className="ghost"
              style={{
                padding: "4px 12px",
                fontSize: 12,
                color: "var(--accent)",
                border: "1px dashed rgba(201, 169, 107, 0.267)",
                borderRadius: 4,
                marginTop: 10,
              }}
              onClick={() =>
                onChange({
                  ...kernel,
                  open_questions: [
                    ...(kernel.open_questions ?? []),
                    {
                      question_id: `q${(kernel.open_questions ?? []).length + 1}`,
                      question: "",
                      importance: "medium",
                      reason: "",
                      related_fields: [],
                    },
                  ],
                })
              }
            >
              + 加一个关键问题
            </button>
          </div>
        )}
      </div>

      <div style={{ fontSize: 11, color: "var(--muted)", textAlign: "center", marginTop: 4 }}>
        Story Kernel 作为全书最底层的核心源头，为后续世界设定、人物关系、叙事架构和正文创作提供唯一不变的硬依据。
      </div>
    </div>
  );
};
