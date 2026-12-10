import React, { useEffect, useRef, useState } from "react";
import type { DocType, FieldControlType, RevisionPreview } from "../types";
import { Badge } from "./ui";
import { api } from "../api";

const toText = (v: any): string => {
  if (typeof v === "string") return v;
  if (v === null || v === undefined) return "";
  return JSON.stringify(v);
};

/**
 * 进编辑框的文本形态。
 *
 * 数组（`conditions` / `stable_traits` / `dialogue_habits`…）按**一行一条**展开，
 * 而不是 `JSON.stringify`。原来数组进编辑框是一整行 `["甲","乙"]`，作者一改就
 * 把整个数组换成了这段 JSON 字符串——落库时类型从 list 变成 str，读回来校验失败。
 */
const toEditorText = (v: any): string => {
  if (Array.isArray(v)) {
    return v.map((item) => (typeof item === "string" ? item : JSON.stringify(item))).join("\n");
  }
  return toText(v);
};

/**
 * 出编辑框的值：原来是数组就拆回数组，否则原样交回字符串。
 *
 * 只按换行拆。顿号/分号只在「整段就一行」时才当分隔符用——正文型的列表
 * （`reveal_plan` 的每一步都是一整句话）里本来就有逗号顿号，按标点拆会把
 * 一句话切成七八条。
 */
const fromEditorText = (raw: string, original: any): any => {
  if (!Array.isArray(original)) return raw;
  const byLine = raw.split(/\r?\n/);
  const parts = byLine.length > 1 ? byLine : raw.split(/[、；]/);
  return parts.map((item) => item.trim()).filter(Boolean);
};

interface EditableFieldCardProps {
  projectId?: string;
  docType: DocType;
  fieldPath: string;
  label: string;
  value: any;
  sourceType?: FieldControlType;
  /**
   * 按字段语义受保护（如 Kernel 的 must_preserve）：与「谁写的」无关，
   * 这个字段的定义就是作者事实，AI 不许改写。来源标记不再替它撒谎。
   */
  protectedField?: boolean;
  isConfirmedDoc?: boolean;
  workingVersion: number;
  multiline?: boolean;
  hint?: string;
  onChange?: (newVal: any) => void;
  onUpdated?: () => void;
  /**
   * 取消编辑时把编辑前的值交回父级。
   *
   * 只对 `customEditor` 有意义：那种编辑器是受控的，输入即写进父级 state，
   * 光退出编辑状态收不回已经敲进去的字。没有这个回调就只是退出、不改父级。
   */
  onCancel?: (originalValue: any) => void;
  customEditor?: React.ReactNode;
  renderView?: React.ReactNode;
  /**
   * `card`（默认）是一张独立的卡片，适合当作页面上的一个区块。
   * `inline` 是嵌在别人卡片里的紧凑行：无边框、标签在上、值在下，悬停才浮起。
   * 一个角色档案里放九张带边框的卡片会套成三层，`inline` 就是为这种场景准备的。
   */
  variant?: "card" | "inline";
  style?: React.CSSProperties;
  rows?: number;
  /**
   * 空值时的占位文案。默认「（空，点击填写）」；对「留空本身就是合法答案」的
   * 字段（如破局方向、结局走向），要写成「未定」，否则作者分不清是没填还是没生成。
   */
  emptyText?: string;
}

