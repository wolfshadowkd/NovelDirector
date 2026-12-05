import { useEffect, useState } from "react";
import { api } from "../api";
import type { ModelConfig, ProviderProfile, TestConnectionResult } from "../types";
import { Badge, errorText, Spinner } from "./ui";

interface Props {
  open: boolean;
  onClose: () => void;
  onSaved?: () => void;
}

/** 从展开的配置里取出属于「当前档位」的那部分。 */
const pickProfile = (config: ModelConfig): ProviderProfile => ({
  base_url: config.base_url,
  api_key: config.api_key,
  model: config.model,
  director_model: config.director_model,
  actor_model: config.actor_model,
  narrator_model: config.narrator_model,
  reviewer_model: config.reviewer_model,
  timeout: config.timeout,
  temperature: config.temperature,
  // 允许作者清空输入框（会变成 0），但保存时不能真的发 0——那会让每次调用都
  // 零输出。1024 是「至少能写出半页」的下限。
  max_tokens: Math.max(1024, Math.round(Number(config.max_tokens) || 0)),
  reasoning_effort: config.reasoning_effort ?? "auto",
  thinking_mode: config.thinking_mode ?? "auto",
});

/** 把当前编辑内容写回它自己的档位，再返回整个配置（切换与保存共用）。 */
const stashCurrent = (config: ModelConfig): ModelConfig => ({
  ...config,
  profiles: { ...(config.profiles ?? {}), [config.provider]: pickProfile(config) },
});

const emptyProfile = (provider: string): ProviderProfile => ({
  base_url: provider === "local" ? "http://127.0.0.1:11434/v1" : "",
  api_key: provider === "local" ? "ollama" : "",
  model: "",
  director_model: "",
  actor_model: "",
  narrator_model: "",
  reviewer_model: "",
  timeout: 60,
  temperature: 0.7,
  max_tokens: 16384,
  reasoning_effort: "auto",
  thinking_mode: "auto",
});

