import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type { LLMLogEntry, SystemLogEntry } from "../types";
import { Badge, errorText, Notice, Spinner } from "./ui";

interface Props {
  open: boolean;
  onClose: () => void;
  projectId?: string | null;
}

const NODE_DEFAULT_TASK_NAMES: Record<string, string> = {
  onboarding: "建书阶段分析",
  kernel: "构建故事核心 (Kernel)",
  bible: "提炼世界设定 (Bible)",
  genesis: "生成开篇基线 (Genesis)",
  opening_options: "设计开局切入点",
  architecture: "构建叙事架构 (Architecture)",
  contract: "立约叙事契约 (Contract)",
  director: "构思剧情走向 (Director)",
  actor: "剧情走向试演 (Actor)",
  delta_extractor: "自定义剧情抽取",
  narrator: "正文分段渲染 (Narrator)",
  reviewer: "正文质量校审 (Reviewer)",
  render: "正文渲染生成",
  chapter_direction: "章级走向设计",
  scene_design: "场次设计",
  beat_design: "节拍设计",
  delta: "状态增量分析",
  validation: "一致性校验",
};

export function formatTaskName(entry: LLMLogEntry): string {
  if (entry.task_name && entry.task_name.trim()) {
    return entry.task_name;
  }
  const key = entry.node ? entry.node.toLowerCase() : "";
  return NODE_DEFAULT_TASK_NAMES[key] || entry.node.toUpperCase();
}

/**
 * 状态的中文说法。
 *
 * 三个终态必须分开：作者点了终止、模型真的失败、后端重启导致没等到回应——
 * 对作者意味着完全不同的下一步（重跑 / 排查 / 重跑但注意别撞上未完成的写入）。
 * 合成一个「失败」等于把诊断信息丢掉。
 */
function statusLabel(status: LLMLogEntry["status"]): string {
  switch (status) {
    case "PENDING":
      return "⏳ 进行中";
    case "SUCCESS":
      return "已完成";
    case "FALLBACK":
      return "降级返回";
    case "TRUNCATED":
      return "输出被截断";
    case "TIMEOUT":
      return "请求超时";
    case "CANCELLED":
      return "已终止";
    case "ABANDONED":
      return "连接中断";
    case "EMPTY":
      return "空输出";
    default:
      return "失败";
  }
}

/**
 * 状态色调。`已终止` 用中性灰而不是红：它是作者自己的选择，不是事故；
 * 红色留给「模型/网络真的出错」。
 */
function statusTone(status: LLMLogEntry["status"]): "neutral" | "good" | "warn" | "bad" {
  if (status === "SUCCESS") return "good";
  if (status === "PENDING" || status === "FALLBACK" || status === "TRUNCATED") return "warn";
  if (status === "CANCELLED" || status === "ABANDONED") return "neutral";
  return "bad";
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

function renderResponseFormat(rf: unknown): string {
  if (!rf || rf === "none") return "无 (自由思考/文本模式)";
  if (rf === "json_object") return "json_object (JSON模式)";
  if (typeof rf === "object" && rf !== null) {
    const obj = rf as Record<string, unknown>;
    if (obj.type === "json_schema") {
      // 新日志里 name 被提到顶层（schema 正文已摘要掉）；旧日志还在 json_schema 里。
      const name =
        (obj.name as string | undefined) ??
        (obj.json_schema as { name?: string } | undefined)?.name;
      return name ? `json_schema (${name})` : "json_schema (严格结构化)";
    }
    if (obj.type === "json_object") return "json_object (JSON模式)";
    return JSON.stringify(rf);
  }
  return String(rf);
}

/** 后端 `diagnostics.thinking_mode` 取值 → 徽章文案。 */
const THINKING_MODE_LABEL: Record<string, string> = {
  enabled_by_config: "配置强制开启",
  enabled_whitelist: "模型名命中白名单",
  enabled_local_default: "本地端点默认按思考模型处理",
  disabled_by_config: "配置关闭",
  disabled_via_no_think: "本节点要求关闭",
};

/** 这些键属于「网关诊断」，不是发给模型的参数，不该出现在请求参数面板里。 */
const NON_REQUEST_KEYS = new Set([
  "http_payload",
  "diagnostics",
  "is_reasoning_model",
  "messages",
]);

/**
 * 请求参数面板要显示的东西：模型、温度、max_tokens、stream、enable_thinking、
 * response_format…… 也就是「这次请求到底带上了什么」。
 *
 * `response_format.json_schema.schema` 是整棵 Pydantic schema（真实样本 4833 字符），
 * 摊开在面板里等于一屏乱码。新日志后端已经压成摘要；这里再兜一次是为了
 * **旧日志**——它们已经带着全文落盘了，前端不兜就会一直难看。
 */
export function compactRequestParams(parameters?: Record<string, unknown>) {
  const params = parameters ?? {};
  const raw = (params.http_payload as Record<string, unknown>) ?? params;
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(raw)) {
    if (NON_REQUEST_KEYS.has(key)) continue;
    out[key] = key === "response_format" ? compactResponseFormat(value) : value;
  }
  return out;
}

function compactResponseFormat(value: unknown): unknown {
  if (!value || typeof value !== "object") return value;
  const rf = value as Record<string, any>;
  if (rf.type !== "json_schema") return rf;
  const js = rf.json_schema ?? {};
  if (!js.schema) return rf; // 后端已摘要过
  const props = js.schema?.properties;
  return {
    type: "json_schema",
    name: js.name,
    strict: js.strict,
    fields: props && typeof props === "object" ? Object.keys(props).length : null,
    schema_chars: JSON.stringify(js.schema).length,
  };
}

