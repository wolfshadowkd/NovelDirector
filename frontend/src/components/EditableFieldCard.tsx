import React, { useState, useEffect, useRef } from "react";
import type {
  DocType,
  FieldControlType,
  RevisionPreview,
} from "../types";
import { Badge } from "./ui";
import { api } from "../api";

const toText = (v: any): string => {
  if (typeof v === "string") return v;
  if (v === null || v === undefined) return "";
  return JSON.stringify(v);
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
  customEditor?: React.ReactNode;
  renderView?: React.ReactNode;
  style?: React.CSSProperties;
  rows?: number;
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
  customEditor,
  renderView,
  style,
  rows = 3,
}) => {
  const [editing, setEditing] = useState(false);
  const [isHovered, setIsHovered] = useState(false);
  const [localVal, setLocalVal] = useState<string>(toText(value));
  const [isSaving, setIsSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [referenceHints, setReferenceHints] = useState<Array<{ field_path: string; snippet: string }>>([]);

  const originalValRef = useRef<string>("");

  useEffect(() => {
    if (!editing) {
      setLocalVal(toText(value));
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

  const startEditing = () => {
    const valStr = toText(value);
    originalValRef.current = customEditor ? JSON.stringify(value ?? "") : valStr;
    setLocalVal(valStr);
    setError(null);
    setEditing(true);
  };

  const handleSave = async () => {
    if (isSaving) return;

    const currentValStr = customEditor ? JSON.stringify(value ?? "") : localVal;

    // 若内容未发生改动，直接退出编辑状态
    if (originalValRef.current !== "" && currentValStr === originalValRef.current) {
      setEditing(false);
      return;
    }

    const payloadToSave = customEditor ? value : localVal;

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
        workingVersion
      );
      if (res.reference_hints && res.reference_hints.length > 0) {
        setReferenceHints(res.reference_hints);
      } else {
        setReferenceHints([]);
      }
      originalValRef.current = currentValStr;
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
        workingVersion
      );
      setPreview(p);
      setTargetOverride(
        typeof p.proposed_value === "string"
          ? p.proposed_value
          : JSON.stringify(p.proposed_value ?? "")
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
        acceptedCascades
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
      prev.includes(path) ? prev.filter((p) => p !== path) : [...prev, path]
    );
  };

  return (
    <div
      onMouseEnter={() => setIsHovered(true)}
      onMouseLeave={() => setIsHovered(false)}
      style={{
        backgroundColor: "#161b22",
        border: `1px solid ${editing ? "#388bfd" : isHovered ? "#388bfd55" : "#30363d"}`,
        borderRadius: 6,
        padding: "10px 14px",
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
          marginBottom: 6,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <span style={{ fontWeight: 600, fontSize: 13, color: "#f0f6fc" }}>
            {label}
          </span>
          {renderBadge()}
        </div>

        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 6,
            opacity: editing || isHovered ? 1 : 0,
            pointerEvents: editing || isHovered ? "auto" : "none",
            transition: "opacity 0.15s ease-in-out",
          }}
        >
          <button
            type="button"
            onMouseDown={(e) => {
              // 防止 input/textarea 提前 blur 导致与按钮 click 发生竞态
              e.preventDefault();
            }}
            onClick={() => {
              if (editing) {
                handleSave();
              } else {
                startEditing();
              }
            }}
            title={editing ? "完成并退出编辑" : "点击进入编辑"}
            disabled={isSaving}
            style={{
              fontSize: 11,
              padding: "2px 8px",
              borderRadius: 4,
              backgroundColor: editing ? "#23863622" : "#21262d",
              color: editing ? "#3fb950" : "#8b949e",
              border: editing ? "1px solid #238636" : "1px solid #30363d",
              cursor: isSaving ? "not-allowed" : "pointer",
              fontWeight: editing ? 600 : 400,
            }}
          >
            {isSaving ? "⏳ 保存中..." : editing ? "✓ 完成" : "✏️ 编辑"}
          </button>

          {!isProtected && (
            <button
              type="button"
              onClick={() => {
                setShowAiModal(true);
                setInstruction("");
                setPreview(null);
              }}
              style={{
                fontSize: 11,
                padding: "2px 8px",
                borderRadius: 4,
                backgroundColor: "#21262d",
                color: "#58a6ff",
                border: "1px solid #30363d",
                cursor: "pointer",
              }}
            >
              ✨ AI调整
            </button>
          )}
        </div>
      </div>

      {hint && (
        <div style={{ fontSize: 11, color: "#8b949e", marginBottom: 6, lineHeight: 1.4 }}>
          {hint}
        </div>
      )}

      {editing ? (
        customEditor ? (
          <div>
            {customEditor}
          </div>
        ) : multiline ? (
          <textarea
            value={localVal}
            onChange={(e) => {
              setLocalVal(e.target.value);
              onChange?.(e.target.value);
            }}
            onBlur={handleSave}
            disabled={isSaving}
            rows={rows}
            autoFocus
            style={{
              width: "100%",
              backgroundColor: "#0d1117",
              border: "1px solid #58a6ff",
              borderRadius: 4,
              color: "#c9d1d9",
              padding: "6px 8px",
              fontSize: 13,
              fontFamily: "inherit",
              resize: "vertical",
              boxSizing: "border-box",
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
            onBlur={handleSave}
            onKeyDown={(e) => e.key === "Enter" && handleSave()}
            disabled={isSaving}
            autoFocus
            style={{
              width: "100%",
              backgroundColor: "#0d1117",
              border: "1px solid #58a6ff",
              borderRadius: 4,
              color: "#c9d1d9",
              padding: "4px 8px",
              fontSize: 13,
              boxSizing: "border-box",
            }}
          />
        )
      ) : renderView ? (
        <div
          onClick={startEditing}
          title="点击进入编辑"
          style={{ cursor: "pointer", flex: 1 }}
        >
          {renderView}
        </div>
      ) : Array.isArray(value) ? (
        <div
          onClick={startEditing}
          title="点击进入编辑"
          style={{
            fontSize: 13,
            color: value.length > 0 ? "#c9d1d9" : "#6e7681",
            lineHeight: 1.6,
            minHeight: 28,
            cursor: "pointer",
            padding: "4px 8px",
            borderRadius: 4,
            backgroundColor: "#0d111766",
            border: "1px solid #21262d",
            boxSizing: "border-box",
            display: "flex",
            flexWrap: "wrap",
            gap: 6,
            alignItems: "center",
            flex: 1,
          }}
        >
          {value.length === 0 ? (
            <span style={{ fontSize: 12, color: "#6e7681", fontStyle: "italic" }}>（暂无条目，点击编辑）</span>
          ) : (
            value.map((tag: any, idx: number) => {
              const labelText = typeof tag === "string" ? tag : JSON.stringify(tag);
              return (
                <span
                  key={idx}
                  style={{
                    backgroundColor: "#21262d",
                    border: "1px solid #30363d",
                    borderRadius: 4,
                    padding: "2px 8px",
                    fontSize: 12,
                    color: "#f0f6fc",
                    // 长条目（如特殊叙事机制）要在卡片内换行读全，不能被挤出边界。
                    maxWidth: "100%",
                    whiteSpace: "normal",
                    overflowWrap: "anywhere",
                    lineHeight: 1.5,
                  }}
                >
                  {labelText}
                </span>
              );
            })
          )}
        </div>
      ) : (
        <div
          onClick={startEditing}
          title="点击直接修改"
          style={{
            fontSize: 13,
            color: value ? "#c9d1d9" : "#6e7681",
            lineHeight: 1.6,
            minHeight: 28,
            cursor: "text",
            whiteSpace: "pre-wrap",
            padding: "4px 8px",
            borderRadius: 4,
            backgroundColor: "#0d111766",
            border: "1px solid #21262d",
            boxSizing: "border-box",
            flex: 1,
          }}
        >
          {typeof value === "string"
            ? value || "（空）"
            : JSON.stringify(value ?? "") || "（空）"}
        </div>
      )}

      {error && (
        <div style={{ fontSize: 12, color: "#f85149", marginTop: 4 }}>
          {error}
        </div>
      )}

      {referenceHints.length > 0 && (
        <div
          style={{
            marginTop: 8,
            padding: "6px 10px",
            backgroundColor: "#388bfd1a",
            border: "1px solid #388bfd44",
            borderRadius: 4,
            fontSize: 11,
            color: "#58a6ff",
            lineHeight: 1.5,
          }}
        >
          {referenceHints.map((h, i) => (
            <div key={i}>💡 {h.snippet}</div>
          ))}
        </div>
      )}

      {/* AI 调整浮层 */}
      {showAiModal && (
        <div
          style={{
            position: "fixed",
            top: 0,
            left: 0,
            right: 0,
            bottom: 0,
            backgroundColor: "rgba(0, 0, 0, 0.7)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            zIndex: 1000,
          }}
        >
          <div
            style={{
              backgroundColor: "#161b22",
              border: "1px solid #30363d",
              borderRadius: 8,
              padding: 20,
              width: "90%",
              maxWidth: 580,
              maxHeight: "85vh",
              overflowY: "auto",
              boxShadow: "0 8px 24px rgba(0,0,0,0.5)",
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
              <span style={{ fontWeight: 600, fontSize: 15, color: "#f0f6fc" }}>
                ✨ 定向调整：{label}
              </span>
              <button
                type="button"
                onClick={() => setShowAiModal(false)}
                style={{
                  background: "transparent",
                  border: "none",
                  color: "#8b949e",
                  fontSize: 16,
                  cursor: "pointer",
                }}
              >
                ✕
              </button>
            </div>

            <div style={{ marginBottom: 12 }}>
              <div style={{ fontSize: 12, color: "#8b949e", marginBottom: 4 }}>
                修改意见（例如：更冷峻沉稳、增加黑色幽默、弱化悲观情绪）：
              </div>
              <textarea
                value={instruction}
                onChange={(e) => setInstruction(e.target.value)}
                placeholder="输入你的具体修改诉求..."
                rows={3}
                style={{
                  width: "100%",
                  backgroundColor: "#0d1117",
                  border: "1px solid #30363d",
                  borderRadius: 6,
                  color: "#c9d1d9",
                  padding: "8px 10px",
                  fontSize: 13,
                }}
              />
            </div>

            <div style={{ display: "flex", justifyContent: "flex-end", marginBottom: 16 }}>
              <button
                type="button"
                disabled={isRevising || !instruction.trim()}
                onClick={handleStartAiRevise}
                style={{
                  padding: "6px 14px",
                  borderRadius: 6,
                  border: "1px solid #30363d",
                  backgroundColor: "#21262d",
                  color: "#c9d1d9",
                  fontSize: 13,
                  cursor: isRevising || !instruction.trim() ? "not-allowed" : "pointer",
                }}
              >
                {isRevising ? "AI 推演中..." : "生成调整预览"}
              </button>
            </div>

            {preview && (
              <div
                style={{
                  borderTop: "1px solid #30363d",
                  paddingTop: 14,
                }}
              >
                <div style={{ fontSize: 13, fontWeight: 600, color: "#58a6ff", marginBottom: 6 }}>
                  📝 修订预览（可微调个别字词）：
                </div>
                <textarea
                  value={targetOverride}
                  onChange={(e) => setTargetOverride(e.target.value)}
                  rows={4}
                  style={{
                    width: "100%",
                    backgroundColor: "#0d1117",
                    border: "1px solid #58a6ff",
                    borderRadius: 6,
                    color: "#f0f6fc",
                    padding: "8px 10px",
                    fontSize: 13,
                    marginBottom: 12,
                  }}
                />

                {preview.cascade_suggestions.length > 0 && (
                  <div style={{ marginBottom: 14 }}>
                    <div style={{ fontSize: 12, fontWeight: 600, color: "#d2a8ff", marginBottom: 6 }}>
                      🔗 关联影响建议（勾选才应用）：
                    </div>
                    {preview.cascade_suggestions.map((c, idx) => (
                      <div
                        key={idx}
                        style={{
                          backgroundColor: "#0d1117",
                          border: "1px solid #30363d",
                          borderRadius: 6,
                          padding: "8px 12px",
                          marginBottom: 8,
                          fontSize: 12,
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}>
                          {c.conflict_only ? (
                            <span style={{ color: "#f85149", fontWeight: 600 }}>⚠️ 原文事实冲突</span>
                          ) : (
                            <input
                              type="checkbox"
                              id={`cas-${idx}`}
                              checked={acceptedCascades.includes(c.field_path)}
                              onChange={() => toggleCascade(c.field_path)}
                            />
                          )}
                          <label htmlFor={`cas-${idx}`} style={{ fontWeight: 600, color: "#f0f6fc" }}>
                            {c.field_path}
                          </label>
                          {c.is_user_edited && <Badge tone="warn">您曾手改过</Badge>}
                        </div>
                        <div style={{ color: "#8b949e", marginBottom: 4 }}>{c.reason}</div>
                        {!c.conflict_only && c.proposed_value && (
                          <div style={{ color: "#7ee787", backgroundColor: "#161b22", padding: "4px 8px", borderRadius: 4 }}>
                            建议值：{JSON.stringify(c.proposed_value)}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                )}

                <div style={{ display: "flex", justifyContent: "flex-end", gap: 10 }}>
                  <button
                    type="button"
                    onClick={() => setShowAiModal(false)}
                    style={{
                      padding: "6px 14px",
                      borderRadius: 6,
                      border: "1px solid #30363d",
                      backgroundColor: "#21262d",
                      color: "#c9d1d9",
                      fontSize: 13,
                      cursor: "pointer",
                    }}
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    disabled={isApplying}
                    onClick={handleApplyRevision}
                    style={{
                      padding: "6px 14px",
                      borderRadius: 6,
                      border: "1px solid #238636",
                      backgroundColor: "#238636",
                      color: "#ffffff",
                      fontSize: 13,
                      fontWeight: 600,
                      cursor: isApplying ? "not-allowed" : "pointer",
                    }}
                  >
                    {isApplying ? "应用中..." : "采纳并应用"}
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
