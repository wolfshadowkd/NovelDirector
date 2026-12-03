import { useState } from "react";
import { api } from "../api";
import type { Genre, Platform, ProjectSummary } from "../types";
import { errorText, Spinner } from "./ui";

const DEFAULT_TONE = { humor: 0.4, suspense: 0.7, darkness: 0.55, passion: 0.5 };
const TONE_LABELS: Record<string, string> = {
  humor: "幽默",
  suspense: "悬疑",
  darkness: "暗黑",
  passion: "情感",
};

export function CreateProject({
  genres,
  platforms,
  onCreated,
  onClose,
}: {
  genres: Genre[];
  platforms: Platform[];
  onCreated: (project: ProjectSummary) => void;
  onClose: () => void;
}) {
  const [title, setTitle] = useState("");
  const [seed, setSeed] = useState("");
  const [genre, setGenre] = useState("suspense");
  const [platform, setPlatform] = useState("fanqie");
  const [tone, setTone] = useState(DEFAULT_TONE);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!title.trim() || !seed.trim()) return;
    setBusy(true);
    setError("");
    try {
      const result = await api.createProject({
        title: title.trim(),
        seed_idea: seed.trim(),
        genre_primary: genre || undefined,
        platform_id: platform || undefined,
        tone,
      });
      onCreated(result.project);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modal-backdrop" onMouseDown={onClose}>
      <div className="modal" onMouseDown={(e) => e.stopPropagation()}>
        <header className="modal-head">
          <div>
            <span className="eyebrow">NEW STORY</span>
            <h2>建立一个可推演的故事</h2>
            <p className="muted small">
              MVP 会同时生成小说圣经、角色、主线、伏笔、第一章场景与四个 Beat，并将状态版本置为 0。
            </p>
          </div>
          <button className="icon-btn" onClick={onClose} aria-label="关闭">
            ×
          </button>
        </header>
        <form onSubmit={submit} className="form">
          <label>
            <span>书名</span>
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="例如：第十三声钟"
              maxLength={200}
              autoFocus
            />
          </label>
          <label>
            <span>一句话创意</span>
            <textarea
              value={seed}
              onChange={(e) => setSeed(e.target.value)}
              placeholder="雾港所有钟表都停在十一点五十九分，只有林昭记得上一次钟声响起时发生了什么。"
              rows={4}
              maxLength={5000}
            />
          </label>
          <div className="form-grid">
            <label>
              <span>主类型</span>
              <select value={genre} onChange={(e) => setGenre(e.target.value)}>
                {genres.map((g) => (
                  <option key={g.code} value={g.code}>
                    {g.name}（{g.dimension === "world" ? "世界观" : "叙事"}）
                  </option>
                ))}
              </select>
            </label>
            <label>
              <span>发布平台</span>
              <select value={platform} onChange={(e) => setPlatform(e.target.value)}>
                {platforms.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <div className="tone-grid">
            {Object.entries(tone).map(([key, value]) => (
              <label key={key} className="tone">
                <span>
                  {TONE_LABELS[key] ?? key} <b>{value.toFixed(2)}</b>
                </span>
                <input
                  type="range"
                  min={0}
                  max={1}
                  step={0.05}
                  value={value}
                  onChange={(e) => setTone({ ...tone, [key]: Number(e.target.value) })}
                />
              </label>
            ))}
          </div>
          {error && <p className="error-box">{error}</p>}
          <footer className="modal-foot">
            <button type="button" className="ghost" onClick={onClose}>
              取消
            </button>
            <button type="submit" className="primary" disabled={busy}>
              {busy ? <Spinner label="正在建立…" /> : "建立项目"}
            </button>
          </footer>
        </form>
      </div>
    </div>
  );
}