/**
 * 思考机制徽章。
 *
 * 只回答一个问题：这次调用**按没按思考模型处理**。三个状态，一个图标。
 *
 * 刻意不展示两样东西：
 * - 「为什么」（`本地端点默认按思考模型处理` 之类）：它在 `title` 里，鼠标停上去
 *   就能看到。常驻在页面上是纯噪音，而排查时才需要它。
 * - 「实际思考 N tok」：面板顶部的 `🧠 思考: N / 📝 正文: M` 已经在说了，
 *   同一个数字在一屏里出现两次，读者会以为它们指的是不同东西。
 *
 * 例外是「未注入收敛指令」那一格：那里必须让人知道「模型自己在想，但我们没管它」，
 * 所以保留警示文案（token 数仍在顶部）。
 */
function renderThinkingBadge(entry: LLMLogEntry) {
  const p = entry.input.parameters || {};
  const diagnostics = (p.diagnostics ?? {}) as {
    thinking_mode?: unknown;
    thinking_reason?: unknown;
    is_reasoning_model?: unknown;
  };
  const mode = typeof diagnostics.thinking_mode === "string" ? diagnostics.thinking_mode : "";
  const reason = typeof diagnostics.thinking_reason === "string" ? diagnostics.thinking_reason : "";
  const reasoningTokens = Number(entry.metrics?.reasoning_tokens ?? 0);
  // 悬浮提示：短标签 + 后端给的长理由。两者都在，可见文字才敢省。
  const hint = [THINKING_MODE_LABEL[mode], reason].filter(Boolean).join("｜");

  // 后端已经给出判定来源，直接读它——不再用正则猜模型名。
  // 旧记录（本次改造之前落盘的）没有 diagnostics，才走下面的回退分支。
  if (mode) {
    if (mode === "disabled_by_config" || mode === "disabled_via_no_think") {
      return (
        <span style={{ color: "var(--bad)", fontWeight: 600 }} title={hint}>
          ❌ 关闭
        </span>
      );
    }
    if (mode.startsWith("enabled")) {
      return (
        <span style={{ color: "var(--accent)", fontWeight: 600 }} title={hint}>
          🧠 开启
        </span>
      );
    }
    // not_applicable：网关没按思考模型处理。但模型可能自己就在思考——
    // 这种「我们没管它、它却在想」的状态值得留一句，否则读者会以为没思考。
    if (reasoningTokens > 0) {
      return (
        <span style={{ color: "var(--warn)", fontWeight: 600 }} title={hint}>
          ⚠️ 未注入收敛指令
        </span>
      );
    }
    return (
      <span style={{ color: "var(--muted)" }} title={hint}>
        — 未启用
      </span>
    );
  }

  const isThinkingExplicitlyFalse =
    p.enable_thinking === false ||
    (p.chat_template_kwargs as { enable_thinking?: boolean } | undefined)?.enable_thinking === false;
  const isThinkingExplicitlyTrue = p.enable_thinking === true;
  const isReasoning =
    Boolean(p.is_reasoning_model) ||
    /inkling|deepseek-r1|qwq|reasoner|o1|o3/i.test(entry.model);

  if (isThinkingExplicitlyFalse) {
    return (
      <span style={{ color: "var(--bad)", fontWeight: 600 }} title="请求里带了 enable_thinking=false">
        ❌ 关闭
      </span>
    );
  }
  if (isThinkingExplicitlyTrue || isReasoning) {
    return (
      <span
        style={{ color: "var(--accent)", fontWeight: 600 }}
        title={isReasoning ? "模型名命中思考模型特征" : "请求里带了 enable_thinking=true"}
      >
        🧠 开启
      </span>
    );
  }
  if (reasoningTokens > 0) {
    return (
      <span style={{ color: "var(--warn)", fontWeight: 600 }} title="网关没标注为思考模型，但确实产生了思考 token">
        ⚠️ 未标注为思考模型
      </span>
    );
  }
  return <span style={{ color: "var(--muted)" }}>— 未启用</span>;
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
  /** 正在终止的条目 id：防止连点，也让按钮立刻有反馈。 */
  const [cancelling, setCancelling] = useState<Record<string, boolean>>({});
  const [cancelNotice, setCancelNotice] = useState("");

  const fetchLogs = async ({ silent = false }: { silent?: boolean } = {}) => {
    // 轮询走 silent：只有作者真的点了「刷新」才显示 loading 与错误，否则每 2 秒
    // 一次的自动刷新会让按钮一直停在「刷新中…」，失败时还会反复弹同一个错误。
    if (!silent) {
      setLoading(true);
      setError("");
    }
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
        // 轮询不改选中项：作者正在看某一条，不该每 2 秒被拽回第一条。
        if (!silent) {
          setSelectedLlmLog((prev) => {
            if (!prev) return rows[0] ?? null;
            return rows.find((row) => row.id === prev.id) ?? rows[0] ?? null;
          });
        } else {
          setSelectedLlmLog((prev) => (prev ? rows.find((row) => row.id === prev.id) ?? prev : prev));
        }
      } else {
        const rows = await api.getSystemLogs({
          limit: 150,
          level: systemLevel || undefined,
          search: systemSearch || undefined,
        });
        setSystemLogs(rows);
      }
    } catch (err) {
      if (!silent) setError(errorText(err));
    } finally {
      if (!silent) setLoading(false);
    }
  };

  useEffect(() => {
    if (!open) return;
    fetchLogs();
  }, [open, activeTab, nodeFilter, statusFilter, onlyThisProject, systemLevel, systemSearch, projectId]);

  /**
   * 自动刷新：一次模型调用可能几十秒（实测有 129 秒才超时的一轮），面板必须
   * 自己长出「进行中」再翻成结果，而不是要求作者每隔一会儿手点一次刷新。
   */
  useEffect(() => {
    if (!open) return;
    const timer = window.setInterval(() => {
      void fetchLogs({ silent: true });
    }, 2000);
    return () => window.clearInterval(timer);
  }, [open, activeTab, nodeFilter, statusFilter, onlyThisProject, systemLevel, systemSearch, projectId]);

  // 关窗后把确认态和提示清掉，下次打开是干净的。
  useEffect(() => {
    if (open) return;
    setConfirmClear(false);
    setClearNotice("");
    setCancelNotice("");
    setError("");
  }, [open]);

  /**
   * 终止一次模型调用。
   *
   * 任务 id 就是日志条目 id（后端把两者合成同一个对象），所以这里直接拿
   * `entry.id` 去调取消端点——不需要另建一张映射表。
   *
   * 不做二次确认：取消是可恢复的（重跑即可），确认框只会拖慢「赶紧停下」。
   * 但要说清后果——终止的是一次动作里**当前这一拍**，同一请求里的后续调用
   * 会一起停下（后端用请求级标记兜住），不会「停一拍、下一拍接着跑」。
   */
  async function handleCancel(entry: LLMLogEntry) {
    setCancelling((prev) => ({ ...prev, [entry.id]: true }));
    setCancelNotice("");
    try {
      await api.cancelTask(entry.id);
      setCancelNotice("已终止。日志仍完整保留这次的输入与已收到的输出，可直接重新执行。");
      // 立刻回读一次，别等 2 秒的轮询——作者点完就想看到状态变。
      await fetchLogs({ silent: true });
    } catch (err) {
      setCancelNotice(`终止失败：${errorText(err)}`);
    } finally {
      setCancelling((prev) => {
        const next = { ...prev };
        delete next[entry.id];
        return next;
      });
    }
  }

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
          backgroundColor: "var(--panel)",
          border: "1px solid var(--line)",
          borderRadius: 8,
          display: "flex",
          flexDirection: "column",
          boxShadow: "0 20px 45px rgba(0,0,0,0.75)",
          color: "var(--text)",
        }}
      >
        {/* Header */}
        <div
          style={{
            padding: "14px 20px",
            borderBottom: "1px solid var(--line)",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
            <h3 style={{ margin: 0, fontSize: 16, fontWeight: 600 }}>任务日志</h3>
            <div style={{ display: "flex", gap: 6, backgroundColor: "var(--bg)", padding: 3, borderRadius: 6 }}>
              <button
                onClick={() => setActiveTab("llm")}
                style={{
                  padding: "4px 12px",
                  fontSize: 12,
                  borderRadius: 4,
                  border: "none",
                  backgroundColor: activeTab === "llm" ? "var(--panel-2)" : "transparent",
                  color: activeTab === "llm" ? "var(--accent)" : "var(--muted)",
                  fontWeight: activeTab === "llm" ? 600 : 400,
                  cursor: "pointer",
                }}
              >
                大模型输入输出任务 (LLM I/O)
              </button>
              <button
                onClick={() => setActiveTab("system")}
                style={{
                  padding: "4px 12px",
                  fontSize: 12,
                  borderRadius: 4,
                  border: "none",
                  backgroundColor: activeTab === "system" ? "var(--panel-2)" : "transparent",
                  color: activeTab === "system" ? "var(--accent)" : "var(--muted)",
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
                color: "var(--bad)",
                cursor: "pointer",
              }}
            >
              🗑 一键清理
            </button>
            <button
              className="ghost"
              onClick={() => fetchLogs()}
              disabled={loading}
              style={{ border: "1px solid var(--line)", borderRadius: 4, padding: "4px 10px", cursor: "pointer" }}
            >
              {loading ? "刷新中..." : "刷新"}
            </button>
            <button
              onClick={onClose}
              style={{
                background: "none",
                border: "none",
                color: "var(--muted)",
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
            borderBottom: "1px solid var(--line-soft)",
            backgroundColor: "var(--bg)",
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
              <span style={{ color: "var(--muted)", whiteSpace: "nowrap" }}>筛选任务/节点:</span>
              <select
                value={nodeFilter}
                onChange={(e) => setNodeFilter(e.target.value)}
                style={{
                  padding: "4px 8px",
                  backgroundColor: "var(--panel)",
                  border: "1px solid var(--line)",
                  color: "var(--text)",
                  borderRadius: 4,
                  fontSize: 12,
                  maxWidth: 220,
                }}
              >
                <option value="">全部任务 / 节点</option>
                <option value="kernel">Kernel (构建故事核心)</option>
                <option value="bible">Bible (提炼世界设定)</option>
                <option value="genesis">Genesis (生成开篇基线)</option>
                <option value="opening_options">Opening (开局切入点)</option>
                <option value="architecture">Architecture (构建叙事架构)</option>
                <option value="contract">Contract (立约叙事契约)</option>
                <option value="onboarding">Onboarding (建书分析)</option>
                <option value="director">Director (构思剧情走向)</option>
                <option value="actor">Actor (剧情走向试演)</option>
                <option value="delta_extractor">DeltaExtractor (自定义抽取)</option>
                <option value="narrator">Narrator (正文分段渲染)</option>
                <option value="reviewer">Reviewer (正文质量校审)</option>
              </select>

              <span style={{ color: "var(--muted)", whiteSpace: "nowrap" }}>状态:</span>
              <select
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
                style={{
                  padding: "4px 8px",
                  backgroundColor: "var(--panel)",
                  border: "1px solid var(--line)",
                  color: "var(--text)",
                  borderRadius: 4,
                  fontSize: 12,
                  maxWidth: 160,
                }}
              >
                <option value="">全部状态</option>
                <option value="PENDING">进行中 (PENDING)</option>
                <option value="SUCCESS">成功 (SUCCESS)</option>
                <option value="FALLBACK">降级 (FALLBACK)</option>
                <option value="CANCELLED">已终止 (CANCELLED)</option>
                <option value="ERROR">错误 (ERROR)</option>
                <option value="TRUNCATED">输出被截断 (TRUNCATED)</option>
                <option value="TIMEOUT">请求超时 (TIMEOUT)</option>
                <option value="EMPTY">空输出 (EMPTY)</option>
                <option value="ABANDONED">未收到回应 (ABANDONED)</option>
              </select>

              {projectId && (
                <label
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 4,
                    color: "var(--muted)",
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

              <span style={{ color: "var(--muted)", marginLeft: "auto", whiteSpace: "nowrap" }}>
                共 {llmLogs.length} 条记录
                {roundCount > 0 && ` · ${roundCount} 轮`}
              </span>
            </>
          ) : (
            <>
              <span style={{ color: "var(--muted)" }}>日志级别:</span>
              <select
                value={systemLevel}
                onChange={(e) => setSystemLevel(e.target.value)}
                style={{
                  padding: "4px 8px",
                  backgroundColor: "var(--panel)",
                  border: "1px solid var(--line)",
                  color: "var(--text)",
                  borderRadius: 4,
                  fontSize: 12,
                }}
              >
                <option value="">全部级别</option>
                <option value="INFO">INFO</option>
                <option value="WARNING">WARNING</option>
                <option value="ERROR">ERROR</option>
              </select>

              <span style={{ color: "var(--muted)", marginLeft: 8 }}>搜索:</span>
              <input
                type="text"
                placeholder="搜索日志关键字..."
                value={systemSearch}
                onChange={(e) => setSystemSearch(e.target.value)}
                style={{
                  padding: "4px 8px",
                  backgroundColor: "var(--panel)",
                  border: "1px solid var(--line)",
                  color: "var(--text)",
                  borderRadius: 4,
                  fontSize: 12,
                  width: 200,
                }}
              />

              <span style={{ color: "var(--muted)", marginLeft: "auto" }}>
                共 {systemLogs.length} 条日志
              </span>
            </>
          )}
        </div>

        {clearNotice && (
          <div
            style={{
              padding: "8px 20px",
              borderBottom: "1px solid var(--line-soft)",
              backgroundColor: "rgba(116, 191, 156,0.12)",
              color: "var(--good)",
              fontSize: 12,
            }}
          >
            {clearNotice}
          </div>
        )}

        {/* Content Body */}
        <div style={{ flex: 1, display: "flex", overflow: "hidden" }}>
          {error && (
            <div style={{ padding: 16, color: "var(--bad)", width: "100%" }}>
              加载日志失败: {error}
            </div>
          )}

          {activeTab === "llm" ? (
            <div style={{ display: "flex", width: "100%", height: "100%" }}>
              {/* Left Column: LLM Calls List */}
              <div
                style={{
                  width: 380,
                  borderRight: "1px solid var(--line)",
                  overflowY: "auto",
                  backgroundColor: "var(--bg)",
                }}
              >
                {cancelNotice && (
                  <Notice
                    tone="warn"
                    key={cancelNotice}
                    icon="⏹"
                    style={{ margin: 10, fontSize: 12 }}
                    onDismiss={() => setCancelNotice("")}
                  >
                    {cancelNotice}
                  </Notice>
                )}
                {llmLogs.length === 0 ? (
                  <div style={{ padding: 20, textAlign: "center", color: "var(--muted)" }}>
                    <div style={{ marginBottom: 6 }}>暂无大模型交互记录</div>
                    <div style={{ fontSize: 11, color: "var(--muted)" }}>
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
                          backgroundColor: "var(--panel)",
                          borderBottom: "1px solid var(--line)",
                          fontSize: 11,
                          color: "var(--muted)",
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
                        const isPending = entry.status === "PENDING";
                        return (
                          <div
                            key={entry.id}
                            onClick={() => setSelectedLlmLog(entry)}
                            style={{
                              padding: "10px 14px",
                              borderBottom: "1px solid var(--line-soft)",
                              backgroundColor: isSelected ? "rgba(201, 169, 107,0.15)" : "transparent",
                              cursor: "pointer",
                              transition: "background-color 0.15s",
                            }}
                          >
                            <div
                              style={{
                                display: "flex",
                                justifyContent: "space-between",
                                alignItems: "center",
                                gap: 8,
                                marginBottom: 4,
                              }}
                            >
                              <span
                                style={{
                                  display: "flex",
                                  alignItems: "center",
                                  gap: 6,
                                  minWidth: 0,
                                }}
                              >
                                <span
                                  style={{
                                    fontWeight: 600,
                                    fontSize: 13,
                                    color: "var(--text)",
                                    overflow: "hidden",
                                    textOverflow: "ellipsis",
                                    whiteSpace: "nowrap",
                                  }}
                                >
                                  {formatTaskName(entry)}
                                </span>
                                {typeof entry.attempt === "number" && entry.attempt > 1 && (
                                  <span
                                    title={`这条调用共尝试了 ${entry.attempts?.length ?? entry.attempt} 次`}
                                    style={{
                                      fontSize: 10,
                                      padding: "1px 5px",
                                      borderRadius: 3,
                                      border: "1px solid var(--warn)",
                                      color: "var(--warn)",
                                      flexShrink: 0,
                                    }}
                                  >
                                    第 {entry.attempt} 次
                                  </span>
                                )}
                              </span>
                              <span
                                style={{ display: "flex", alignItems: "center", gap: 6, flexShrink: 0 }}
                              >
                                <Badge tone={statusTone(entry.status)}>
                                  {statusLabel(entry.status)}
                                </Badge>
                                {entry.cancellable && (
                                  <button
                                    type="button"
                                    className="task-row-cancel"
                                    disabled={cancelling[entry.id]}
                                    title="终止这次调用。同一动作里后续的调用会一起停下；已写入的内容不会回滚。"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      void handleCancel(entry);
                                    }}
                                  >
                                    {cancelling[entry.id] ? "终止中…" : "终止"}
                                  </button>
                                )}
                              </span>
                            </div>
                            <div style={{ fontSize: 11, color: "var(--muted)", marginBottom: 4 }}>
                              [{entry.node}] {entry.timestamp} | {entry.model} ({entry.provider})
                            </div>
                            {entry.previous_error && (
                              <div
                                style={{ fontSize: 11, color: "var(--warn)", marginBottom: 4 }}
                                title="上一次尝试为什么失败"
                              >
                                上次失败：{entry.previous_error}
                              </div>
                            )}
                            <div style={{ display: "flex", gap: 10, fontSize: 11, color: "var(--muted)", alignItems: "center" }}>
                              <span>
                                {isPending ? "已等待" : "耗时"}:{" "}
                                {isPending
                                  ? `${(entry.metrics.latency_ms / 1000).toFixed(1)}s`
                                  : `${entry.metrics.latency_ms}ms`}
                              </span>
                              <span>In: {entry.metrics.input_tokens}</span>
                              <span>
                                Out: {entry.metrics.output_tokens}
                                {typeof entry.metrics.reasoning_tokens === "number" &&
                                  entry.metrics.reasoning_tokens > 0 && (
                                    <span style={{ color: "var(--accent)", marginLeft: 4 }}>
                                      (🧠{entry.metrics.reasoning_tokens}/📝{entry.metrics.content_tokens ?? Math.max(0, entry.metrics.output_tokens - entry.metrics.reasoning_tokens)})
                                    </span>
                                  )}
                              </span>
                              {(entry.input?.parameters?.enable_thinking === true ||
                                (entry.input?.parameters?.enable_thinking !== false &&
                                  (entry.input?.parameters?.is_reasoning_model ||
                                    /inkling|deepseek-r1|qwq|reasoner/i.test(entry.model)))) && (
                                <span style={{ color: "var(--accent)", fontWeight: 600 }}>🧠 思考</span>
                              )}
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
                        backgroundColor: "var(--bg)",
                        borderRadius: 6,
                        border: "1px solid var(--line-soft)",
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                      }}
                    >
                      <div>
                        <div style={{ fontSize: 14, fontWeight: 600 }}>
                          [{formatTaskName(selectedLlmLog)}] 调用详情
                          <span style={{ fontSize: 12, fontWeight: 400, color: "var(--muted)", marginLeft: 8 }}>
                            (node: {selectedLlmLog.node})
                          </span>
                          {typeof selectedLlmLog.attempt === "number" &&
                            selectedLlmLog.attempt > 1 && (
                              <span
                                style={{
                                  fontSize: 12,
                                  fontWeight: 400,
                                  color: "var(--warn)",
                                  marginLeft: 8,
                                }}
                              >
                                第 {selectedLlmLog.attempt} 次尝试
                              </span>
                            )}
                        </div>
                        <div style={{ fontSize: 11, color: "var(--muted)", marginTop: 2 }}>
                          模型: {selectedLlmLog.model} | 提供商: {selectedLlmLog.provider} | 时间:{" "}
                          {selectedLlmLog.timestamp}
                        </div>
                      </div>
                      <div style={{ display: "flex", gap: 12, alignItems: "center", fontSize: 12 }}>
                        <span>
                          {selectedLlmLog.status === "PENDING" ? "已等待" : "延迟"}:{" "}
                          <strong>
                            {selectedLlmLog.status === "PENDING"
                              ? `${(selectedLlmLog.metrics.latency_ms / 1000).toFixed(1)}s`
                              : `${selectedLlmLog.metrics.latency_ms}ms`}
                          </strong>
                        </span>
                        <span>
                          Tokens: <strong>{selectedLlmLog.metrics.input_tokens}</strong> in /{" "}
                          <strong>{selectedLlmLog.metrics.output_tokens}</strong> out
                          {typeof selectedLlmLog.metrics.reasoning_tokens === "number" &&
                            selectedLlmLog.metrics.reasoning_tokens > 0 && (
                              <span style={{ marginLeft: 6, color: "var(--accent)", fontWeight: 500 }}>
                                (🧠 思考: <strong>{selectedLlmLog.metrics.reasoning_tokens}</strong> / 📝 正文:{" "}
                                <strong>
                                  {selectedLlmLog.metrics.content_tokens ??
                                    Math.max(
                                      0,
                                      selectedLlmLog.metrics.output_tokens -
                                        selectedLlmLog.metrics.reasoning_tokens
                                    )}
                                </strong>)
                              </span>
                            )}
                        </span>
                        <Badge tone={statusTone(selectedLlmLog.status)}>
                          {statusLabel(selectedLlmLog.status)}
                        </Badge>
                        {selectedLlmLog.cancellable && (
                          <button
                            type="button"
                            className="task-row-cancel"
                            disabled={cancelling[selectedLlmLog.id]}
                            title="终止这次调用。同一动作里后续的调用会一起停下；已写入的内容不会回滚。"
                            onClick={() => void handleCancel(selectedLlmLog)}
                          >
                            {cancelling[selectedLlmLog.id] ? "终止中…" : "终止"}
                          </button>
                        )}
                      </div>
                    </div>

                    {selectedLlmLog.status === "PENDING" && (
                      <div
                        style={{
                          padding: "10px 12px",
                          backgroundColor: "rgba(212, 169, 85,0.15)",
                          border: "1px solid var(--warn)",
                          borderRadius: 6,
                          color: "var(--warn)",
                          fontSize: 12,
                        }}
                      >
                        <strong>
                          {selectedLlmLog.previous_error
                            ? `上一次尝试失败，正在第 ${selectedLlmLog.attempt ?? 2} 次重试。`
                            : "请求已发出，正在等模型回应。"}
                        </strong>
                        {selectedLlmLog.previous_error && (
                          <div style={{ marginTop: 2 }}>
                            上次失败原因：{selectedLlmLog.previous_error}
                          </div>
                        )}
                        <div>
                          已经等了 {(selectedLlmLog.metrics.latency_ms / 1000).toFixed(1)} 秒。
                          上面的输入就是<strong>已经发出去</strong>的那一份，不是预览；面板每 2 秒
                          自动刷新，回应到达后这一条会原地变成结果，不会多出一条。
                        </div>
                      </div>
                    )}

                    {(selectedLlmLog.attempts?.length ?? 0) > 1 && (
                      <div
                        style={{
                          padding: "10px 14px",
                          backgroundColor: "var(--bg)",
                          borderRadius: 6,
                          border: "1px solid var(--line-soft)",
                        }}
                      >
                        <div
                          style={{
                            fontSize: 12,
                            fontWeight: 600,
                            color: "#c9a96b",
                            marginBottom: 8,
                          }}
                        >
                          尝试记录（{selectedLlmLog.attempts!.length} 次，每次都是独立的模型调用）
                        </div>
                        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                          {selectedLlmLog.attempts!.map((a) => (
                            <div
                              key={a.attempt}
                              style={{
                                display: "flex",
                                gap: 10,
                                alignItems: "center",
                                fontSize: 11,
                                color: "var(--muted)",
                                flexWrap: "wrap",
                              }}
                            >
                              <span
                                style={{ color: "var(--text)", fontWeight: 600, minWidth: 26 }}
                              >
                                #{a.attempt}
                              </span>
                              <Badge tone={statusTone(a.status)}>{statusLabel(a.status)}</Badge>
                              <span>Out {a.output_tokens}</span>
                              {typeof a.reasoning_tokens === "number" &&
                                a.reasoning_tokens > 0 && (
                                  <span style={{ color: "var(--accent)" }}>
                                    🧠 {a.reasoning_tokens}
                                  </span>
                                )}
                              <span>{(a.latency_ms / 1000).toFixed(1)}s</span>
                              {a.error && (
                                <span
                                  title={a.error}
                                  style={{
                                    color: "var(--warn)",
                                    maxWidth: 320,
                                    overflow: "hidden",
                                    textOverflow: "ellipsis",
                                    whiteSpace: "nowrap",
                                  }}
                                >
                                  {a.error}
                                </span>
                              )}
                            </div>
                          ))}
                        </div>
                      </div>
                    )}

                    {selectedLlmLog.error && (
                      <div
                        style={{
                          padding: "10px 12px",
                          backgroundColor: "rgba(217, 124, 109,0.15)",
                          border: "1px solid var(--bad)",
                          borderRadius: 6,
                          color: "var(--bad)",
                          fontSize: 12,
                        }}
                      >
                        <strong>调用异常/降级原因：</strong>
                        <div>{selectedLlmLog.error}</div>
                      </div>
                    )}

                    {/* PARAMETERS Section */}
                    <div
                      style={{
                        padding: "10px 14px",
                        backgroundColor: "var(--bg)",
                        borderRadius: 6,
                        border: "1px solid var(--line-soft)",
                        display: "flex",
                        flexDirection: "column",
                        gap: 10,
                      }}
                    >
                      <div
                        style={{
                          fontSize: 12,
                          fontWeight: 600,
                          color: "var(--text)",
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                        }}
                      >
                        <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                          <span>⚙️ 参数配置与网关诊断 (Parameters & Diagnostics)</span>
                        </span>
                      </div>

                      <div
                        style={{
                          display: "grid",
                          gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))",
                          gap: "8px 14px",
                          fontSize: 12,
                        }}
                      >
                        {/* Temperature */}
                        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                          <span style={{ color: "var(--muted)" }}>Temperature:</span>
                          <span style={{ fontFamily: "monospace", color: "var(--accent)", fontWeight: 600 }}>
                            {selectedLlmLog.input.parameters?.temperature !== undefined
                              ? String(selectedLlmLog.input.parameters.temperature)
                              : "默认"}
                          </span>
                        </div>

                        {/* Max Tokens */}
                        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                          <span style={{ color: "var(--muted)" }}>Max Tokens:</span>
                          <span style={{ fontFamily: "monospace", color: "var(--accent)", fontWeight: 600 }}>
                            {selectedLlmLog.input.parameters?.max_tokens !== undefined
                              ? String(selectedLlmLog.input.parameters.max_tokens)
                              : "未限 / 默认"}
                          </span>
                        </div>

                        {/* Response Format */}
                        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                          <span style={{ color: "var(--muted)" }}>Response Format:</span>
                          <span
                            style={{
                              fontFamily: "monospace",
                              color:
                                selectedLlmLog.input.parameters?.response_format &&
                                selectedLlmLog.input.parameters.response_format !== "none"
                                  ? "var(--good)"
                                  : "var(--muted)",
                              fontWeight: 600,
                            }}
                          >
                            {renderResponseFormat(selectedLlmLog.input.parameters?.response_format)}
                          </span>
                        </div>

                        {/* Thinking Mode */}
                        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                          <span style={{ color: "var(--muted)" }}>思考机制 (Thinking):</span>
                          {renderThinkingBadge(selectedLlmLog)}
                        </div>
                      </div>

                      {/* Detailed Payload & Diagnostics Split */}
                      <div
                        style={{
                          marginTop: 4,
                          display: "grid",
                          gridTemplateColumns: "1fr 1fr",
                          gap: 10,
                          fontSize: 11,
                        }}
                      >
                        {/* True HTTP Payload */}
                        <div
                          style={{
                            padding: "8px 10px",
                            backgroundColor: "var(--panel)",
                            border: "1px solid var(--line)",
                            borderRadius: 4,
                          }}
                        >
                          <div
                            style={{
                              fontWeight: 600,
                              color: "var(--good)",
                              marginBottom: 6,
                              display: "flex",
                              alignItems: "center",
                              gap: 4,
                            }}
                          >
                            <span>🌐 请求参数（不含 messages）</span>
                            <span
                              style={{
                                fontWeight: 400,
                                color: "var(--muted)",
                                fontSize: 10,
                              }}
                              title="messages 在下方「消息」区；response_format 只留 schema 摘要（字段数 / 字节数），正文由代码里的 Pydantic 模型决定"
                            >
                              · schema 已摘要
                            </span>
                          </div>
                          <pre
                            style={{
                              margin: 0,
                              padding: 6,
                              backgroundColor: "var(--bg)",
                              borderRadius: 4,
                              color: "var(--text)",
                              fontSize: 11,
                              whiteSpace: "pre-wrap",
                              wordBreak: "break-all",
                              maxHeight: 180,
                              overflowY: "auto",
                            }}
                          >
                            {JSON.stringify(
                              compactRequestParams(selectedLlmLog.input.parameters),
                              null,
                              2
                            )}
                          </pre>
                        </div>

                        {/* Diagnostics */}
                        <div
                          style={{
                            padding: "8px 10px",
                            backgroundColor: "var(--panel)",
                            border: "1px solid var(--line)",
                            borderRadius: 4,
                          }}
                        >
                          <div
                            style={{
                              fontWeight: 600,
                              color: "var(--accent)",
                              marginBottom: 6,
                              display: "flex",
                              alignItems: "center",
                              gap: 4,
                            }}
                          >
                            <span>🔍 网关运行时诊断注解 (Diagnostics)</span>
                          </div>
                          <div style={{ display: "flex", flexDirection: "column", gap: 4, color: "var(--muted)" }}>
                            <div>
                              <span>思考模型探测: </span>
                              <strong
                                style={{
                                  color:
                                    (selectedLlmLog.input.parameters?.diagnostics as Record<string, unknown>)
                                      ?.is_reasoning_model ?? selectedLlmLog.input.parameters?.is_reasoning_model
                                      ? "var(--accent)"
                                      : "var(--muted)",
                                }}
                              >
                                {String(
                                  (selectedLlmLog.input.parameters?.diagnostics as Record<string, unknown>)
                                    ?.is_reasoning_model ??
                                    selectedLlmLog.input.parameters?.is_reasoning_model ??
                                    /inkling|deepseek-r1|qwq|reasoner/i.test(selectedLlmLog.model)
                                )}
                              </strong>
                            </div>
                            <div>
                              <span>思考模式策略: </span>
                              <strong style={{ color: "var(--text)" }}>
                                {String(
                                  (selectedLlmLog.input.parameters?.diagnostics as Record<string, unknown>)
                                    ?.thinking_mode ??
                                    (selectedLlmLog.input.parameters?.enable_thinking === false
                                      ? "disabled_via_no_think"
                                      : "model_default")
                                )}
                              </strong>
                            </div>
                            <div>
                              <span>语法锁掩码策略: </span>
                              <strong style={{ color: "var(--text)" }}>
                                {String(
                                  (selectedLlmLog.input.parameters?.diagnostics as Record<string, unknown>)
                                    ?.grammar_mask ??
                                    (selectedLlmLog.input.parameters?.response_format !== "none"
                                      ? "applied"
                                      : "skipped_or_none")
                                )}
                              </strong>
                            </div>
                          </div>
                        </div>
                      </div>

                      {/* Optional raw parameters inspection */}
                      {selectedLlmLog.input.parameters &&
                        Object.keys(selectedLlmLog.input.parameters).length > 0 && (
                          <details style={{ marginTop: 4, fontSize: 11, color: "var(--muted)" }}>
                            <summary style={{ cursor: "pointer", userSelect: "none" }}>
                              查看完整底层结构 JSON (HTTP Payload & Diagnostics)
                            </summary>
                            <pre
                              style={{
                                marginTop: 6,
                                padding: 8,
                                backgroundColor: "var(--panel)",
                                borderRadius: 4,
                                border: "1px solid var(--line)",
                                fontSize: 11,
                                color: "var(--text)",
                                whiteSpace: "pre-wrap",
                                wordBreak: "break-all",
                              }}
                            >
                              {JSON.stringify(
                                {
                                  http_payload:
                                    selectedLlmLog.input.parameters.http_payload ??
                                    Object.fromEntries(
                                      Object.entries(selectedLlmLog.input.parameters).filter(
                                        ([k]) =>
                                          ![
                                            "http_payload",
                                            "diagnostics",
                                            "is_reasoning_model",
                                            "response_format",
                                            "messages",
                                          ].includes(k)
                                      )
                                    ),
                                  diagnostics:
                                    selectedLlmLog.input.parameters.diagnostics ?? {
                                      is_reasoning_model:
                                        selectedLlmLog.input.parameters.is_reasoning_model ??
                                        /inkling|deepseek-r1|qwq|reasoner/i.test(
                                          selectedLlmLog.model
                                        ),
                                    },
                                },
                                null,
                                2
                              )}
                            </pre>
                          </details>
                        )}
                    </div>

                    {/* INPUT Section：默认折叠。看日志时九成时间是来看输出的，
                        21k 字符的 prompt 会把输出挤到屏幕外。 */}
                    <details
                      style={{
                        backgroundColor: "var(--bg)",
                        border: "1px solid var(--line-soft)",
                        borderRadius: 6,
                        padding: "10px 12px",
                      }}
                    >
                      <summary
                        style={{
                          cursor: "pointer",
                          userSelect: "none",
                          fontSize: 13,
                          fontWeight: 600,
                          color: "var(--accent)",
                        }}
                      >
                        📥 完整输入 (Prompt / Messages)
                        <span
                          style={{ fontSize: 11, color: "var(--muted)", fontWeight: 400, marginLeft: 6 }}
                        >
                          ({selectedLlmLog.input.messages.length} 条消息，点击展开/收起)
                        </span>
                      </summary>
                      <div
                        style={{
                          display: "flex",
                          flexDirection: "column",
                          gap: 8,
                          marginTop: 8,
                        }}
                      >
                        {selectedLlmLog.input.messages.length === 0 && (
                          <div style={{ fontSize: 12, color: "var(--muted)" }}>
                            这条调用没有记录到消息（旧版本日志或调用方未传 messages）。
                          </div>
                        )}
                        {selectedLlmLog.input.messages.map((m, idx) => (
                          <div
                            key={idx}
                            style={{
                              backgroundColor: "var(--bg)",
                              border: "1px solid var(--line-soft)",
                              borderRadius: 6,
                              padding: "10px 12px",
                            }}
                          >
                            <div
                              style={{
                                fontSize: 11,
                                fontWeight: 600,
                                color: m.role === "system" ? "var(--warn)" : "var(--accent)",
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
                                color: "var(--text)",
                                lineHeight: 1.5,
                              }}
                            >
                              {m.content}
                            </pre>
                          </div>
                        ))}
                      </div>
                    </details>

                    {/* OUTPUT Section：先给结构化结果，再给原始文本。
                        调用方真正消费的是 `parsed_json`；`raw_content` 往往是它的
                        原文重复（还带代码块围栏、思考残留），所以有解析结果时默认
                        收起 raw，没有解析结果时（散文、纯文本）才默认展开 raw。 */}
                    <div
                      style={{
                        display: "flex",
                        flexDirection: "column",
                        gap: 8,
                      }}
                    >
                      <div
                        style={{
                          fontSize: 13,
                          fontWeight: 600,
                          color: "var(--good)",
                        }}
                      >
                        📤 完整大模型输出 (Generated Output)
                      </div>

                      {selectedLlmLog.output.parsed_json != null && (
                        <details
                          open
                          style={{
                            backgroundColor: "var(--bg)",
                            border: "1px solid var(--line-soft)",
                            borderRadius: 6,
                            padding: "10px 12px",
                          }}
                        >
                          <summary
                            style={{
                              cursor: "pointer",
                              userSelect: "none",
                              fontSize: 12,
                              fontWeight: 600,
                              color: "var(--good)",
                            }}
                          >
                            🧩 结构化解析结果 (Parsed JSON)
                            <span
                              style={{
                                fontSize: 11,
                                color: "var(--muted)",
                                fontWeight: 400,
                                marginLeft: 6,
                              }}
                            >
                              调用方实际消费的内容，点击展开/收起
                            </span>
                          </summary>
                          <pre
                            style={{
                              margin: 0,
                              marginTop: 8,
                              whiteSpace: "pre-wrap",
                              wordBreak: "break-word",
                              fontSize: 11,
                              fontFamily: "monospace",
                              color: "var(--good)",
                              lineHeight: 1.5,
                            }}
                          >
                            {JSON.stringify(selectedLlmLog.output.parsed_json, null, 2)}
                          </pre>
                        </details>
                      )}

                      {(selectedLlmLog.output.raw_content ||
                        selectedLlmLog.output.parsed_json == null) && (
                        <details
                          open={selectedLlmLog.output.parsed_json == null}
                          style={{
                            backgroundColor: "var(--bg)",
                            border: "1px solid var(--line-soft)",
                            borderRadius: 6,
                            padding: "10px 12px",
                          }}
                        >
                          <summary
                            style={{
                              cursor: "pointer",
                              userSelect: "none",
                              fontSize: 12,
                              fontWeight: 600,
                              color: "var(--text)",
                            }}
                          >
                            📄 原始输出 (Raw)
                            <span
                              style={{
                                fontSize: 11,
                                color: "var(--muted)",
                                fontWeight: 400,
                                marginLeft: 6,
                              }}
                            >
                              {selectedLlmLog.output.raw_content
                                ? `${selectedLlmLog.output.raw_content.length} 字符，点击展开/收起`
                                : "点击展开/收起"}
                            </span>
                          </summary>
                          <pre
                            style={{
                              margin: 0,
                              marginTop: 8,
                              whiteSpace: "pre-wrap",
                              wordBreak: "break-word",
                              fontSize: 12,
                              fontFamily: "monospace",
                              color: "var(--text)",
                              lineHeight: 1.5,
                            }}
                          >
                            {selectedLlmLog.output.raw_content || "（无原始内容）"}
                          </pre>
                        </details>
                      )}

                      {!selectedLlmLog.output.raw_content &&
                        selectedLlmLog.output.parsed_json == null && (
                          <div style={{ fontSize: 12, color: "var(--warn)" }}>
                            {selectedLlmLog.status === "PENDING"
                              ? "模型还没有返回，所以这里暂时是空的。「输入」一栏已经是真实发出的请求。"
                              : selectedLlmLog.status === "ABANDONED"
                              ? "请求发出后没有等到回应（连接中断，或后端在等待期间重启），因此没有输出。"
                              : selectedLlmLog.status === "TRUNCATED"
                              ? "这次输出被 max_tokens 截断，正文不可用，所以只记了 token 数与失败原因，没有存内容。"
                              : selectedLlmLog.status === "TIMEOUT"
                              ? "请求超时，模型没有返回内容。"
                              : selectedLlmLog.status === "EMPTY"
                              ? "这条调用没有返回内容：fake provider 缺少 fallback_fn，或上游模型返回空。"
                              : "这条调用没有输出内容。旧版本把空输出记成 SUCCESS，修复后新记录会标为 EMPTY。"}
                          </div>
                        )}
                    </div>
                  </>
                ) : (
                  <div style={{ padding: 40, textAlign: "center", color: "var(--muted)" }}>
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
                backgroundColor: "var(--bg)",
              }}
            >
              {systemLogs.length === 0 ? (
                <div style={{ color: "var(--muted)", textAlign: "center", padding: 20 }}>
                  暂无系统运行日志
                </div>
              ) : (
                systemLogs.map((log) => {
                  const levelColor =
                    log.level === "ERROR"
                      ? "var(--bad)"
                      : log.level === "WARNING"
                      ? "var(--warn)"
                      : "var(--muted)";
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
                      <span style={{ color: "var(--line)", whiteSpace: "nowrap" }}>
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
                      <span style={{ color: "var(--accent)", whiteSpace: "nowrap" }}>
                        {log.name}:
                      </span>
                      <span style={{ color: "var(--text)", wordBreak: "break-word" }}>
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