export const EditableFieldCard: React.FC<EditableFieldCardProps> = ({
  projectId,
  docType,
  fieldPath,
  label,
  value,
  sourceType,
  protectedField = false,
  isConfirmedDoc: _isConfirmedDoc = false,
  workingVersion,
  multiline = false,
  hint,
  onChange,
  onUpdated,
  onCancel,
  customEditor,
  renderView,
  variant = "card",
  style,
  rows = 3,
  emptyText = "（空，点击填写）",
}) => {
  const [editing, setEditing] = useState(false);
  const [isHovered, setIsHovered] = useState(false);
  const [localVal, setLocalVal] = useState<string>(toEditorText(value));
  const [isSaving, setIsSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [referenceHints, setReferenceHints] = useState<
    Array<{ field_path: string; snippet: string }>
  >([]);

  const rootRef = useRef<HTMLDivElement>(null);
  /** 进入编辑那一刻的值。取消要还原到它，保存要拿它判断「改没改」。 */
  const snapshotRef = useRef<any>(null);
  /** 事件监听器里用最新的 cancel，避免闭包读到旧的 value/isSaving。 */
  const cancelRef = useRef<() => void>(() => {});

  useEffect(() => {
    if (!editing) {
      setLocalVal(toEditorText(value));
    }
  }, [value, editing]);

  // AI 调整弹窗状态
  const [showAiModal, setShowAiModal] = useState(false);
  const [instruction, setInstruction] = useState("");
  const [isRevising, setIsRevising] = useState(false);
  const [preview, setPreview] = useState<RevisionPreview | null>(null);
  const [targetOverride, setTargetOverride] = useState("");
  const [acceptedCascades, setAcceptedCascades] = useState<string[]>([]);
  const [isApplying, setIsApplying] = useState(false);

  const isUserInput = sourceType === "user_input";
  const isUserEdited = sourceType === "user_edited";
  /** 不可被 AI 改写：作者亲手改过，或字段本身按定义属于作者。 */
  const isProtected = isUserInput || protectedField;

  const startEditing = () => {
    snapshotRef.current = value;
    setLocalVal(toEditorText(value));
    setError(null);
    setEditing(true);
  };

  const cancelEditing = () => {
    if (isSaving) return;
    setEditing(false);
    setLocalVal(toEditorText(value));
    setError(null);
    onCancel?.(snapshotRef.current);
  };

  cancelRef.current = cancelEditing;

  /**
   * 「点别处 = 取消，不保存」。
   *
   * 用 mousedown 捕获阶段而不是 blur：blur 在点击确定按钮时也会先触发一次，
   * 而 mousedown 的 target 是确定的——落在组件外面才算「离开」。
   */
  useEffect(() => {
    if (!editing) return;
    const onPointerDown = (event: MouseEvent) => {
      const root = rootRef.current;
      if (root && !root.contains(event.target as Node)) cancelRef.current();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") cancelRef.current();
    };
    document.addEventListener("mousedown", onPointerDown, true);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown, true);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [editing]);

  const renderBadge = () => {
    if (isUserInput) {
      return (
        <span title="作者亲手写下的事实，AI 绝不篡改">
          <Badge tone="warn">📌 原文事实</Badge>
        </span>
      );
    }
    if (protectedField) {
      return (
        <span title="这条是作者要求保住的事实，AI 只读不改；需要调整请直接编辑">
          <Badge tone="warn">📌 作者事实</Badge>
        </span>
      );
    }
    if (isUserEdited) {
      return (
        <span title="作者亲自微调已定稿，AI 不会静默覆盖">
          <Badge tone="good">✓ 已定稿</Badge>
        </span>
      );
    }
    return null;
  };

  const handleSave = async () => {
    if (isSaving) return;

    // 若内容未发生改动，直接退出编辑状态（不打一次没意义的保存请求）
    const unchanged = customEditor
      ? JSON.stringify(value ?? "") === JSON.stringify(snapshotRef.current ?? "")
      : localVal === toEditorText(snapshotRef.current);
    if (unchanged) {
      setEditing(false);
      return;
    }

    const payloadToSave = customEditor
      ? value
      : fromEditorText(localVal, snapshotRef.current);

    if (!projectId) {
      setEditing(false);
      return;
    }

    setIsSaving(true);
    setError(null);
    try {
      const res = await api.patchDocumentField(
        projectId,
        docType,
        fieldPath,
        payloadToSave,
        workingVersion,
      );
      if (res.reference_hints && res.reference_hints.length > 0) {
        setReferenceHints(res.reference_hints);
      } else {
        setReferenceHints([]);
      }
      setEditing(false);
      onUpdated?.();
    } catch (err: any) {
      setError(err?.message || "保存修改失败");
    } finally {
      setIsSaving(false);
    }
  };

  const handleStartAiRevise = async () => {
    if (!projectId || !instruction.trim()) return;
    setIsRevising(true);
    setError(null);
    try {
      const p = await api.aiReviseField(
        projectId,
        docType,
        fieldPath,
        instruction.trim(),
        workingVersion,
      );
      setPreview(p);
      setTargetOverride(
        typeof p.proposed_value === "string"
          ? p.proposed_value
          : JSON.stringify(p.proposed_value ?? ""),
      );
      setAcceptedCascades([]); // 默认都不勾选
    } catch (err: any) {
      setError(err?.message || "生成 AI 修订建议失败");
    } finally {
      setIsRevising(false);
    }
  };

  const handleApplyRevision = async () => {
    if (!projectId || !preview) return;
    setIsApplying(true);
    setError(null);
    try {
      await api.applyRevision(
        projectId,
        docType,
        preview.preview_id,
        workingVersion,
        targetOverride,
        acceptedCascades,
      );
      setShowAiModal(false);
      setPreview(null);
      setInstruction("");
      onUpdated?.();
    } catch (err: any) {
      setError(err?.message || "应用修改失败");
    } finally {
      setIsApplying(false);
    }
  };

  const toggleCascade = (path: string) => {
    setAcceptedCascades((prev) =>
      prev.includes(path) ? prev.filter((p) => p !== path) : [...prev, path],
    );
  };

  /** 编辑态：只留「确定」。取消靠点别处或 Esc——不给第二个按钮，避免二选一的犹豫。 */
  const editorNode = customEditor ? (
    <div>{customEditor}</div>
  ) : multiline ? (
    <textarea
      value={localVal}
      onChange={(e) => {
        setLocalVal(e.target.value);
        onChange?.(e.target.value);
      }}
      onKeyDown={(e) => {
        if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) handleSave();
      }}
      disabled={isSaving}
      rows={rows}
      autoFocus
      style={{
        width: "100%",
        backgroundColor: "var(--bg)",
        border: "1px solid rgba(201, 169, 107, 0.55)",
        borderRadius: 6,
        color: "var(--text)",
        padding: "6px 8px",
        fontSize: 13,
        fontFamily: "inherit",
        lineHeight: 1.6,
        resize: "vertical",
        boxSizing: "border-box",
        outline: "none",
      }}
    />
  ) : (
    <input
      type="text"
      value={localVal}
      onChange={(e) => {
        setLocalVal(e.target.value);
        onChange?.(e.target.value);
      }}
      onKeyDown={(e) => e.key === "Enter" && handleSave()}
      disabled={isSaving}
      autoFocus
      style={{
        width: "100%",
        backgroundColor: "var(--bg)",
        border: "1px solid rgba(201, 169, 107, 0.55)",
        borderRadius: 6,
        color: "var(--text)",
        padding: "5px 8px",
        fontSize: 13,
        fontFamily: "inherit",
        boxSizing: "border-box",
        outline: "none",
      }}
    />
  );

  const valueNode = Array.isArray(value) ? (
    <div
      onClick={startEditing}
      title="点击编辑"
      className={variant === "inline" ? "field-inline-value" : undefined}
      style={{
        fontSize: 13,
        color: value.length > 0 ? "var(--text)" : "var(--muted)",
        lineHeight: 1.6,
        minHeight: 24,
        cursor: "text",
        padding: variant === "inline" ? "2px 0 0" : "4px 8px",
        borderRadius: 4,
        backgroundColor: variant === "inline" ? "transparent" : "var(--bg)",
        border: variant === "inline" ? "none" : "1px solid var(--line-soft)",
        boxSizing: "border-box",
        display: "flex",
        flexWrap: "wrap",
        gap: 6,
        alignItems: "center",
      }}
    >
      {value.length === 0 ? (
        <span style={{ fontSize: 12, fontStyle: "italic" }}>（暂无条目，点击编辑）</span>
      ) : (
        value.map((tag: any, idx: number) => (
          <span
            key={idx}
            style={{
              backgroundColor: "var(--panel-2)",
              border: "1px solid var(--line)",
              borderRadius: 4,
              padding: "1px 8px",
              fontSize: 12,
              color: "var(--text)",
              // 长条目（如特殊叙事机制）要在卡片内换行读全，不能被挤出边界。
              maxWidth: "100%",
              whiteSpace: "normal",
              overflowWrap: "anywhere",
              lineHeight: 1.5,
            }}
          >
            {typeof tag === "string" ? tag : JSON.stringify(tag)}
          </span>
        ))
      )}
    </div>
  ) : (
    <div
      onClick={startEditing}
      title="点击编辑"
      className={variant === "inline" ? "field-inline-value" : undefined}
      style={{
        fontSize: 13,
        color: value ? "var(--text)" : "var(--muted)",
        lineHeight: 1.65,
        minHeight: 24,
        cursor: "text",
        whiteSpace: "pre-wrap",
        overflowWrap: "anywhere",
        padding: variant === "inline" ? "2px 0 0" : "4px 8px",
        borderRadius: 4,
        backgroundColor: variant === "inline" ? "transparent" : "var(--bg)",
        border: variant === "inline" ? "none" : "1px solid var(--line-soft)",
        boxSizing: "border-box",
        fontStyle: value ? "normal" : "italic",
      }}
    >
      {typeof value === "string" ? value || emptyText : JSON.stringify(value ?? "") || "（空）"}
    </div>
  );

  const displayNode = renderView ? (
    <div onClick={startEditing} title="点击编辑" style={{ cursor: "text" }}>
      {renderView}
    </div>
  ) : (
    valueNode
  );

  const saveButton = (
    <button
      type="button"
      onMouseDown={(e) => {
        // 防止 input/textarea 提前 blur，与 click 抢先后顺序
        e.preventDefault();
      }}
      onClick={handleSave}
      disabled={isSaving}
      title="保存修改（Esc 取消）"
      style={{
        fontSize: 11,
        lineHeight: 1.4,
        padding: "2px 10px",
        borderRadius: 5,
        backgroundColor: "rgba(201, 169, 107, 0.16)",
        color: "var(--accent)",
        border: "1px solid rgba(201, 169, 107, 0.5)",
        cursor: isSaving ? "not-allowed" : "pointer",
        fontWeight: 600,
        whiteSpace: "nowrap",
      }}
    >
      {isSaving ? "保存中…" : "确定"}
    </button>
  );

  const aiButton = !isProtected && !editing && (
    <button
      type="button"
      onClick={() => {
        setShowAiModal(true);
        setInstruction("");
        setPreview(null);
      }}
      title="让 AI 按你的意见改写这个字段"
      style={{
        fontSize: 11,
        lineHeight: 1.4,
        padding: "2px 8px",
        borderRadius: 5,
        backgroundColor: "transparent",
        color: "var(--muted)",
        border: "1px solid var(--line)",
        cursor: "pointer",
        whiteSpace: "nowrap",
      }}
    >
      ✨ AI 调整
    </button>
  );

  const errorNode = error && (
    <div style={{ fontSize: 12, color: "var(--bad)", marginTop: 4 }}>{error}</div>
  );

  const hintsNode = referenceHints.length > 0 && (
    <div
      style={{
        marginTop: 8,
        padding: "6px 10px",
        backgroundColor: "var(--accent-soft)",
        border: "1px solid rgba(201, 169, 107, 0.3)",
        borderRadius: 6,
        fontSize: 11,
        color: "var(--accent)",
        lineHeight: 1.5,
      }}
    >
      {referenceHints.map((h, i) => (
        <div key={i}>💡 {h.snippet}</div>
      ))}
    </div>
  );

  const aiModal = showAiModal && (
    <div
      style={{
        position: "fixed",
        inset: 0,
        backgroundColor: "rgba(0, 0, 0, 0.7)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        zIndex: 1000,
      }}
    >
      <div
        style={{
          backgroundColor: "var(--panel)",
          border: "1px solid var(--line)",
          borderRadius: 10,
          padding: 20,
          width: "90%",
          maxWidth: 580,
          maxHeight: "85vh",
          overflowY: "auto",
          boxShadow: "var(--shadow)",
        }}
      >
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            marginBottom: 14,
          }}
        >
          <span style={{ fontWeight: 600, fontSize: 15, color: "var(--text)" }}>
            ✨ 定向调整：{label}
          </span>
          <button
            type="button"
            onClick={() => setShowAiModal(false)}
            style={{
              background: "transparent",
              border: "none",
              color: "var(--muted)",
              fontSize: 16,
              cursor: "pointer",
            }}
          >
            ✕
          </button>
        </div>

        <div style={{ marginBottom: 12 }}>
          <div style={{ fontSize: 12, color: "var(--muted)", marginBottom: 4 }}>
            修改意见（例如：更冷峻沉稳、增加黑色幽默、弱化悲观情绪）：
          </div>
          <textarea
            value={instruction}
            onChange={(e) => setInstruction(e.target.value)}
            placeholder="输入你的具体修改诉求..."
            rows={3}
            style={{
              width: "100%",
              backgroundColor: "var(--bg)",
              border: "1px solid var(--line)",
              borderRadius: 6,
              color: "var(--text)",
              padding: "8px 10px",
              fontSize: 13,
              fontFamily: "inherit",
              resize: "vertical",
            }}
          />
        </div>

        <div style={{ display: "flex", justifyContent: "flex-end", marginBottom: 16 }}>
          <button
            type="button"
            className="ghost"
            disabled={isRevising || !instruction.trim()}
            onClick={handleStartAiRevise}
            style={{ fontSize: 13 }}
          >
            {isRevising ? "AI 推演中..." : "生成调整预览"}
          </button>
        </div>

        {preview && (
          <div style={{ borderTop: "1px solid var(--line)", paddingTop: 14 }}>
            <div style={{ fontSize: 13, fontWeight: 600, color: "var(--accent)", marginBottom: 6 }}>
              📝 修订预览（可微调个别字词）：
            </div>
            <textarea
              value={targetOverride}
              onChange={(e) => setTargetOverride(e.target.value)}
              rows={4}
              style={{
                width: "100%",
                backgroundColor: "var(--bg)",
                border: "1px solid rgba(201, 169, 107, 0.45)",
                borderRadius: 6,
                color: "var(--text)",
                padding: "8px 10px",
                fontSize: 13,
                fontFamily: "inherit",
                marginBottom: 12,
                resize: "vertical",
              }}
            />

            {preview.cascade_suggestions.length > 0 && (
              <div style={{ marginBottom: 14 }}>
                <div style={{ fontSize: 12, fontWeight: 600, color: "var(--muted)", marginBottom: 6 }}>
                  🔗 关联影响建议（勾选才应用）：
                </div>
                {preview.cascade_suggestions.map((c, idx) => (
                  <div
                    key={idx}
                    style={{
                      backgroundColor: "var(--bg)",
                      border: "1px solid var(--line)",
                      borderRadius: 6,
                      padding: "8px 12px",
                      marginBottom: 8,
                      fontSize: 12,
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}>
                      {c.conflict_only ? (
                        <span style={{ color: "var(--bad)", fontWeight: 600 }}>⚠️ 原文事实冲突</span>
                      ) : (
                        <input
                          type="checkbox"
                          id={`cas-${idx}`}
                          checked={acceptedCascades.includes(c.field_path)}
                          onChange={() => toggleCascade(c.field_path)}
                        />
                      )}
                      <label htmlFor={`cas-${idx}`} style={{ fontWeight: 600, color: "var(--text)" }}>
                        {c.field_path}
                      </label>
                      {c.is_user_edited && <Badge tone="warn">您曾手改过</Badge>}
                    </div>
                    <div style={{ color: "var(--muted)", marginBottom: 4 }}>{c.reason}</div>
                    {!c.conflict_only && c.proposed_value && (
                      <div
                        style={{
                          color: "var(--text)",
                          backgroundColor: "var(--panel-2)",
                          padding: "4px 8px",
                          borderRadius: 4,
                        }}
                      >
                        建议值：{JSON.stringify(c.proposed_value)}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}

            <div style={{ display: "flex", justifyContent: "flex-end", gap: 10 }}>
              <button type="button" className="ghost" onClick={() => setShowAiModal(false)}>
                取消
              </button>
              <button
                type="button"
                className="primary"
                disabled={isApplying}
                onClick={handleApplyRevision}
              >
                {isApplying ? "应用中..." : "采纳并应用"}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );

  if (variant === "inline") {
    return (
      <div
        ref={rootRef}
        className={`field-inline${editing ? " is-editing" : ""}`}
        onMouseEnter={() => setIsHovered(true)}
        onMouseLeave={() => setIsHovered(false)}
        style={style}
      >
        <div className="field-inline-head">
          <span className="field-pen" aria-hidden>
            ✎
          </span>
          <span className="field-inline-label">{label}</span>
          {renderBadge()}
          <span
            className="field-inline-actions"
            style={{
              opacity: editing || isHovered ? 1 : 0,
              pointerEvents: editing || isHovered ? "auto" : "none",
            }}
          >
            {editing ? saveButton : aiButton}
          </span>
        </div>
        {hint && <div className="field-inline-hint">{hint}</div>}
        {editing ? editorNode : displayNode}
        {errorNode}
        {hintsNode}
        {aiModal}
      </div>
    );
  }

  return (
    <div
      ref={rootRef}
      onMouseEnter={() => setIsHovered(true)}
      onMouseLeave={() => setIsHovered(false)}
      style={{
        backgroundColor: "var(--panel-2)",
        border: `1px solid ${editing ? "rgba(201, 169, 107, 0.6)" : isHovered ? "var(--line)" : "var(--line-soft)"}`,
        borderRadius: 8,
        padding: "10px 12px",
        marginBottom: 10,
        position: "relative",
        boxSizing: "border-box",
        transition: "border-color 0.15s ease-in-out",
        ...style,
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          gap: 8,
          marginBottom: 6,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
          <span className="field-pen" aria-hidden>
            ✎
          </span>
          <span style={{ fontWeight: 600, fontSize: 12, color: "var(--muted)" }}>{label}</span>
          {renderBadge()}
        </div>

        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 6,
            flexShrink: 0,
            opacity: editing || isHovered ? 1 : 0,
            pointerEvents: editing || isHovered ? "auto" : "none",
            transition: "opacity 0.15s ease-in-out",
          }}
        >
          {editing ? saveButton : aiButton}
        </div>
      </div>

      {hint && (
        <div style={{ fontSize: 11, color: "var(--muted)", marginBottom: 6, lineHeight: 1.4 }}>
          {hint}
        </div>
      )}

      {editing ? editorNode : displayNode}

      {errorNode}
      {hintsNode}
      {aiModal}
    </div>
  );
};
