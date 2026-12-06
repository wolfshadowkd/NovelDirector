import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type { DeltaSummary, RollbackPreview, StateView } from "../types";
import { Badge, Card, Empty, errorText, formatTime, Spinner } from "./ui";
import { RuntimeStatePanel } from "./StateCards";

export function RollbackPanel({
  projectId,
  state,
  refreshKey,
  onChanged,
}: {
  projectId: string;
  state: StateView;
  refreshKey: number;
  onChanged: () => void;
}) {
  const [deltas, setDeltas] = useState<DeltaSummary[]>([]);
  const [target, setTarget] = useState<number | null>(null);
  const [preview, setPreview] = useState<RollbackPreview | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    let cancelled = false;
    setError("");
    api
      .getDeltas(projectId)
      .then((rows) => {
        if (!cancelled) setDeltas(rows);
      })
      .catch((err) => {
        if (!cancelled) setError(errorText(err));
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, refreshKey]);

  const checkpoints = useMemo(() => {
    const versions = new Set<number>([0]);
    for (const delta of deltas) {
      if (delta.status === "committed" && delta.state_version < state.state_version) {
        versions.add(delta.state_version);
      }
    }
    return Array.from(versions).sort((a, b) => b - a);
  }, [deltas, state.state_version]);

  async function runPreview(value: number) {
    setTarget(value);
    setPreview(null);
    setNotice("");
    setError("");
    setBusy("preview");
    try {
      setPreview(await api.previewRollback(projectId, value));
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  async function execute() {
    if (target === null) return;
    setBusy("rollback");
    setError("");
    setNotice("");
    try {
      const result = (await api.rollback(
        projectId,
        target,
        note.trim() || `从 v${state.state_version} 回滚到 v${target}`,
      )) as { new_branch_no?: number; state_version?: number };
      setNotice(
        `回滚完成：新分支 #${result.new_branch_no ?? "?"}，状态回到 v${
          result.state_version ?? target
        }。旧分支的 Delta 标记为 superseded，仍可重放查看。`,
      );
      setPreview(null);
      setTarget(null);
      setNote("");
      onChanged();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  return (
    <div style={{ display: "grid", gap: 18 }}>
      <div className="rollback-layout">
        <div className="rollback-main">
        <Card
          title="回滚与分支"
          subtitle="回滚不会删除历史。它新建一个分支，从目标版本继续，旧分支保留用于审计与重放。"
          actions={<Badge tone="accent">当前分支 #{state.branch_no}</Badge>}
        >
          <div className="check-banner check-warn">
            <b>本页仍按旧 Delta 账本计算</b>
            <span>
              V3 章节定稿只写 state_snapshots，不写 state_deltas；「实时状态」读取的是
              最新快照。因此这里的检查点暂不包含这些章节，两个页面的版本号可能不同。
            </span>
          </div>

          <div className="stat-row">
            <div className="stat">
              <span className="muted small">当前状态版本</span>
              <b>v{state.state_version}</b>
            </div>
            <div className="stat">
              <span className="muted small">可回滚检查点</span>
              <b>{checkpoints.length}</b>
            </div>
            <div className="stat">
              <span className="muted small">已提交 Delta</span>
              <b>{deltas.filter((d) => d.status === "committed").length}</b>
            </div>
            <div className="stat">
              <span className="muted small">superseded</span>
              <b>{deltas.filter((d) => d.status === "superseded").length}</b>
            </div>
          </div>

          <div className="callout">
            <div>
              <h4>回滚会做什么</h4>
              <ul className="plain-list small">
                <li>把目标版本之后的 Delta 标记为 superseded，并记录 superseded_by 指向新分支。</li>
                <li>用重放得到的状态覆盖运行时表，并写入 rollback 快照。</li>
                <li>将受影响的正文版本设为非当前，失效相关章节状态。</li>
                <li>定稿章节也会失效；这是修改已定稿剧情的唯一方式。</li>
              </ul>
            </div>
          </div>

          {error && <p className="error-box">{error}</p>}
          {notice && <p className="notice-box">{notice}</p>}

          <h4 className="section-title">选择一个检查点</h4>
          {checkpoints.length === 0 ? (
            <Empty>当前没有更早的版本可回滚。</Empty>
          ) : (
            <div className="checkpoint-list">
              {checkpoints.map((version) => {
                const delta = deltas.find(
                  (d) => d.status === "committed" && d.state_version === version,
                );
                return (
                  <button
                    key={version}
                    className={`checkpoint ${target === version ? "checkpoint-active" : ""}`}
                    onClick={() => runPreview(version)}
                    disabled={busy !== null}
                  >
                    <span>
                      <b>v{version}</b>
                      <span className="muted small">
                        {version === 0 ? "初始基线" : delta?.changes?.summary || "已提交状态"}
                      </span>
                    </span>
                    <span className="muted small">
                      {version === 0 ? "baseline" : formatTime(delta?.created_at)}
                    </span>
                  </button>
                );
              })}
            </div>
          )}

          {busy === "preview" && <Spinner label="正在计算影响范围…" />}

          {preview && (
            <div className="preview-card">
              <header>
                <h4>回滚预览 · 目标 v{preview.target_version}</h4>
                <Badge tone="warn">{preview.deltas_to_supersede} 条 Delta 将被 superseded</Badge>
              </header>
              <dl className="kv small">
                <dt>受影响章节</dt>
                <dd>
                  {preview.chapters_invalidated.length
                    ? preview.chapters_invalidated.map((no) => `第 ${no} 章`).join("、")
                    : "无"}
                </dd>
                <dt>受影响正文版本</dt>
                <dd>{preview.versions_affected.length}</dd>
                <dt>受影响循环</dt>
                <dd>{preview.loop_iterations_affected.length}</dd>
              </dl>
              {preview.warnings.map((warning, index) => (
                <p key={index} className="muted small">
                  · {warning}
                </p>
              ))}
              <label className="form-field">
                <span>回滚原因（写入审计记录）</span>
                <input
                  value={note}
                  onChange={(event) => setNote(event.target.value)}
                  placeholder={`从 v${state.state_version} 回滚到 v${preview.target_version}`}
                  maxLength={500}
                />
              </label>
              <button className="primary danger-btn" onClick={execute} disabled={busy !== null}>
                {busy === "rollback" ? <Spinner label="回滚中…" /> : "确认回滚并新建分支"}
              </button>
            </div>
          )}
        </Card>

      </div>

      <aside className="rollback-side">
        <Card title="当前历史" subtitle="superseded 只表示「不在当前分支上」，不是删除。">
          {deltas.length === 0 ? (
            <Empty>还没有 Delta。</Empty>
          ) : (
            <ol className="history-list">
              {deltas.map((delta) => (
                <li key={delta.id} className={delta.status === "superseded" ? "superseded" : ""}>
                  <div>
                    <b>v{delta.state_version}</b>
                    <code>{delta.id.slice(0, 8)}</code>
                    <Badge tone={delta.status === "committed" ? "good" : "bad"}>
                      {delta.status}
                    </Badge>
                  </div>
                  <p>{delta.changes?.summary || "（无摘要）"}</p>
                  <span className="muted small">
                    分支 #{delta.branch_no} · {delta.item_count} 项 · {formatTime(delta.created_at)}
                  </span>
                </li>
              ))}
            </ol>
          )}
        </Card>

        <Card title="回滚后的操作">
          <ol className="plain-list small">
            <li>回到导演台重新开一轮会话。</li>
            <li>提交新的 Delta，版本会从目标版本继续递增。</li>
            <li>重新渲染正文、校审、定稿。</li>
            <li>旧分支仍可通过 replay 接口按 branch_no 查看。</li>
          </ol>
        </Card>
      </aside>
      </div>

      {/* 运行时状态从「圣经与状态」迁来：它和回滚共用同一份 Delta 日志与
          重放结果，放在一起才能回答「这一版状态怎么来的、能退到哪」。 */}
      <RuntimeStatePanel projectId={projectId} state={state} deltas={deltas} />
    </div>
  );
}
