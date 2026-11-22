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
  max_tokens: config.max_tokens,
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
          backgroundColor: "#161b22",
          border: "1px solid #30363d",
          borderRadius: 8,
          display: "flex",
          flexDirection: "column",
          boxShadow: "0 16px 36px rgba(0,0,0,0.7)",
          color: "#e6edf3",
        }}
      >
        {/* Header */}
        <div
          style={{
            padding: "16px 20px",
            borderBottom: "1px solid #30363d",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
          }}
        >
          <div>
            <h3 style={{ margin: 0, fontSize: 16, fontWeight: 600 }}>模型配置（本地与远程大模型）</h3>
            <div style={{ fontSize: 12, color: "#8b949e", marginTop: 4 }}>
              本地模型与 OpenAI 兼容端点各存一套参数，切换即可生效
            </div>
          </div>
          <button
            onClick={onClose}
            style={{
              background: "none",
              border: "none",
              color: "#8b949e",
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
                backgroundColor: "rgba(248,81,73,0.15)",
                border: "1px solid #f85149",
                borderRadius: 6,
                color: "#ff7b72",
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
                backgroundColor: "rgba(46,160,67,0.15)",
                border: "1px solid #2ea043",
                borderRadius: 6,
                color: "#3fb950",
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
                        border: `1px solid ${config.provider === p.id ? "#58a6ff" : "#30363d"}`,
                        backgroundColor:
                          config.provider === p.id ? "rgba(56,139,253,0.15)" : "#0d1117",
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
                <div style={{ fontSize: 11, color: "#8b949e", marginTop: 6 }}>
                  两个档位各存一套地址 / Key / 模型名，互相切换不会覆盖。
                </div>
                {config.provider === "fake" && (
                  <div style={{ fontSize: 11, color: "#d29922", marginTop: 6 }}>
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
                      <div style={{ fontSize: 11, color: "#8b949e", display: "flex", gap: 8 }}>
                        {config.provider === "local" ? "快捷预设:" : null}
                        {config.provider === "local" && (
                          <>
                            <span
                              style={{ color: "#58a6ff", cursor: "pointer", textDecoration: "underline" }}
                              onClick={() => setConfig({ ...config, base_url: "http://127.0.0.1:11434/v1" })}
                            >
                              Ollama
                            </span>
                            <span
                              style={{ color: "#58a6ff", cursor: "pointer", textDecoration: "underline" }}
                              onClick={() => setConfig({ ...config, base_url: "http://127.0.0.1:8888/v1" })}
                            >
                              omlx
                            </span>
                            <span
                              style={{ color: "#58a6ff", cursor: "pointer", textDecoration: "underline" }}
                              onClick={() => setConfig({ ...config, base_url: "http://127.0.0.1:8000/v1" })}
                            >
                              vLLM
                            </span>
                            <span
                              style={{ color: "#58a6ff", cursor: "pointer", textDecoration: "underline" }}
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
                        border: "1px solid #30363d",
                        backgroundColor: "#0d1117",
                        color: "#c9d1d9",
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
                        border: "1px solid #30363d",
                        backgroundColor: "#0d1117",
                        color: "#c9d1d9",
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
                        border: "1px solid #30363d",
                        backgroundColor: "#0d1117",
                        color: "#c9d1d9",
                        fontSize: 13,
                        boxSizing: "border-box",
                      }}
                    />
                  </div>

                  {/* Test Connection Button */}
                  <div
                    style={{
                      padding: "12px",
                      backgroundColor: "#0d1117",
                      borderRadius: 6,
                      border: "1px solid #21262d",
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                      <span style={{ fontSize: 12, color: "#8b949e" }}>
                        检测当前档位的连通性并列出可用模型
                      </span>
                      <button
                        className="ghost"
                        onClick={handleTest}
                        disabled={testing}
                        style={{ border: "1px solid #30363d", borderRadius: 4, padding: "4px 10px", cursor: "pointer" }}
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
                          <span style={{ color: "#8b949e" }}>耗时 {testResult.latency_ms}ms</span>
                        </div>
                        <div style={{ color: testResult.ok ? "#3fb950" : "#ff7b72" }}>
                          {testResult.message}
                        </div>
                        {testResult.models && testResult.models.length > 0 && (
                          <div style={{ marginTop: 8 }}>
                            <div style={{ color: "#8b949e", marginBottom: 4 }}>点击快速选用探测到的模型：</div>
                            <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                              {testResult.models.map((m) => (
                                <button
                                  key={m}
                                  onClick={() => setConfig({ ...config, model: m })}
                                  style={{
                                    padding: "3px 8px",
                                    fontSize: 11,
                                    borderRadius: 4,
                                    border: "1px solid #30363d",
                                    backgroundColor: config.model === m ? "#1f6feb" : "#21262d",
                                    color: "#e6edf3",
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
              <details style={{ fontSize: 12, color: "#8b949e", marginTop: 4 }}>
                <summary style={{ cursor: "pointer", color: "#58a6ff" }}>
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
                        backgroundColor: "#0d1117",
                        border: "1px solid #30363d",
                        color: "#c9d1d9",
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
                        backgroundColor: "#0d1117",
                        border: "1px solid #30363d",
                        color: "#c9d1d9",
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
                        backgroundColor: "#0d1117",
                        border: "1px solid #30363d",
                        color: "#c9d1d9",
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
                        backgroundColor: "#0d1117",
                        border: "1px solid #30363d",
                        color: "#c9d1d9",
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
            borderTop: "1px solid #30363d",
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
