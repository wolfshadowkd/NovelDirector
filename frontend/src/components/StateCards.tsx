import { useState } from "react";
import { api } from "../api";
import type {
  DeltaSummary,
  ForeshadowState,
  ReconcileReport,
  StateView,
} from "../types";
import { Badge, Card, Empty, errorText, Progress, Spinner } from "./ui";

/**
 * 运行时状态视图。
 *
 * 原来它和「小说圣经」一起塞在「圣经与状态」一栏里，建书后第一个 tab 既讲
 * 设定又讲运行时状态，作者分不清「这是世界长什么样」还是「现在世界是什么样」。
 * 圣经迁到独立的「故事圣经」后，它跟着回滚与分支走：看的是同一份 Delta 日志
 * 与重放状态，放在一起才能回答「这一版状态是怎么来的、能退到哪」。
 *
 * 不读 Bible：圣经有独立的文档信封与审计链路，不能在这里再抄一份 legacy
 * 投影，否则同一份设定会同时出现两种形状、两个版本号。
 */

const ROLE_LABEL: Record<string, string> = {
  protagonist: "主角",
  deuteragonist: "第二主角",
  antagonist: "对手",
  supporting: "配角",
  minor: "龙套",
};

const THREAD_STATE_LABEL: Record<string, string> = {
  open: "进行中",
  resolved: "已收束",
  abandoned: "已放弃",
  dormant: "休眠",
};

const FORESHADOW_STATE_LABEL: Record<string, string> = {
  planted: "已埋",
  reinforced: "已强化",
  misdirected: "误导中",
  revealed: "已揭晓",
  closed: "已关闭",
  abandoned: "已放弃",
};

/**
 * 运行时状态视图：由 Delta 日志重放得到的权威状态。
 *
 * `deltas` 由调用方传入——回滚页自己已经取过一份，再取一次会让两个列表的
 * 刷新时机分叉（回滚后状态列表更新了、Delta 计数还是旧的）。
 */
