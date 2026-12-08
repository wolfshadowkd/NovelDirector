import { useState, type ReactNode } from "react";
import type { AuditReport, WarningFixResult } from "../types";
import { formatFieldPath, getFieldContent } from "../lib/fieldPath";

/**
 * 语义审计的结果区：硬冲突、软警告、一键修复的落账明细。
 *
 * 它原来长在 `DocumentVersionHeader` 的标题卡片下面，标题被删掉后留在这里：
 * 审计按钮跑完必须有个地方把结论摊开，否则「运行语义审计」就变成一个只转圈
 * 不给结果的动作。
 */
interface DocumentAuditPanelProps {
  auditReport?: AuditReport | null;
  /** 一键修掉当前审计的全部软警告（只改警告点名的字段，改完自动复审） */
  onFixWarnings?: () => void;
  /**
   * 一键修掉当前审计的硬冲突。
   *
   * 硬冲突原来只能「报给你看」：作者得照着 issue 描述逐字改字段，改完再手动
   * 点一次审计才知道有没有改对。它和软警告走的是同一条后端流水线，所以这里
   * 只是多一个入口，不是另造一套机制。
   */
  onFixConflicts?: () => void;
  isFixingWarnings?: boolean;
  isFixingConflicts?: boolean;
  /** 最近一次一键修复的结果；`scope` 决定它显示在硬冲突块还是警告块里 */
  fixResult?: WarningFixResult | null;
  /** 文档数据，用于解析字段路径的中文标签和 tooltip 内容 */
  data?: unknown;
}

function short(value: unknown, limit = 46): string {
  const text = typeof value === "string" ? value : JSON.stringify(value ?? null);
  if (!text) return "（空）";
  return text.length > limit ? `${text.slice(0, limit)}…` : text;
}

/**
 * 可读的字段标签：加粗、可 hover、可点击。
 * hover 或点击时弹出该字段的实际内容（tooltip）。
 *
 * 多个路径可能指向同一显示名（`world.setting` 与 `world.background` 都是
 * 「世界背景设定」——它们是同一份内容的两种写法）。这时只显示一次，
 * 否则会读成「世界背景设定 与 世界背景设定」。
 */
function FieldLabel({ fieldPaths, data }: { fieldPaths: string[]; data?: unknown }): ReactNode {
  const [showIndex, setShowIndex] = useState<number | null>(null);
  const entries: { label: string; content: string }[] = [];
  for (const path of fieldPaths) {
    const label = formatFieldPath(path, data);
    const content = getFieldContent(path, data);
    const existing = entries.find((entry) => entry.label === label);
    if (existing) {
      if (!existing.content) existing.content = content;
      continue;
    }
    entries.push({ label, content });
  }
  return (
    <span>
      {entries.map((entry, i) => (
        <span key={`${entry.label}-${i}`} style={{ position: "relative", display: "inline-block" }}>
          {i > 0 && " 与 "}
          <strong
            style={{
              cursor: entry.content ? "pointer" : "default",
              borderBottom: entry.content ? "1px dotted var(--warn)" : "none",
              color: "var(--warn)",
            }}
            onMouseEnter={() => setShowIndex(i)}
            onMouseLeave={() => setShowIndex(null)}
            onClick={() => setShowIndex((v) => (v === i ? null : i))}
          >
            [{entry.label}]
          </strong>
          {showIndex === i && entry.content && (
            <span
              style={{
                position: "absolute",
                left: 0,
                top: "100%",
                zIndex: 30,
                marginTop: 4,
                width: "min(600px, 80vw)",
                padding: "10px 12px",
                backgroundColor: "var(--panel)",
                border: "1px solid var(--line)",
                borderRadius: 8,
                boxShadow: "0 8px 24px rgba(0,0,0,0.6)",
              }}
            >
              <span
                style={{
                  display: "block",
                  fontSize: 11,
                  fontWeight: 600,
                  color: "var(--warn)",
                  marginBottom: 4,
                  letterSpacing: 0.3,
                }}
              >
                {entry.label}
              </span>
              <span
                style={{
                  display: "block",
                  fontSize: 12,
                  color: "var(--text)",
                  lineHeight: 1.7,
                  whiteSpace: "pre-wrap",
                }}
              >
                {entry.content}
              </span>
            </span>
          )}
        </span>
      ))}
    </span>
  );
}

