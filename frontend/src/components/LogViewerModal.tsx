import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type { LLMLogEntry, SystemLogEntry } from "../types";
import { Badge, errorText, Spinner } from "./ui";

interface Props {
  open: boolean;
  onClose: () => void;
  projectId?: string | null;
}

/** 释放了多少字节——用 1.2 MB 比 1258291 好读。 */
function formatBytes(bytes: number): string {
  if (bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${unit === 0 ? value.toFixed(0) : value.toFixed(1)} ${units[unit]}`;
}

interface LogGroup {
  key: string;
  /** 导演轮次；null 表示这条记录不属于任何一轮（渲染、校审等）。 */
  roundNo: number | null;
  entries: LLMLogEntry[];
}

/**
 * 按导演轮次分组（评审 D6-3）。
 *
 * 一「轮」可能触发多次调用（3 个选项 + 试演 + 自定义抽取），平铺列表会让
 * 「这一轮花了 5 次调用」看起来像「5 轮」。同一轮次号在不同会话里会重复，
 * 所以分组键带上 chapter_id。
 */
function groupByRound(entries: LLMLogEntry[]): LogGroup[] {
  const groups: LogGroup[] = [];
  const index = new Map<string, LogGroup>();
  for (const entry of entries) {
    const roundNo = typeof entry.round_no === "number" ? entry.round_no : null;
    const key = roundNo == null ? "none" : `${entry.chapter_id ?? ""}#${roundNo}`;
    let group = index.get(key);
    if (!group) {
      group = { key, roundNo, entries: [] };
      index.set(key, group);
      groups.push(group);
    }
    group.entries.push(entry);
  }
  return groups;
}

