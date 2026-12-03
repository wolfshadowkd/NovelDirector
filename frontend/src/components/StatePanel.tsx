import { useEffect, useState } from "react";
import { api } from "../api";
import type {
  DeltaSummary,
  ForeshadowState,
  GoalState,
  ReconcileReport,
  StateView,
} from "../types";
import { Badge, Card, Empty, errorText, formatTime, Progress, Spinner } from "./ui";

interface BiblePayload {
  bible: {
    current_version: number;
    rules: Array<{ rule_type?: string; hard?: boolean }>;
    power_system: Record<string, unknown>;
    geography: Array<{ name: string; note?: string }>;
    factions: Array<{ name: string; stance?: string }>;
    hidden_truth: string | null;
    loop_policy: Record<string, unknown> | null;
  };
  versions: Array<{ id: string; version: number; change_reason: string | null; created_at: string }>;
}

interface PlanPayload {
  plan_version: { version: number; kind: string; created_at: string };
  goals: GoalState[];
}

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

export function StatePanel({ projectId, refreshKey }: { projectId: string; refreshKey: number }) {
  const [state, setState] = useState<StateView | null>(null);
  const [bible, setBible] = useState<BiblePayload | null>(null);
  const [plan, setPlan] = useState<PlanPayload | null>(null);
  const [deltas, setDeltas] = useState<DeltaSummary[]>([]);
  const [reconcile, setReconcile] = useState<ReconcileReport | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");
  // FR-DIR-13：作者意图控制面（保存即生效，不升版）
  const [authorIntent, setAuthorIntent] = useState("");
  const [currentFocus, setCurrentFocus] = useState("");
  const [intentNotice, setIntentNotice] = useState("");

  useEffect(() => {
    let cancelled = false;
    setError("");
    Promise.all([
      api.getState(projectId),
      api.getBible(projectId),
      api.getPlan(projectId),
      api.getDeltas(projectId),
      api.getIntent(projectId),
    ])
      .then(([stateData, bibleData, planData, deltaData, intentData]) => {
        if (cancelled) return;
        setState(stateData);
        setBible(bibleData as unknown as BiblePayload);
        setPlan(planData as unknown as PlanPayload);
        setDeltas(deltaData);
        setAuthorIntent(intentData.author_intent);
        setCurrentFocus(intentData.current_focus);
      })
      .catch((err) => {
        if (!cancelled) setError(errorText(err));
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, refreshKey]);

  async function saveIntent() {
    setBusy("intent");
    setError("");
    setIntentNotice("");
    try {
      const saved = await api.updateIntent(projectId, {
        author_intent: authorIntent,
        current_focus: currentFocus,
      });
      setAuthorIntent(saved.author_intent);
      setCurrentFocus(saved.current_focus);
      setIntentNotice("已保存。下一轮导演会立刻读到这份意图，不需要升版。");
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  async function runReconcile() {
    setBusy("reconcile");
    setError("");
    try {
      setReconcile(await api.reconcile(projectId));
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  if (!state || !bible || !plan) {
    return error ? <p className="error-box">{error}</p> : <Empty>正在加载状态视图…</Empty>;
  }

  const goals = plan.goals.length ? plan.goals : state.goal_progress;
  const characterName = (id: string | null) =>
    state.characters.find((c) => c.id === id)?.name ?? "未指定";
  const holdingName = (id: string | null) =>
    state.characters.find((c) => c.id === id)?.name ?? "无人持有";

  return (
    <div className="state-layout">
      <div className="state-main">
        {/* FR-DIR-13：作者意图控制面。圣经页可编辑，保存即生效，不触发升版。 */}
        <Card
          title="作者意图"
          subtitle="全书意图与当前焦点：注入 Planner / Director 上下文，导演台常驻显示。保存即生效，不走圣经升版。"
          actions={
            <button className="primary" onClick={saveIntent} disabled={busy !== null}>
              {busy === "intent" ? <Spinner label="保存中…" /> : "保存意图"}
            </button>
          }
        >
          <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
            <label style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
              <span className="muted small">全书意图（这本书到底要写成什么样）</span>
              <textarea
                rows={2}
                value={authorIntent}
                onChange={(event) => setAuthorIntent(event.target.value)}
                placeholder="例：慢热悬疑，靠信息差推进，不写打脸爽点；主角始终不主动杀人。"
                style={{ width: "100%" }}
              />
            </label>
            <label style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
              <span className="muted small">当前焦点（最近这几章要盯住的事）</span>
              <textarea
                rows={2}
                value={currentFocus}
                onChange={(event) => setCurrentFocus(event.target.value)}
                placeholder="例：先把钟楼循环的规则交代清楚，别急着开新支线。"
                style={{ width: "100%" }}
              />
            </label>
            {intentNotice && (
              <div className="check-banner check-good">
                <b>已生效</b>
                <span>{intentNotice}</span>
              </div>
            )}
          </div>
        </Card>

        <Card
          title="状态视图"
          subtitle="由 Delta 日志重放得到的权威状态；正文只是它的渲染结果。"
          actions={
            <button className="ghost" onClick={runReconcile} disabled={busy !== null}>
              {busy === "reconcile" ? <Spinner label="校验中…" /> : "运行 reconcile"}
            </button>
          }
        >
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

        <Card title="Delta 日志" subtitle="append-only；回滚会把分支上的 Delta 标记为 superseded，但保留可重放。">
          {deltas.length === 0 ? (
            <Empty>还没有提交过状态变化。</Empty>
          ) : (
            <div className="delta-list">
              {deltas.map((delta) => (
                <article key={delta.id} className={`delta delta-${delta.status}`}>
                  <header>
                    <span>
                      <b>v{delta.state_version}</b>
                      <code>{delta.id.slice(0, 8)}</code>
                      <Badge tone={delta.status === "committed" ? "good" : "bad"}>
                        {delta.status}
                      </Badge>
                    </span>
                    <span className="muted small">
                      {formatTime(delta.created_at)} · 分支 #{delta.branch_no} · {delta.source}
                    </span>
                  </header>
                  <p>{delta.changes?.summary || "（无摘要）"}</p>
                  <span className="muted small">{delta.item_count} 条状态变化</span>
                </article>
              ))}
            </div>
          )}
        </Card>
      </div>

      <aside className="state-side">
        <Card title="小说圣经" subtitle={`版本 v${bible.bible.current_version}`}>
          <dl className="kv small">
            <dt>力量体系</dt>
            <dd>{String(bible.bible.power_system?.name ?? "—")}</dd>
            <dt>隐藏真相</dt>
            <dd>{bible.bible.hidden_truth || "—"}</dd>
            <dt>地点</dt>
            <dd>{bible.bible.geography.map((g) => g.name).join("、") || "—"}</dd>
            <dt>阵营</dt>
            <dd>{bible.bible.factions.map((f) => f.name).join("、") || "—"}</dd>
            <dt>循环策略</dt>
            <dd>
              {bible.bible.loop_policy?.enabled ? String(bible.bible.loop_policy.reset_signal ?? "启用") : "未启用"}
            </dd>
          </dl>
          <h5 className="section-title">硬规则</h5>
          <ul className="plain-list">
            {bible.bible.rules.map((rule, index) => (
              <li key={index}>
                <code>{rule.rule_type ?? "rule"}</code>
                {rule.hard && <Badge tone="warn">hard</Badge>}
              </li>
            ))}
          </ul>
        </Card>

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