function FixResultBlock({ fix, data }: { fix: WarningFixResult; data?: unknown }): ReactNode {
  const fixes = fix.applied.filter((e) => e.kind === "fix");
  const cascades = fix.applied.filter((e) => e.kind === "cascade");
  // `blocking` 作用域下 warnings_before/after 里装的是硬冲突，措辞得跟着换，
  // 否则作者会看到「已修正 1 个警告字段」而实际上修的是阻断项。
  const isConflict = fix.scope === "blocking";
  const noun = isConflict ? "硬冲突" : "警告";
  // 一条都没落地时，note 说的是「文档保持原样」。这句话不能挂绿色——那会让
  // 作者以为修好了，其实是模型交回来的新值与原文实质相同，全被引擎拒收。
  const nothingApplied = fix.applied.length === 0;
  return (
    <div
      style={{
        display: "grid",
        gap: 6,
      }}
    >
      <div style={{ color: nothingApplied ? "var(--warn)" : "var(--good)", fontWeight: 600 }}>
        {nothingApplied ? "⚠" : "🪄"} {fix.note}
      </div>

      {/* 修警告时冒出来的硬冲突要单独提醒；修硬冲突时剩下的就列在下面那块列表里，
          再在这里重复一遍只会让作者以为「越修越多」。 */}
      {!isConflict && fix.blocking_after.length > 0 && (
        <div style={{ color: "var(--bad)" }}>
          ⛔ 复审出现 {fix.blocking_after.length} 处硬冲突，请人工确认：
          <ul style={{ margin: "2px 0 0", paddingLeft: 18 }}>
            {fix.blocking_after.map((b, i) => (
              <li key={i}>
                <FieldLabel fieldPaths={b.field_paths} data={data} /> {issueText(b.issue)}
              </li>
            ))}
          </ul>
        </div>
      )}

      {fix.applied.length > 0 && (
        <details open={fix.applied.length <= 4}>
          <summary style={{ cursor: "pointer", color: "var(--warn)" }}>
            已改动 {fixes.length} 个{noun}字段
            {cascades.length > 0 ? `，连带同步 ${cascades.length} 处` : ""}
          </summary>
          <ul style={{ margin: "4px 0 0", paddingLeft: 18, color: "var(--muted)" }}>
            {fix.applied.map((e, i) => (
              <li key={`${e.field_path}-${i}`} style={{ marginBottom: 2 }}>
                <FieldLabel fieldPaths={[e.field_path]} data={data} />
                {e.kind === "cascade" && (
                  <span style={{ color: "var(--accent)", marginLeft: 4 }}>
                    {e.auto ? "（镜像自动同步）" : "（连带）"}
                  </span>
                )}
                <div style={{ fontSize: 11 }}>
                  <span style={{ textDecoration: "line-through", opacity: 0.7 }}>
                    {short(e.old_value)}
                  </span>
                  {" → "}
                  <span style={{ color: "var(--good)" }}>{short(e.new_value)}</span>
                </div>
              </li>
            ))}
          </ul>
        </details>
      )}

      {fix.unresolved.length > 0 && (
        <div style={{ color: "var(--warn)" }}>
          仍有 {fix.unresolved.length} 条{noun}没能自动修好，需要手动处理：
          <ul style={{ margin: "2px 0 0", paddingLeft: 18, color: "var(--muted)" }}>
            {fix.unresolved.map((p, i) => (
              <li key={i}>
                {/* 这里原来直接打印原始路径，作者会看到 `world.setting` 这种键名 */}
                <FieldLabel fieldPaths={[p]} data={data} />
              </li>
            ))}
          </ul>
        </div>
      )}

      {fix.skipped.length > 0 && (
        // 一条都没落地时默认展开：这时「为什么被拒」就是作者唯一能看的信息，
        // 折叠起来等于告诉他「修了，但没说改了什么」。
        <details open={nothingApplied}>
          <summary style={{ cursor: "pointer", color: "var(--muted)" }}>
            被拒绝的修改 {fix.skipped.length} 条（越界、改不动，或与原文实质相同）
          </summary>
          <ul style={{ margin: "4px 0 0", paddingLeft: 18, color: "var(--muted)", fontSize: 11 }}>
            {fix.skipped.map((s, i) => (
              <li key={i}>
                <FieldLabel fieldPaths={[s.field_path]} data={data} />：{s.reason}
              </li>
            ))}
          </ul>
        </details>
      )}

      {fix.remaining_references.length > 0 && (
        <details>
          <summary style={{ cursor: "pointer", color: "var(--muted)" }}>
            旧名称仍在 {fix.remaining_references.length} 处出现（属于其他设定，未自动改）
          </summary>
          <div style={{ fontSize: 11, color: "var(--muted)", marginTop: 4, lineHeight: 1.7 }}>
            这些位置可能指的是另一个实体（例如反派本来就叫这个名字），
            所以引擎只报告、不替换。请确认后再手动处理。
          </div>
          <ul style={{ margin: "4px 0 0", paddingLeft: 18, color: "var(--muted)", fontSize: 11 }}>
            {fix.remaining_references.map((r, i) => (
              <li key={i}>
                <FieldLabel fieldPaths={[r.field_path]} data={data} />：{short(r.snippet, 40)}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

/**
 * 一条审计问题的修改方案（只读）。
 *
 * `suggested_fix` 描述的是「往哪个方向改」：可以点名多个字段、可以是自然语言，
 * 所以这里只展示，不提供「一键写回」——写字段必须走「一键修复」（模型给编辑
 * 清单、引擎逐条校验）或作者手动改。早期把这条文本直接写进字段，字段里就躺着
 * 一句修改说明，下一轮审计立刻判成硬冲突。
 */
function SuggestionRow({ suggestedFix }: { suggestedFix?: string | null }): ReactNode {
  if (!suggestedFix) return null;
  return (
    <div style={{ marginTop: 3, color: "var(--muted)", lineHeight: 1.6 }}>
      修改方案：{suggestedFix}
    </div>
  );
}

function issueText(issue?: string | null): string {
  const text = (issue ?? "").trim();
  return text || "（模型没给出问题描述，建议人工复核该字段）";
}

/**
 * 审计结论的时间戳与来源。
 *
 * 明细本身可能与上一次完全相同（内容没改，或者模型给了同样的结论），此时页面上
 * 唯一能证明「这次点击确实跑了」的就是这一行。命中缓存时也必须写清是沿用的哪一次，
 * 否则「运行语义审计」按下去 0ms 返回同样的东西，作者只会以为按钮坏了。
 */
function auditStamp(report: AuditReport): string {
  const when = report.audited_at
    ? new Date(report.audited_at).toLocaleTimeString("zh-CN", {
        hour12: false,
        hour: "2-digit",
        minute: "2-digit",
      })
    : "";
  const counts = `硬冲突 ${report.blocking_conflicts.length} · 软警告 ${report.warnings.length}`;
  if (report.cached) {
    return `沿用${when ? ` ${when} ` : "上次"}的审计结论（内容未变）· ${counts}`;
  }
  return `本轮审计完成${when ? ` · ${when}` : ""} · ${counts}`;
}

export function DocumentAuditPanel({
  auditReport,
  onFixWarnings,
  onFixConflicts,
  isFixingWarnings = false,
  isFixingConflicts = false,
  fixResult,
  data,
}: DocumentAuditPanelProps) {
  if (!auditReport && !fixResult) return null;

  // 修复结果按作用域归位：修硬冲突的结果要落在红块里，不能被当成「警告修复明细」
  // 塞进黄块——那会让作者以为修的是软警告。
  const conflictFix = fixResult?.scope === "blocking" ? fixResult : null;
  const softFix = fixResult && fixResult.scope !== "blocking" ? fixResult : null;
  const blocking = auditReport?.blocking_conflicts ?? [];
  const warnings = auditReport?.warnings ?? [];

  return (
    <div style={{ display: "grid", gap: 6 }}>
      {auditReport && (
        <div style={{ fontSize: 11, color: "var(--muted)" }}>🕒 {auditStamp(auditReport)}</div>
      )}
      {auditReport?.phase === "skeleton" && (
        <div style={{ fontSize: 11, color: "var(--muted)", lineHeight: 1.6 }}>
          本轮按<b>骨架</b>审计：外貌、声线、道具外观、揭示路径等扩写字段此刻本来就不该有内容，
          不计入阻断（补齐后终审会按全量再查一次）。
        </div>
      )}
      {(blocking.length > 0 || conflictFix) && (
        <div
          style={{
            backgroundColor: "rgba(217, 124, 109, 0.09)",
            border: "1px solid rgba(217, 124, 109, 0.27)",
            borderRadius: 6,
            padding: "8px 12px",
            fontSize: 12,
            color: "var(--bad)",
            lineHeight: 1.6,
          }}
        >
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              gap: 10,
              marginBottom: 2,
            }}
          >
            <span style={{ fontWeight: 600 }}>
              ⛔ 发现 {blocking.length} 处阻断性硬冲突（必须修复后才能确认进入下一步）：
            </span>
            {onFixConflicts && blocking.length > 0 && (
              <button
                type="button"
                className="ghost"
                disabled={isFixingConflicts}
                onClick={onFixConflicts}
                title="模型给出替换值，引擎逐条校验后写入，只改冲突点名的字段；改完立刻复审"
                style={{
                  flex: "0 0 auto",
                  fontSize: 12,
                  color: isFixingConflicts ? "var(--muted)" : "var(--bad)",
                  border: "1px solid rgba(217, 124, 109, 0.45)",
                  borderRadius: 4,
                  padding: "4px 10px",
                  cursor: isFixingConflicts ? "not-allowed" : "pointer",
                  whiteSpace: "nowrap",
                }}
              >
                {isFixingConflicts ? "修复并复审中…（约 1 分钟）" : "🛠 一键修复硬冲突"}
              </button>
            )}
          </div>
          {blocking.length > 0 && (
            <ul style={{ margin: 0, paddingLeft: 18 }}>
              {blocking.map((b, i) => (
                <li key={i}>
                  <FieldLabel fieldPaths={b.field_paths} data={data} /> {issueText(b.issue)}
                  <SuggestionRow suggestedFix={b.suggested_fix} />
                </li>
              ))}
            </ul>
          )}
          {conflictFix && (
            <div
              style={{
                marginTop: 8,
                borderTop: "1px dashed rgba(217, 124, 109, 0.4)",
                paddingTop: 8,
              }}
            >
              <FixResultBlock fix={conflictFix} data={data} />
            </div>
          )}
        </div>
      )}

      {/* 软警告与一键修复结果整合在一个块里：修复明细在上，剩余警告在下 */}
      {(warnings.length > 0 || softFix) && (
        <div
          style={{
            backgroundColor: "rgba(212, 169, 85, 0.094)",
            border: "1px solid rgba(212, 169, 85, 0.267)",
            borderRadius: 6,
            padding: "8px 12px",
            fontSize: 12,
            color: "var(--warn)",
            lineHeight: 1.6,
          }}
        >
          {/* 修复明细（applied / skipped / remaining_references / blocking_after） */}
          {softFix && <FixResultBlock fix={softFix} data={data} />}

          {/* 复审后的剩余警告 + 重试按钮 */}
          {warnings.length > 0 && (
            <div
              style={{
                marginTop: softFix ? 8 : 0,
                borderTop: softFix ? "1px dashed rgba(212, 169, 85, 0.333)" : "none",
                paddingTop: softFix ? 8 : 0,
              }}
            >
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  gap: 10,
                  marginBottom: 2,
                }}
              >
                <span style={{ fontWeight: 600, color: "var(--warn)" }}>
                  💡 发现 {warnings.length} 处软警告（建议参考微调，或在确认时选择忽略）：
                </span>
                {onFixWarnings && (
                  <button
                    type="button"
                    className="ghost"
                    disabled={isFixingWarnings}
                    onClick={onFixWarnings}
                    title="只改警告点名的字段；同一份数据的镜像副本会自动同步；改完立刻复审"
                    style={{
                      flex: "0 0 auto",
                      fontSize: 12,
                      color: isFixingWarnings ? "var(--muted)" : "var(--warn)",
                      border: "1px solid rgba(212, 169, 85, 0.400)",
                      borderRadius: 4,
                      padding: "4px 10px",
                      cursor: isFixingWarnings ? "not-allowed" : "pointer",
                      whiteSpace: "nowrap",
                    }}
                  >
                    {isFixingWarnings ? "修复并复审中…（约 1 分钟）" : "🪄 一键修复全部警告"}
                  </button>
                )}
              </div>
              <ul style={{ margin: 0, paddingLeft: 18 }}>
                {warnings.map((w, i) => (
                  <li key={i}>
                    <FieldLabel fieldPaths={w.field_paths} data={data} /> {issueText(w.issue)}
                    <SuggestionRow suggestedFix={w.suggested_fix} />
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {auditReport &&
        auditReport.passed &&
        auditReport.blocking_conflicts.length === 0 &&
        auditReport.warnings.length === 0 && (
          <div
            style={{
              fontSize: 12,
              color: "var(--good)",
              padding: "4px 8px",
              display: "flex",
              alignItems: "center",
              gap: 6,
            }}
          >
            <span>✓ 双层一致性审计已通过，本设定与原文及上游完全自洽</span>
          </div>
        )}
    </div>
  );
}