export function RuntimeStatePanel({
  projectId,
  state,
  deltas,
}: {
  projectId: string;
  state: StateView;
  deltas: DeltaSummary[];
}) {
  const [reconcile, setReconcile] = useState<ReconcileReport | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function runReconcile() {
    setBusy(true);
    setError("");
    try {
      setReconcile(await api.reconcile(projectId));
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  const goals = state.goal_progress;
  const characterName = (id: string | null) =>
    state.characters.find((c) => c.id === id)?.name ?? "未指定";
  const holdingName = (id: string | null) =>
    state.characters.find((c) => c.id === id)?.name ?? "无人持有";

  return (
    <div className="state-layout">
      <div className="state-main">
        <Card
          title="状态视图"
          subtitle="由 Delta 日志重放得到的权威状态；正文只是它的渲染结果。"
          actions={
            <button className="ghost" onClick={runReconcile} disabled={busy}>
              {busy ? <Spinner label="校验中…" /> : "运行 reconcile"}
            </button>
          }
        >
          {error && <p className="error-box">{error}</p>}
          <div className="stat-row">
            <div className="stat">
              <span className="muted small">state_version</span>
              <b>v{state.state_version}</b>
            </div>
            <div className="stat">
              <span className="muted small">当前分支</span>
              <b>#{state.branch_no}</b>
            </div>
            <div className="stat">
              <span className="muted small">角色</span>
              <b>{state.characters.length}</b>
            </div>
            <div className="stat">
              <span className="muted small">已提交 Delta</span>
              <b>{deltas.filter((d) => d.status === "committed").length}</b>
            </div>
          </div>

          {reconcile && (
            <div className={`check-banner ${reconcile.diffs.length ? "check-bad" : "check-good"}`}>
              <b>{reconcile.diffs.length ? "状态漂移" : "状态一致"}</b>
              <span>
                投影表 {reconcile.compared_tables} 张 · 目标 v{reconcile.target_version} · 重放基线 v
                {reconcile.baseline_version}
              </span>
              {reconcile.diffs.map((diff, index) => (
                <pre key={index}>{JSON.stringify(diff, null, 2)}</pre>
              ))}
            </div>
          )}

          <h4 className="section-title">角色运行时状态</h4>
          <div className="character-grid">
            {state.characters.map((character) => (
              <article key={character.id} className="character">
                <header>
                  <div>
                    <h5>{character.name}</h5>
                    <span className="muted small">{ROLE_LABEL[character.role] ?? character.role}</span>
                  </div>
                  <Badge tone={character.status === "alive" ? "good" : "bad"}>
                    {character.status}
                  </Badge>
                </header>
                <dl className="kv small">
                  {/* 文档口径优先（core_desire / current_emotion），旧列兜底：
                      0016 之前写的书只有 current_goal / emotion，不能让面板空着。 */}
                  <dt>核心欲望</dt>
                  <dd>{character.core_desire || character.current_goal || "—"}</dd>
                  <dt>当前情绪</dt>
                  <dd>
                    {character.current_emotion?.label || character.emotion || "—"}
                  </dd>
                  <dt>核心恐惧</dt>
                  <dd>{character.core_fear || "—"}</dd>
                </dl>
                {(state.character_goals ?? []).some(
                  (goal) => goal.character_id === character.id,
                ) && (
                  <div className="character-goals">
                    <span className="muted small">目标栈</span>
                    <ul>
                      {(state.character_goals ?? [])
                        .filter((goal) => goal.character_id === character.id)
                        .map((goal) => (
                          <li key={goal.id}>
                            <Badge
                              tone={
                                goal.status === "active"
                                  ? "good"
                                  : goal.status === "achieved"
                                    ? "neutral"
                                    : "bad"
                              }
                            >
                              {goal.horizon}
                            </Badge>{" "}
                            {goal.content}
                          </li>
                        ))}
                    </ul>
                  </div>
                )}
              </article>
            ))}
          </div>

          <h4 className="section-title">关系</h4>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>从</th>
                  <th>到</th>
                  <th>类型</th>
                  <th>好感</th>
                  <th>信任</th>
                  <th>立场</th>
                </tr>
              </thead>
              <tbody>
                {state.relationships.map((relation) => (
                  <tr key={relation.id}>
                    <td>{characterName(relation.from_character)}</td>
                    <td>{characterName(relation.to_character)}</td>
                    <td>{relation.relation_type}</td>
                    <td>{relation.affinity}</td>
                    <td>{relation.trust}</td>
                    <td className="muted">{relation.stance || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <h4 className="section-title">目标进度</h4>
          <div className="goal-list">
            {goals.map((goal) => (
              <div key={goal.id} className={`goal goal-${goal.level}`}>
                <div className="goal-head">
                  <span>
                    <Badge tone="neutral">{goal.level}</Badge>
                    <b>{goal.title}</b>
                  </span>
                  <span className="muted small">
                    {Number(goal.progress).toFixed(1)}% · {goal.status}
                  </span>
                </div>
                <Progress value={Number(goal.progress)} />
              </div>
            ))}
          </div>

          <h4 className="section-title">时间线</h4>
          {state.timeline.length === 0 ? (
            <Empty>暂无时间线事件。</Empty>
          ) : (
            <ol className="timeline">
              {state.timeline.map((event) => (
                <li key={event.id}>
                  <span className="muted small">
                    第 {event.chapter_no} 章 · {event.story_time || "未标注"}
                  </span>
                  <p>{event.summary}</p>
                </li>
              ))}
            </ol>
          )}
        </Card>
      </div>

      <aside className="state-side">
        <Card title="主线与伏笔">
          <h5 className="section-title">主线</h5>
          {state.threads.map((thread) => (
            <div key={thread.id} className="thread">
              <div className="goal-head">
                <b>{thread.name}</b>
                <Badge tone={thread.state === "open" ? "accent" : "good"}>
                  {THREAD_STATE_LABEL[thread.state] ?? thread.state}
                </Badge>
              </div>
              <Progress value={Number(thread.progress) * 100} />
              <span className="muted small">
                承诺回收：第 {thread.promised_payoff_chapter ?? "?"} 章
              </span>
            </div>
          ))}
          <h5 className="section-title">伏笔</h5>
          {state.foreshadows.map((item: ForeshadowState) => (
            <div key={item.id} className="foreshadow">
              <p>{item.content}</p>
              <span className="muted small">
                {FORESHADOW_STATE_LABEL[item.state] ?? item.state} · 重要度 {item.importance} · 第{" "}
                {item.planted_chapter} 章埋下
              </span>
            </div>
          ))}
        </Card>

        <Card title="真相碎片">
          {state.truth_fragments.length === 0 ? (
            <Empty>暂无。</Empty>
          ) : (
            state.truth_fragments.map((fragment) => (
              <div key={fragment.id} className="truth">
                <Badge tone={fragment.revealed_level > 0 ? "good" : "neutral"}>
                  level {fragment.revealed_level}
                </Badge>
                <p>{fragment.content}</p>
              </div>
            ))
          )}
        </Card>

        <Card title="物品">
          {state.holdings.length === 0 ? (
            <Empty>暂无。</Empty>
          ) : (
            <ul className="plain-list">
              {state.holdings.map((holding) => (
                <li key={holding.id}>
                  <b>{holding.item_name}</b>
                  <span className="muted small">
                    {holdingName(holding.holder_character)} · ×{holding.quantity}
                    {holding.location_note ? ` · ${holding.location_note}` : ""}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </aside>
    </div>
  );
}