export function LogViewerModal({ open, onClose, projectId }: Props) {
  const [activeTab, setActiveTab] = useState<"llm" | "system">("llm");
  const [llmLogs, setLlmLogs] = useState<LLMLogEntry[]>([]);
  const [systemLogs, setSystemLogs] = useState<SystemLogEntry[]>([]);
  const [selectedLlmLog, setSelectedLlmLog] = useState<LLMLogEntry | null>(null);

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  /** 清理日志是不可撤销操作，必须先在确认弹窗里过一道。 */
  const [confirmClear, setConfirmClear] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [clearNotice, setClearNotice] = useState("");

  // Filters
  const [nodeFilter, setNodeFilter] = useState<string>("");
  const [statusFilter, setStatusFilter] = useState<string>("");
  // Off by default: the log viewer sits in the global top bar, and silently
  // scoping it to the open project made it look empty whenever the newest
  // calls belonged to another project.
  const [onlyThisProject, setOnlyThisProject] = useState(false);
  const [systemLevel, setSystemLevel] = useState<string>("");
  const [systemSearch, setSystemSearch] = useState<string>("");

  const fetchLogs = async () => {
    setLoading(true);
    setError("");
    try {
      if (activeTab === "llm") {
        const rows = await api.getLLMLogs({
          limit: 100,
          node: nodeFilter || undefined,
          status: statusFilter || undefined,
          project_id: onlyThisProject && projectId ? projectId : undefined,
        });
        setLlmLogs(rows);
        // Re-resolve the selection by id: a refresh replaces the array, so the
        // previously captured object would keep rendering stale content.
        setSelectedLlmLog((prev) => {
          if (!prev) return rows[0] ?? null;
          return rows.find((row) => row.id === prev.id) ?? rows[0] ?? null;
        });
      } else {
        const rows = await api.getSystemLogs({
          limit: 150,
          level: systemLevel || undefined,
          search: systemSearch || undefined,
        });
        setSystemLogs(rows);
      }
    } catch (err) {
      setError(errorText(err));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!open) return;
    fetchLogs();
  }, [open, activeTab, nodeFilter, statusFilter, onlyThisProject, systemLevel, systemSearch, projectId]);

  // 关窗后把确认态和提示清掉，下次打开是干净的。
  useEffect(() => {
    if (open) return;
    setConfirmClear(false);
    setClearNotice("");
    setError("");
  }, [open]);

  /**
   * 一键清理：内存缓冲 + 落盘日志 + 轮转备份。
   * 清完立刻回读一次——列表里会出现「这次 DELETE 请求」那条系统日志，
   * 那是真实发生的请求，留着它反而能证明清理成功。
   */
  async function runClear() {
    setClearing(true);
    setError("");
    try {
      const result = await api.clearLogs();
      const parts = [
        `已清理 ${result.llm_memory_entries + result.system_memory_entries} 条内存记录`,
        `${result.files.filter((file) => file.action === "truncated").length} 个日志文件`,
      ];
      if (result.removed_backups.length > 0) {
        parts.push(`${result.removed_backups.length} 个轮转备份`);
      }
      setClearNotice(`${parts.join("、")}，释放 ${formatBytes(result.bytes_freed)}。`);
      setLlmLogs([]);
      setSystemLogs([]);
      setSelectedLlmLog(null);
      setConfirmClear(false);
      await fetchLogs();
    } catch (err) {
      setError(errorText(err));
      setConfirmClear(false);
    } finally {
      setClearing(false);
    }
  }

  const llmGroups = useMemo(() => groupByRound(llmLogs), [llmLogs]);
  const roundCount = useMemo(
    () => llmGroups.filter((group) => group.roundNo != null).length,
    [llmGroups],
  );

  if (!open) return null;

  return (
    <div
      style={{
        position: "fixed",
        inset: 0,
        backgroundColor: "rgba(0,0,0,0.7)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        zIndex: 1000,
        backdropFilter: "blur(4px)",
      }}
    >
      <div
        style={{
          width: "95%",
          maxWidth: 1050,
          height: "88vh",
          backgroundColor: "#161b22",
          border: "1px solid #30363d",
          borderRadius: 8,
          display: "flex",
          flexDirection: "column",
          boxShadow: "0 20px 45px rgba(0,0,0,0.75)",
          color: "#e6edf3",
        }}
      >
        {/* Header */}
        <div
          style={{
            padding: "14px 20px",
            borderBottom: "1px solid #30363d",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
            <h3 style={{ margin: 0, fontSize: 16, fontWeight: 600 }}>系统运行与大模型交互日志</h3>
            <div style={{ display: "flex", gap: 6, backgroundColor: "#0d1117", padding: 3, borderRadius: 6 }}>
              <button
                onClick={() => setActiveTab("llm")}
                style={{
                  padding: "4px 12px",
                  fontSize: 12,
                  borderRadius: 4,
                  border: "none",
                  backgroundColor: activeTab === "llm" ? "#21262d" : "transparent",
                  color: activeTab === "llm" ? "#58a6ff" : "#8b949e",
                  fontWeight: activeTab === "llm" ? 600 : 400,
                  cursor: "pointer",
                }}
              >
                大模型输入输出日志 (LLM I/O)
              </button>
              <button
                onClick={() => setActiveTab("system")}
                style={{
                  padding: "4px 12px",
                  fontSize: 12,
                  borderRadius: 4,
                  border: "none",
                  backgroundColor: activeTab === "system" ? "#21262d" : "transparent",
                  color: activeTab === "system" ? "#58a6ff" : "#8b949e",
                  fontWeight: activeTab === "system" ? 600 : 400,
                  cursor: "pointer",
                }}
              >
                系统运行日志 (System Logs)
              </button>
            </div>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <button
              className="ghost"
              onClick={() => setConfirmClear(true)}
              disabled={loading || clearing}
              title="清空内存缓冲、日志文件与轮转备份（不可撤销）"
              style={{
                border: "1px solid rgba(217,124,109,0.45)",
                borderRadius: 4,
                padding: "4px 10px",
                color: "#ff7b72",
                cursor: "pointer",
              }}
            >
              🗑 一键清理
            </button>
            <button
              className="ghost"
              onClick={fetchLogs}
              disabled={loading}
              style={{ border: "1px solid #30363d", borderRadius: 4, padding: "4px 10px", cursor: "pointer" }}
            >
              {loading ? "刷新中..." : "刷新"}
            </button>
            <button
              onClick={onClose}
              style={{
                background: "none",
                border: "none",
                color: "#8b949e",
                fontSize: 22,
                cursor: "pointer",
                lineHeight: 1,
              }}
            >
              ×
            </button>
          </div>
        </div>

        {/* Filter Bar */}
        <div
          style={{
            padding: "8px 20px",
            borderBottom: "1px solid #21262d",
            backgroundColor: "#0d1117",
            display: "flex",
            flexWrap: "wrap",
            gap: 12,
            rowGap: 8,
            alignItems: "center",
            fontSize: 12,
          }}
        >
          {activeTab === "llm" ? (
            <>
              <span style={{ color: "#8b949e", whiteSpace: "nowrap" }}>筛选节点:</span>
              <select
                value={nodeFilter}
                onChange={(e) => setNodeFilter(e.target.value)}
                style={{
                  padding: "4px 8px",
                  backgroundColor: "#161b22",
                  border: "1px solid #30363d",
                  color: "#c9d1d9",
                  borderRadius: 4,
                  fontSize: 12,
                  maxWidth: 200,
                }}
              >
                <option value="">全部节点</option>
                <option value="director">Director (导演选项)</option>
                <option value="actor">Actor (角色试演)</option>
                <option value="narrator">Narrator (正文渲染)</option>
                <option value="reviewer">Reviewer (商业校审)</option>
                <option value="delta_extractor">DeltaExtractor (自定义输入)</option>
              </select>

              <span style={{ color: "#8b949e", whiteSpace: "nowrap" }}>状态:</span>
              <select
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
                style={{
                  padding: "4px 8px",
                  backgroundColor: "#161b22",
                  border: "1px solid #30363d",
                  color: "#c9d1d9",
                  borderRadius: 4,
                  fontSize: 12,
                  maxWidth: 160,
                }}
              >
                <option value="">全部状态</option>
                <option value="SUCCESS">成功 (SUCCESS)</option>
                <option value="FALLBACK">降级 (FALLBACK)</option>
                <option value="ERROR">错误 (ERROR)</option>
                <option value="EMPTY">空输出 (EMPTY)</option>
              </select>

              {projectId && (
                <label
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 4,
                    color: "#8b949e",
                    cursor: "pointer",
                    whiteSpace: "nowrap",
                  }}
                >
                  <input
                    type="checkbox"
                    checked={onlyThisProject}
                    onChange={(e) => setOnlyThisProject(e.target.checked)}
                  />
                  仅当前项目
                </label>
              )}

              <span style={{ color: "#8b949e", marginLeft: "auto", whiteSpace: "nowrap" }}>
                共 {llmLogs.length} 条记录
                {roundCount > 0 && ` · ${roundCount} 轮`}
              </span>
            </>
          ) : (
            <>
              <span style={{ color: "#8b949e" }}>日志级别:</span>
              <select
                value={systemLevel}
                onChange={(e) => setSystemLevel(e.target.value)}
                style={{
                  padding: "4px 8px",
                  backgroundColor: "#161b22",
                  border: "1px solid #30363d",
                  color: "#c9d1d9",
                  borderRadius: 4,
                  fontSize: 12,
                }}
              >
                <option value="">全部级别</option>
                <option value="INFO">INFO</option>
                <option value="WARNING">WARNING</option>
                <option value="ERROR">ERROR</option>
              </select>

              <span style={{ color: "#8b949e", marginLeft: 8 }}>搜索:</span>
              <input
                type="text"
                placeholder="搜索日志关键字..."
                value={systemSearch}
                onChange={(e) => setSystemSearch(e.target.value)}
                style={{
                  padding: "4px 8px",
                  backgroundColor: "#161b22",
                  border: "1px solid #30363d",
                  color: "#c9d1d9",
                  borderRadius: 4,
                  fontSize: 12,
                  width: 200,
                }}
              />

              <span style={{ color: "#8b949e", marginLeft: "auto" }}>
                共 {systemLogs.length} 条日志
              </span>
            </>
          )}
        </div>

        {clearNotice && (
          <div
            style={{
              padding: "8px 20px",
              borderBottom: "1px solid #21262d",
              backgroundColor: "rgba(63,185,80,0.12)",
              color: "#7ee787",
              fontSize: 12,
            }}
          >
            {clearNotice}
          </div>
        )}

        {/* Content Body */}
        <div style={{ flex: 1, display: "flex", overflow: "hidden" }}>
          {error && (
            <div style={{ padding: 16, color: "#ff7b72", width: "100%" }}>
              加载日志失败: {error}
            </div>
          )}

          {activeTab === "llm" ? (
            <div style={{ display: "flex", width: "100%", height: "100%" }}>
              {/* Left Column: LLM Calls List */}
              <div
                style={{
                  width: 380,
                  borderRight: "1px solid #30363d",
                  overflowY: "auto",
                  backgroundColor: "#0d1117",
                }}
              >
                {llmLogs.length === 0 ? (
                  <div style={{ padding: 20, textAlign: "center", color: "#8b949e" }}>
                    <div style={{ marginBottom: 6 }}>暂无大模型交互记录</div>
                    <div style={{ fontSize: 11, color: "#7d8590" }}>
                      {onlyThisProject
                        ? "当前只显示本项目调用，取消「仅当前项目」可查看全部"
                        : nodeFilter || statusFilter
                        ? "当前筛选条件下没有记录，试试放宽筛选"
                        : "还没有调用记录，或 logs/llm.jsonl 不存在"}
                    </div>
                  </div>
                ) : (
                  llmGroups.map((group) => (
                    <div key={group.key}>
                      <div
                        style={{
                          position: "sticky",
                          top: 0,
                          zIndex: 1,
                          padding: "6px 14px",
                          backgroundColor: "#161b22",
                          borderBottom: "1px solid #30363d",
                          fontSize: 11,
                          color: "#8b949e",
                          display: "flex",
                          justifyContent: "space-between",
                          gap: 8,
                        }}
                      >
                        <b style={{ color: "#c9a96b" }}>
                          {group.roundNo == null ? "非轮次调用" : `Round #${group.roundNo}`}
                        </b>
                        <span>{group.entries.length} 次调用</span>
                      </div>
                      {group.entries.map((entry) => {
                        const isSelected = selectedLlmLog?.id === entry.id;
                        const tone: "good" | "warn" | "bad" =
                          entry.status === "SUCCESS"
                            ? "good"
                            : entry.status === "FALLBACK"
                            ? "warn"
                            : "bad";
                        return (
                          <div
                            key={entry.id}
                            onClick={() => setSelectedLlmLog(entry)}
                            style={{
                              padding: "10px 14px",
                              borderBottom: "1px solid #21262d",
                              backgroundColor: isSelected ? "rgba(56,139,253,0.15)" : "transparent",
                              cursor: "pointer",
                              transition: "background-color 0.15s",
                            }}
                          >
                            <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 4 }}>
                              <span style={{ fontWeight: 600, fontSize: 13, color: "#e6edf3" }}>
                                {entry.node.toUpperCase()}
                              </span>
                              <Badge tone={tone}>{entry.status}</Badge>
                            </div>
                            <div style={{ fontSize: 11, color: "#8b949e", marginBottom: 4 }}>
                              {entry.timestamp} | {entry.model} ({entry.provider})
                            </div>
                            <div style={{ display: "flex", gap: 10, fontSize: 11, color: "#7d8590" }}>
                              <span>耗时: {entry.metrics.latency_ms}ms</span>
                              <span>In: {entry.metrics.input_tokens}</span>
                              <span>Out: {entry.metrics.output_tokens}</span>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  ))
                )}
              </div>

              {/* Right Column: Detailed LLM Input & Output View */}
              <div
                style={{
                  flex: 1,
                  overflowY: "auto",
                  padding: "16px 20px",
                  display: "flex",
                  flexDirection: "column",
                  gap: 14,
                }}
              >
                {selectedLlmLog ? (
                  <>
                    {/* Metadata Header */}
                    <div
                      style={{
                        padding: "10px 14px",
                        backgroundColor: "#0d1117",
                        borderRadius: 6,
                        border: "1px solid #21262d",
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                      }}
                    >
                      <div>
                        <div style={{ fontSize: 14, fontWeight: 600 }}>
                          [{selectedLlmLog.node.toUpperCase()}] 调用详情
                        </div>
                        <div style={{ fontSize: 11, color: "#8b949e", marginTop: 2 }}>
                          模型: {selectedLlmLog.model} | 提供商: {selectedLlmLog.provider} | 时间:{" "}
                          {selectedLlmLog.timestamp}
                        </div>
                      </div>
                      <div style={{ display: "flex", gap: 12, alignItems: "center", fontSize: 12 }}>
                        <span>
                          延迟: <strong>{selectedLlmLog.metrics.latency_ms}ms</strong>
                        </span>
                        <span>
                          Tokens: <strong>{selectedLlmLog.metrics.input_tokens}</strong> in /{" "}
                          <strong>{selectedLlmLog.metrics.output_tokens}</strong> out
                        </span>
                        <Badge
                          tone={
                            selectedLlmLog.status === "SUCCESS"
                              ? "good"
                              : selectedLlmLog.status === "FALLBACK"
                              ? "warn"
                              : "bad"
                          }
                        >
                          {selectedLlmLog.status}
                        </Badge>
                      </div>
                    </div>

                    {selectedLlmLog.error && (
                      <div
                        style={{
                          padding: "10px 12px",
                          backgroundColor: "rgba(248,81,73,0.15)",
                          border: "1px solid #f85149",
                          borderRadius: 6,
                          color: "#ff7b72",
                          fontSize: 12,
                        }}
                      >
                        <strong>调用异常/降级原因：</strong>
                        <div>{selectedLlmLog.error}</div>
                      </div>
                    )}

                    {/* INPUT Section */}
                    <div>
                      <div
                        style={{
                          fontSize: 13,
                          fontWeight: 600,
                          color: "#58a6ff",
                          marginBottom: 6,
                          display: "flex",
                          alignItems: "center",
                          gap: 6,
                        }}
                      >
                        <span>📥 完整输入 (Prompt / Messages)</span>
                        <span style={{ fontSize: 11, color: "#8b949e" }}>
                          ({selectedLlmLog.input.messages.length} 条消息)
                        </span>
                      </div>
                      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                        {selectedLlmLog.input.messages.length === 0 && (
                          <div style={{ fontSize: 12, color: "#8b949e" }}>
                            这条调用没有记录到消息（旧版本日志或调用方未传 messages）。
                          </div>
                        )}
                        {selectedLlmLog.input.messages.map((m, idx) => (
                          <div
                            key={idx}
                            style={{
                              backgroundColor: "#0d1117",
                              border: "1px solid #21262d",
                              borderRadius: 6,
                              padding: "10px 12px",
                            }}
                          >
                            <div
                              style={{
                                fontSize: 11,
                                fontWeight: 600,
                                color: m.role === "system" ? "#d29922" : "#58a6ff",
                                marginBottom: 4,
                                textTransform: "uppercase",
                              }}
                            >
                              [{m.role}]
                            </div>
                            <pre
                              style={{
                                margin: 0,
                                whiteSpace: "pre-wrap",
                                wordBreak: "break-word",
                                fontSize: 12,
                                fontFamily: "monospace",
                                color: "#c9d1d9",
                                lineHeight: 1.5,
                              }}
                            >
                              {m.content}
                            </pre>
                          </div>
                        ))}
                      </div>
                    </div>

                    {/* OUTPUT Section */}
                    <div>
                      <div
                        style={{
                          fontSize: 13,
                          fontWeight: 600,
                          color: "#3fb950",
                          marginBottom: 6,
                        }}
                      >
                        📤 完整大模型输出 (Generated Output)
                      </div>
                      <div
                        style={{
                          backgroundColor: "#0d1117",
                          border: "1px solid #21262d",
                          borderRadius: 6,
                          padding: "12px",
                        }}
                      >
                        <pre
                          style={{
                            margin: 0,
                            whiteSpace: "pre-wrap",
                            wordBreak: "break-word",
                            fontSize: 12,
                            fontFamily: "monospace",
                            color: "#c9d1d9",
                            lineHeight: 1.5,
                          }}
                        >
                          {selectedLlmLog.output.raw_content || "（无原始内容）"}
                        </pre>
                      </div>

                      {!selectedLlmLog.output.raw_content &&
                        !selectedLlmLog.output.parsed_json && (
                          <div style={{ fontSize: 12, color: "#d29922", marginTop: 6 }}>
                            {selectedLlmLog.status === "EMPTY"
                              ? "这条调用没有返回内容：fake provider 缺少 fallback_fn，或上游模型返回空。"
                              : "这条调用没有输出内容。旧版本把空输出记成 SUCCESS，修复后新记录会标为 EMPTY。"}
                          </div>
                        )}

                      {Boolean(selectedLlmLog.output.parsed_json) && (
                        <div style={{ marginTop: 10 }}>
                          <div style={{ fontSize: 12, color: "#8b949e", marginBottom: 4 }}>
                            结构化解析结果 (Parsed JSON):
                          </div>
                          <pre
                            style={{
                              margin: 0,
                              backgroundColor: "#0d1117",
                              border: "1px solid #30363d",
                              borderRadius: 6,
                              padding: "10px",
                              fontSize: 11,
                              fontFamily: "monospace",
                              color: "#7ee787",
                              overflowX: "auto",
                            }}
                          >
                            {JSON.stringify(selectedLlmLog.output.parsed_json, null, 2)}
                          </pre>
                        </div>
                      )}
                    </div>
                  </>
                ) : (
                  <div style={{ padding: 40, textAlign: "center", color: "#8b949e" }}>
                    请选择左侧的大模型交互调用查看输入输出详情
                  </div>
                )}
              </div>
            </div>
          ) : (
            /* System Logs Tab */
            <div
              style={{
                flex: 1,
                overflowY: "auto",
                padding: "12px 16px",
                fontFamily: "monospace",
                fontSize: 12,
                backgroundColor: "#0d1117",
              }}
            >
              {systemLogs.length === 0 ? (
                <div style={{ color: "#8b949e", textAlign: "center", padding: 20 }}>
                  暂无系统运行日志
                </div>
              ) : (
                systemLogs.map((log) => {
                  const levelColor =
                    log.level === "ERROR"
                      ? "#ff7b72"
                      : log.level === "WARNING"
                      ? "#d29922"
                      : "#8b949e";
                  return (
                    <div
                      key={log.id}
                      style={{
                        padding: "4px 0",
                        borderBottom: "1px solid rgba(255,255,255,0.03)",
                        display: "flex",
                        gap: 10,
                        alignItems: "flex-start",
                      }}
                    >
                      <span style={{ color: "#484f58", whiteSpace: "nowrap" }}>
                        {log.timestamp}
                      </span>
                      <span
                        style={{
                          color: levelColor,
                          fontWeight: 600,
                          minWidth: 60,
                          textAlign: "right",
                        }}
                      >
                        [{log.level}]
                      </span>
                      <span style={{ color: "#58a6ff", whiteSpace: "nowrap" }}>
                        {log.name}:
                      </span>
                      <span style={{ color: "#c9d1d9", wordBreak: "break-word" }}>
                        {log.message}
                      </span>
                    </div>
                  );
                })
              )}
            </div>
          )}
        </div>

        {/* 清理确认：不可撤销，先把「会删掉什么、不会删什么」讲清楚 */}
        {confirmClear && (
          <div
            className="modal-backdrop"
            style={{ zIndex: 1100 }}
            onClick={() => !clearing && setConfirmClear(false)}
          >
            <div className="modal shelf-dialog" onClick={(event) => event.stopPropagation()}>
              <h3>🗑 清理所有运行日志</h3>
              <p className="muted small" style={{ marginTop: 0 }}>
                这个操作不可撤销，清完就找不回来了。
              </p>
              <ul className="shelf-impact">
                <li>清空内存缓冲中的全部日志记录（LLM 交互 + 系统运行）</li>
                <li>截断 logs/llm.jsonl、logs/llm.log、logs/noveldirector.log</li>
                <li>删除上述日志的轮转备份（.1 / .2 …）</li>
                <li>不影响项目数据、状态版本、正文版本与审计链</li>
              </ul>
              <div className="shelf-dialog-actions">
                <button
                  className="ghost"
                  onClick={() => setConfirmClear(false)}
                  disabled={clearing}
                >
                  取消
                </button>
                <button className="primary danger-btn" onClick={runClear} disabled={clearing}>
                  {clearing ? <Spinner label="清理中…" /> : "确认清理"}
                </button>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