export function ModelConfigModal({ open, onClose, onSaved }: Props) {
  const [config, setConfig] = useState<ModelConfig | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<TestConnectionResult | null>(null);
  const [error, setError] = useState("");
  const [successMsg, setSuccessMsg] = useState("");

  useEffect(() => {
    if (!open) return;
    setLoading(true);
    setError("");
    setSuccessMsg("");
    setTestResult(null);
    api
      .getModelConfig()
      .then((data) => setConfig(data))
      .catch((err) => setError(errorText(err)))
      .finally(() => setLoading(false));
  }, [open]);

  if (!open) return null;

  const handleProviderChange = (provider: string) => {
    if (!config || provider === config.provider) return;
    // 切走之前把当前编辑写回自己的档位，切回来时不会丢。
    const stashed = stashCurrent(config);
    const next = stashed.profiles?.[provider] ?? emptyProfile(provider);
    setConfig({ ...stashed, provider, ...next });
    setTestResult(null);
    setSuccessMsg("");
  };

  const handleTest = async () => {
    if (!config) return;
    setTesting(true);
    setTestResult(null);
    setError("");
    try {
      const res = await api.testModelConnection({
        base_url: config.base_url,
        api_key: config.api_key,
        provider: config.provider,
        model: config.model,
      });
      setTestResult(res);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setTesting(false);
    }
  };

  const handleSave = async () => {
    if (!config) return;
    setSaving(true);
    setError("");
    setSuccessMsg("");
    try {
      const updated = await api.updateModelConfig(stashCurrent(config));
      setConfig(updated);
      setSuccessMsg("模型配置保存成功！系统已生效。");
      if (onSaved) onSaved();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      style={{
        position: "fixed",
        inset: 0,
        backgroundColor: "rgba(0,0,0,0.65)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        zIndex: 1000,
        backdropFilter: "blur(4px)",
      }}
    >
      <div
        style={{
          width: "90%",
          maxWidth: 680,
          maxHeight: "85vh",
          backgroundColor: "var(--panel)",
          border: "1px solid var(--line)",
          borderRadius: 8,
          display: "flex",
          flexDirection: "column",
          boxShadow: "0 16px 36px rgba(0,0,0,0.7)",
          color: "var(--text)",
        }}
      >
        {/* Header */}
        <div
          style={{
            padding: "16px 20px",
            borderBottom: "1px solid var(--line)",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
          }}
        >
          <div>
            <h3 style={{ margin: 0, fontSize: 16, fontWeight: 600 }}>模型配置（本地与远程大模型）</h3>
            <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 4 }}>
              本地模型与 OpenAI 兼容端点各存一套参数，切换即可生效
            </div>
          </div>
          <button
            onClick={onClose}
            style={{
              background: "none",
              border: "none",
              color: "var(--muted)",
              fontSize: 20,
              cursor: "pointer",
            }}
          >
            ×
          </button>
        </div>

        {/* Body */}
        <div style={{ padding: "16px 20px", overflowY: "auto", flex: 1 }}>
          {loading && <Spinner label="正在读取模型配置..." />}
          {error && (
            <div
              style={{
                padding: "10px 12px",
                backgroundColor: "rgba(217, 124, 109,0.15)",
                border: "1px solid var(--bad)",
                borderRadius: 6,
                color: "var(--bad)",
                fontSize: 13,
                marginBottom: 16,
              }}
            >
              {error}
            </div>
          )}
          {successMsg && (
            <div
              style={{
                padding: "10px 12px",
                backgroundColor: "rgba(116, 191, 156,0.15)",
                border: "1px solid var(--good)",
                borderRadius: 6,
                color: "var(--good)",
                fontSize: 13,
                marginBottom: 16,
              }}
            >
              {successMsg}
            </div>
          )}

          {config && (
            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              {/* Provider */}
              <div>
                <label style={{ display: "block", fontSize: 13, fontWeight: 500, marginBottom: 6 }}>
                  提供商模式 (Provider)
                </label>
                <div style={{ display: "flex", gap: 10 }}>
                  {[
                    { id: "local", name: "本地模型" },
                    { id: "openai_compatible", name: "OpenAI 兼容端点" },
                  ].map((p) => (
                    <label
                      key={p.id}
                      style={{
                        flex: 1,
                        // 卡片在窄侧栏里会缩到 40px 以内，「本地模型」被折成
                        // 「本地模/型」并挤出边框。不许换行，给一个能容纳文字的底宽。
                        whiteSpace: "nowrap",
                        minWidth: 96,
                        padding: "8px 12px",
                        borderRadius: 6,
                        border: `1px solid ${config.provider === p.id ? "var(--accent)" : "var(--line)"}`,
                        backgroundColor:
                          config.provider === p.id ? "rgba(201, 169, 107,0.15)" : "var(--bg)",
                        cursor: "pointer",
                        fontSize: 12,
                        display: "flex",
                        alignItems: "center",
                        gap: 6,
                      }}
                    >
                      <input
                        type="radio"
                        name="provider"
                        value={p.id}
                        checked={config.provider === p.id}
                        onChange={() => handleProviderChange(p.id)}
                      />
                      {p.name}
                    </label>
                  ))}
                </div>
                <div style={{ fontSize: 11, color: "var(--muted)", marginTop: 6 }}>
                  两个档位各存一套地址 / Key / 模型名，互相切换不会覆盖。
                </div>
                {config.provider === "fake" && (
                  <div style={{ fontSize: 11, color: "var(--warn)", marginTop: 6 }}>
                    当前生效：确定性模拟（由服务端 LLM_PROVIDER 控制，界面不可切换）
                  </div>
                )}
              </div>

              {/* Base URL */}
              {config.provider !== "fake" && (
                <>
                  <div>
                    <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 6 }}>
                      <label style={{ fontSize: 13, fontWeight: 500 }}>
                        服务接口地址 (Base URL)
                      </label>
                      <div style={{ fontSize: 11, color: "var(--muted)", display: "flex", gap: 8 }}>
                        {config.provider === "local" ? "快捷预设:" : null}
                        {config.provider === "local" && (
                          <>
                            <span
                              style={{ color: "var(--accent)", cursor: "pointer", textDecoration: "underline" }}
                              onClick={() => setConfig({ ...config, base_url: "http://127.0.0.1:11434/v1" })}
                            >
                              Ollama
                            </span>
                            <span
                              style={{ color: "var(--accent)", cursor: "pointer", textDecoration: "underline" }}
                              onClick={() => setConfig({ ...config, base_url: "http://127.0.0.1:8888/v1" })}
                            >
                              omlx
                            </span>
                            <span
                              style={{ color: "var(--accent)", cursor: "pointer", textDecoration: "underline" }}
                              title="vLLM 常用端口 8001（避开 NovelDirector 后端默认使用的 8000 端口）"
                              onClick={() => setConfig({ ...config, base_url: "http://127.0.0.1:8001/v1" })}
                            >
                              vLLM
                            </span>
                            <span
                              style={{ color: "var(--accent)", cursor: "pointer", textDecoration: "underline" }}
                              onClick={() => setConfig({ ...config, base_url: "http://127.0.0.1:1234/v1" })}
                            >
                              LM Studio
                            </span>
                          </>
                        )}
                      </div>
                    </div>
                    <input
                      type="text"
                      value={config.base_url}
                      onChange={(e) => setConfig({ ...config, base_url: e.target.value })}
                      style={{
                        width: "100%",
                        padding: "8px 10px",
                        borderRadius: 6,
                        border: "1px solid var(--line)",
                        backgroundColor: "var(--bg)",
                        color: "var(--text)",
                        fontSize: 13,
                        boxSizing: "border-box",
                      }}
                    />
                  </div>

                  {/* API Key */}
                  <div>
                    <label style={{ display: "block", fontSize: 13, fontWeight: 500, marginBottom: 6 }}>
                      {config.provider === "local"
                        ? "API Key（本地模型通常可填任意值或留空）"
                        : "API Key（远程端点必填，注意不要带 Bearer 前缀）"}
                    </label>
                    <input
                      type="password"
                      value={config.api_key}
                      onChange={(e) => setConfig({ ...config, api_key: e.target.value })}
                      placeholder={config.provider === "local" ? "ollama" : "sk-..."}
                      style={{
                        width: "100%",
                        padding: "8px 10px",
                        borderRadius: 6,
                        border: "1px solid var(--line)",
                        backgroundColor: "var(--bg)",
                        color: "var(--text)",
                        fontSize: 13,
                        boxSizing: "border-box",
                      }}
                    />
                  </div>

                  {/* Default Model */}
                  <div>
                    <label style={{ display: "block", fontSize: 13, fontWeight: 500, marginBottom: 6 }}>
                      默认模型名称 (Default Model)
                    </label>
                    <input
                      type="text"
                      value={config.model}
                      onChange={(e) => setConfig({ ...config, model: e.target.value })}
                      placeholder="qwen2.5:7b, deepseek-r1:8b, llama3.1:8b 等"
                      style={{
                        width: "100%",
                        padding: "8px 10px",
                        borderRadius: 6,
                        border: "1px solid var(--line)",
                        backgroundColor: "var(--bg)",
                        color: "var(--text)",
                        fontSize: 13,
                        boxSizing: "border-box",
                      }}
                    />
                  </div>

                  {/* Thinking Mode */}
                  <div>
                    <label style={{ display: "block", fontSize: 13, fontWeight: 500, marginBottom: 6 }}>
                      思考链模式 (Thinking)
                    </label>
                    <select
                      value={config.thinking_mode ?? "auto"}
                      onChange={(e) =>
                        setConfig({
                          ...config,
                          thinking_mode: e.target.value as "auto" | "on" | "off",
                        })
                      }
                      style={{
                        width: "100%",
                        padding: "8px 10px",
                        borderRadius: 6,
                        border: "1px solid var(--line)",
                        backgroundColor: "var(--bg)",
                        color: "var(--text)",
                        fontSize: 13,
                        boxSizing: "border-box",
                      }}
                    >
                      <option value="auto">自动（推荐）：白名单命中或本地端点按思考模型处理</option>
                      <option value="on">强制开启：总是注入思考收敛指令</option>
                      <option value="off">强制关闭：不注入任何思考相关参数</option>
                    </select>
                    <div style={{ marginTop: 4, fontSize: 11, color: "var(--muted)" }}>
                      本地跑的新模型常常不在名称白名单里（如 Qwen3.8-27B）。自动模式下本地端点
                      一律按思考模型处理，并注入「思考收敛硬约束」——漏判会让思考链无上限膨胀，
                      把 max_tokens 吃光。
                    </div>
                  </div>

                  {/* Thinking Effort */}
                  <div>
                    <label style={{ display: "block", fontSize: 13, fontWeight: 500, marginBottom: 6 }}>
                      思考强度 (Reasoning Effort)
                    </label>
                    <select
                      value={config.reasoning_effort ?? "auto"}
                      disabled={config.thinking_mode === "off"}
                      onChange={(e) =>
                        setConfig({
                          ...config,
                          reasoning_effort: e.target.value as
                            | "auto"
                            | "high"
                            | "medium"
                            | "low"
                            | "minimal",
                        })
                      }
                      style={{
                        width: "100%",
                        padding: "8px 10px",
                        borderRadius: 6,
                        border: "1px solid var(--line)",
                        backgroundColor: "var(--bg)",
                        color: "var(--text)",
                        fontSize: 13,
                        boxSizing: "border-box",
                        opacity: config.thinking_mode === "off" ? 0.5 : 1,
                        cursor: config.thinking_mode === "off" ? "not-allowed" : "pointer",
                      }}
                    >
                      <option value="auto">跟随服务端默认（不发送该参数）</option>
                      <option value="high">高 (high)：想得最久，适合架构/大纲</option>
                      <option value="medium">中 (medium)：折中</option>
                      <option value="low">低 (low)：更快，适合执笔/校审</option>
                      <option value="minimal">最低 (minimal)：几乎不思考</option>
                    </select>
                    <div style={{ marginTop: 4, fontSize: 11, color: "var(--muted)" }}>
                      只在确认是思考模型时下发（思考链关闭时不发）。它是<strong>起点不是上限</strong>：输出被截断时
                      仍会自动往下挪一档，「思考吃掉正文」时仍会强压到 minimal——否则「设了 high 就永远
                      high」，思考链吃光预算的问题会回来。
                    </div>
                  </div>

                  {/* Max tokens */}
                  <div>
                    <label style={{ display: "block", fontSize: 13, fontWeight: 500, marginBottom: 6 }}>
                      最大输出 tokens (max_tokens)
                    </label>
                    <input
                      type="number"
                      min={1024}
                      max={131072}
                      step={1024}
                      value={config.max_tokens}
                      onChange={(e) => {
                        const next = Number(e.target.value);
                        setConfig({
                          ...config,
                          max_tokens: Number.isFinite(next) ? next : 0,
                        });
                      }}
                      style={{
                        width: "100%",
                        padding: "8px 10px",
                        borderRadius: 6,
                        border: "1px solid var(--line)",
                        backgroundColor: "var(--bg)",
                        color: "var(--text)",
                        fontSize: 13,
                        boxSizing: "border-box",
                      }}
                    />
                    <div style={{ marginTop: 4, fontSize: 11, color: "var(--muted)" }}>
                      思考链和正文<strong>共用</strong>这个预算。开启思考的调用不会低于 32768
                      （16384 实测被思考吃光、正文零产出）；这里设得更大时按这里来，但不要超过模型的
                      上下文窗口，否则请求会直接报错。
                    </div>
                  </div>

                  {/* Test Connection Button */}
                  <div
                    style={{
                      padding: "12px",
                      backgroundColor: "var(--bg)",
                      borderRadius: 6,
                      border: "1px solid var(--line-soft)",
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                      <span style={{ fontSize: 12, color: "var(--muted)" }}>
                        检测当前档位的连通性并列出可用模型
                      </span>
                      <button
                        className="ghost"
                        onClick={handleTest}
                        disabled={testing}
                        style={{ border: "1px solid var(--line)", borderRadius: 4, padding: "4px 10px", cursor: "pointer" }}
                      >
                        {testing ? "正在测试..." : "测试连接并探测模型"}
                      </button>
                    </div>

                    {testResult && (
                      <div style={{ marginTop: 10, fontSize: 12 }}>
                        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
                          <Badge tone={testResult.ok ? "good" : "bad"}>
                            {testResult.ok
                              ? "连接成功"
                              : testResult.error_kind === "auth"
                                ? "鉴权失败"
                                : testResult.error_kind === "config"
                                  ? "请先补全配置"
                                  : "连接失败"}
                          </Badge>
                          <span style={{ color: "var(--muted)" }}>耗时 {testResult.latency_ms}ms</span>
                        </div>
                        <div style={{ color: testResult.ok ? "var(--good)" : "var(--bad)" }}>
                          {testResult.message}
                        </div>
                        {testResult.models && testResult.models.length > 0 && (
                          <div style={{ marginTop: 8 }}>
                            <div style={{ color: "var(--muted)", marginBottom: 4 }}>点击快速选用探测到的模型：</div>
                            <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                              {testResult.models.map((m) => (
                                <button
                                  key={m}
                                  onClick={() => setConfig({ ...config, model: m })}
                                  style={{
                                    padding: "3px 8px",
                                    fontSize: 11,
                                    borderRadius: 4,
                                    border: "1px solid var(--line)",
                                    backgroundColor: config.model === m ? "var(--accent)" : "var(--panel-2)",
                                    color: "var(--text)",
                                    cursor: "pointer",
                                  }}
                                >
                                  {m}
                                </button>
                              ))}
                            </div>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                </>
              )}

              {/* Node Overrides (collapsible/advanced) */}
              <details style={{ fontSize: 12, color: "var(--muted)", marginTop: 4 }}>
                <summary style={{ cursor: "pointer", color: "var(--accent)" }}>
                  高级配置：各节点专用模型微调 (Director / Actor / Narrator / Reviewer)
                </summary>
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10, marginTop: 10 }}>
                  <div>
                    <label style={{ display: "block", marginBottom: 4 }}>导演台 (Director) 模型</label>
                    <input
                      type="text"
                      placeholder="留空沿用默认模型"
                      value={config.director_model || ""}
                      onChange={(e) => setConfig({ ...config, director_model: e.target.value })}
                      style={{
                        width: "100%",
                        padding: "6px 8px",
                        backgroundColor: "var(--bg)",
                        border: "1px solid var(--line)",
                        color: "var(--text)",
                        borderRadius: 4,
                        fontSize: 12,
                        boxSizing: "border-box",
                      }}
                    />
                  </div>
                  <div>
                    <label style={{ display: "block", marginBottom: 4 }}>试演预演 (Actor) 模型</label>
                    <input
                      type="text"
                      placeholder="留空沿用默认模型"
                      value={config.actor_model || ""}
                      onChange={(e) => setConfig({ ...config, actor_model: e.target.value })}
                      style={{
                        width: "100%",
                        padding: "6px 8px",
                        backgroundColor: "var(--bg)",
                        border: "1px solid var(--line)",
                        color: "var(--text)",
                        borderRadius: 4,
                        fontSize: 12,
                        boxSizing: "border-box",
                      }}
                    />
                  </div>
                  <div>
                    <label style={{ display: "block", marginBottom: 4 }}>正文写作 (Narrator) 模型</label>
                    <input
                      type="text"
                      placeholder="留空沿用默认模型"
                      value={config.narrator_model || ""}
                      onChange={(e) => setConfig({ ...config, narrator_model: e.target.value })}
                      style={{
                        width: "100%",
                        padding: "6px 8px",
                        backgroundColor: "var(--bg)",
                        border: "1px solid var(--line)",
                        color: "var(--text)",
                        borderRadius: 4,
                        fontSize: 12,
                        boxSizing: "border-box",
                      }}
                    />
                  </div>
                  <div>
                    <label style={{ display: "block", marginBottom: 4 }}>商业校审 (Reviewer) 模型</label>
                    <input
                      type="text"
                      placeholder="留空沿用默认模型"
                      value={config.reviewer_model || ""}
                      onChange={(e) => setConfig({ ...config, reviewer_model: e.target.value })}
                      style={{
                        width: "100%",
                        padding: "6px 8px",
                        backgroundColor: "var(--bg)",
                        border: "1px solid var(--line)",
                        color: "var(--text)",
                        borderRadius: 4,
                        fontSize: 12,
                        boxSizing: "border-box",
                      }}
                    />
                  </div>
                </div>
              </details>
            </div>
          )}
        </div>

        {/* Footer */}
        <div
          style={{
            padding: "12px 20px",
            borderTop: "1px solid var(--line)",
            display: "flex",
            justifyContent: "flex-end",
            gap: 10,
          }}
        >
          <button className="ghost" onClick={onClose}>
            关闭
          </button>
          <button className="primary" onClick={handleSave} disabled={saving || !config}>
            {saving ? "正在保存..." : "保存配置"}
          </button>
        </div>
      </div>
    </div>
  );
}
