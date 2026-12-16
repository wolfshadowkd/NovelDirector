import React from "react";
import type {
  ContractCategory,
  ContractDocument,
  ContractLevel,
  ContractRule,
  StoryContractV2,
} from "../types";
import { CONTRACT_CATEGORY_LABELS } from "../types";
import { Badge, Card, Empty, PANEL_STYLE } from "./ui";

export function isContractV2(value: unknown): value is StoryContractV2 {
  if (!value || typeof value !== "object") return false;
  const v = value as Record<string, unknown>;
  return v.contract_version === "2.0" && Array.isArray(v.timeline_guards);
}

/** 八类的展示顺序，与后端 `CONTRACT_CATEGORIES` 同一份。 */
const CATEGORY_ORDER: ContractCategory[] = [
  "identity",
  "character",
  "world_and_canon",
  "causality",
  "creative_authority",
  "narrative_expression",
  "pacing_and_experience",
  "content_and_quality",
];

const LEVEL_LABEL: Record<ContractLevel, string> = {
  mandatory: "强制",
  principle: "原则",
  preference: "偏好",
};

const LEVEL_TONE: Record<ContractLevel, "bad" | "warn" | "neutral"> = {
  mandatory: "bad",
  principle: "warn",
  preference: "neutral",
};

const SOURCE_LABEL: Record<string, string> = {
  kernel: "故事内核",
  genesis: "开局状态",
  bible: "故事圣经",
  inferred: "AI 推断",
};

const MUTED: React.CSSProperties = { color: "var(--muted)", fontSize: 12, lineHeight: 1.6 };

/** 一条规则：正文在上，依据 / 原因 / 改法在下，信息量全给但不抢正文视线。 */
const RuleRow: React.FC<{ rule: ContractRule }> = ({ rule }) => (
  <div className="contract-rule">
    <div className="contract-rule-head">
      <Badge tone={LEVEL_TONE[rule.level]}>{LEVEL_LABEL[rule.level]}</Badge>
      <span className="contract-rule-body">{rule.rule}</span>
      {rule.status === "proposed" && <Badge tone="neutral">待确认</Badge>}
    </div>
    {(rule.source || rule.rationale || rule.source_reference.length > 0 || rule.override_policy) && (
      <div className="contract-rule-meta">
        {rule.source && (
          <span>
            依据：{SOURCE_LABEL[rule.source] ?? rule.source}
            {rule.source_reference.length > 0 && (
              <span className="contract-refs">{rule.source_reference.join("、")}</span>
            )}
          </span>
        )}
        {rule.rationale && <span>原因：{rule.rationale}</span>}
        {rule.override_policy && <span>改动：{rule.override_policy}</span>}
      </div>
    )}
  </div>
);

export const ContractCard: React.FC<{
  document?: StoryContractV2 | ContractDocument;
  contract?: StoryContractV2 | ContractDocument;
  problems?: Array<{ rule_id?: string; issue: string } | string>;
  /** 历史调用方仍在传：新契约不写开局禁区，已不再需要它。 */
  milestones?: Array<{ milestone_id: string; summary: string }>;
  onConfirm?: () => void;
  busy?: boolean;
  /** 成书后的契约页：旧契约缺护栏时就地补齐（从已确认内核派生，不改规则）。 */
  onRepairGuard?: () => void;
  repairing?: boolean;
}> = ({
  document: docProp,
  contract: contractProp,
  problems = [],
  onConfirm,
  busy = false,
  onRepairGuard,
  repairing = false,
}) => {
  const document = docProp ?? contractProp;
  if (!document) return null;

  if (isContractV2(document)) {
    return <LegacyContract contract={document} problems={problems} />;
  }

  const doc = document as ContractDocument;
  const constraints = doc.narrative_constraints ?? {};
  const total = CATEGORY_ORDER.reduce((sum, key) => sum + (constraints[key]?.length ?? 0), 0);
  const guard = doc.style_and_tone_guard;
  const guardMissing = !guard || (guard.tone_rules?.length ?? 0) === 0;

  return (
    <div style={{ display: "grid", gap: 12 }}>
      {problems.length > 0 && (
        <div className="check-banner check-warn">
          <b>契约自检提示</b>
          <span>
            {problems
              .map((p) => (typeof p === "string" ? p : p.issue))
              .filter(Boolean)
              .join("；")}
          </span>
        </div>
      )}

      {guardMissing && (
        <div className="check-banner" style={{ background: "rgba(217,124,109,0.14)", borderColor: "var(--bad)", color: "var(--bad)" }}>
          <b>⚠️ 文风护栏缺失</b>
          <span>
            这份契约没有 style_and_tone_guard.tone_rules（全书文风要求）。
            确认之后正文将没有项目级文风约束——请重新编译契约，补齐后再确认。
          </span>
          {onRepairGuard && (
            <span>
              <button
                className="ghost small"
                onClick={onRepairGuard}
                disabled={repairing}
                title="从已确认内核的叙事基调派生一份最小文风护栏，不改动任何一条规则"
                style={{ marginTop: 4 }}
              >
                {repairing ? "正在补齐…" : "从已确认内核补齐文风护栏"}
              </button>
            </span>
          )}
        </div>
      )}

      <Card
        title="创作契约"
        subtitle="约束 AI 之后怎么写，不规定剧情会怎么走。每条都写明依据、等级和改动权限。"
        actions={
          <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
            <Badge tone={doc.lifecycle_status === "confirmed" ? "good" : "accent"}>
              {doc.lifecycle_status === "confirmed" ? "已确认" : "草案"}
            </Badge>
            <Badge tone="neutral">{total} 条规则</Badge>
          </div>
        }
      >
        {doc.contract_purpose && (
          <p style={{ ...MUTED, marginBottom: 12, color: "var(--text-soft)" }}>{doc.contract_purpose}</p>
        )}

        {!guardMissing && guard && (
          <section style={{ marginBottom: 14 }}>
            <h4 className="section-title" style={{ marginTop: 0 }}>
              文风护栏
            </h4>
            <div className="contract-rules">
              {guard.tone_rules.map((rule) => (
                <div key={rule} className="contract-rule">
                  <div className="contract-rule-body">{rule}</div>
                </div>
              ))}
              {(guard.banned_jargon_or_cliches ?? []).length > 0 && (
                <div style={{ ...MUTED }}>
                  禁用套话：{guard.banned_jargon_or_cliches.join("、")}
                </div>
              )}
            </div>
          </section>
        )}

        {total === 0 ? (
          <Empty>这份契约还没有规则。</Empty>
        ) : (
          <div style={{ display: "grid", gap: 14 }}>
            {CATEGORY_ORDER.filter((key) => (constraints[key]?.length ?? 0) > 0).map((key) => (
              <section key={key}>
                <h4 className="section-title" style={{ marginTop: 0 }}>
                  {CONTRACT_CATEGORY_LABELS[key]}
                </h4>
                <div className="contract-rules">
                  {(constraints[key] ?? []).map((rule) => (
                    <RuleRow key={rule.rule_id || rule.rule} rule={rule} />
                  ))}
                </div>
              </section>
            ))}
          </div>
        )}
      </Card>

      <div className="contract-two-col">
        <div style={PANEL_STYLE}>
          <h4 className="section-title" style={{ marginTop: 0 }}>
            冲突处理
          </h4>
          <div className="contract-list">
            <div className="contract-list-label">优先级</div>
            <ul>
              {doc.conflict_resolution?.priority_principles?.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          </div>
          <div className="contract-list">
            <div className="contract-list-label">例外</div>
            <ul>
              {doc.conflict_resolution?.exception_rules?.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          </div>
          <div className="contract-list">
            <div className="contract-list-label">需要作者授权</div>
            <ul>
              {doc.conflict_resolution?.user_authorization_required?.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          </div>
        </div>

        <div style={PANEL_STYLE}>
          <h4 className="section-title" style={{ marginTop: 0 }}>
            改动约定
          </h4>
          <div className="contract-list">
            <div className="contract-list-label">已确认的规则</div>
            <p>{doc.change_policy?.confirmed_rule_change || "—"}</p>
          </div>
          <div className="contract-list">
            <div className="contract-list-label">待确认的规则</div>
            <p>{doc.change_policy?.proposed_rule_handling || "—"}</p>
          </div>
          <div className="contract-list">
            <div className="contract-list-label">未确定的事实</div>
            <p>{doc.change_policy?.unknown_fact_handling || "—"}</p>
          </div>
          {doc.unresolved_constraints?.length > 0 && (
            <div className="contract-list">
              <div className="contract-list-label">还没定的规则</div>
              <ul>
                {doc.unresolved_constraints.map((item) => (
                  <li key={item.topic}>
                    {item.topic}
                    {item.reason && <span className="muted small">（{item.reason}）</span>}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </div>

      {onConfirm && (
        <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <button
            className="primary"
            onClick={onConfirm}
            disabled={busy || guardMissing}
            title={guardMissing ? "先重新编译契约，补齐文风护栏" : undefined}
          >
            {busy ? "处理中…" : "✓ 确认创作契约，进入规划"}
          </button>
          <span className="muted small">
            {guardMissing
              ? "文风护栏缺失：补齐后才能确认。"
              : "确认只锁定规则，不改动内核、开局与圣经：它们仍是各自事实的唯一来源。"}
          </span>
        </div>
      )}
    </div>
  );
};

/**
 * 历史结构契约 v2（`timeline_guards` / `structural_obligations`）。
 *
 * 新契约不再生成这个形状：它把章节路标和开局禁区都写进了契约。历史项目
 * 仍要把当时确认过的东西显示出来，原样只读，不再参与闸门以外的判断。
 */
const LegacyContract: React.FC<{
  contract: StoryContractV2;
  problems: Array<{ rule_id?: string; issue: string } | string>;
}> = ({ contract, problems }) => {
  const so = contract.structural_obligations;
  return (
    <div style={{ display: "grid", gap: 12 }}>
      {problems.length > 0 && (
        <div className="check-banner check-warn">
          <b>契约自检提示</b>
          <span>
            {problems
              .map((p) => (typeof p === "string" ? p : p.issue))
              .filter(Boolean)
              .join("；")}
          </span>
        </div>
      )}
      <Card
        title="创作契约（历史结构契约）"
        subtitle="这份契约生成于旧版编译器：包含章节路标与开局禁区，只读保留，供追溯当时确认过什么。"
        actions={<Badge tone="neutral">v{contract.contract_version} · 只读</Badge>}
      >
        <div style={{ display: "grid", gap: 10 }}>
          {contract.timeline_guards.length > 0 && (
            <div className="contract-rules">
              {contract.timeline_guards.map((guard) => (
                <div className="contract-rule" key={guard.guard_id}>
                  <div className="contract-rule-head">
                    <Badge tone="bad">{guard.guard_id}</Badge>
                    <span className="contract-rule-body">{guard.event_description}</span>
                  </div>
                  <div className="contract-rule-meta">
                    <span>{guard.blocking_rule}</span>
                  </div>
                </div>
              ))}
            </div>
          )}
          {contract.character_voice_guards.length > 0 && (
            <div className="contract-rules">
              {contract.character_voice_guards.map((guard) => (
                <div className="contract-rule" key={guard.character_id}>
                  <div className="contract-rule-head">
                    <span className="contract-rule-body">{guard.character_name}</span>
                  </div>
                  <div className="contract-rule-meta">
                    <span>必须体现：{guard.must_reflect.join("；")}</span>
                    <span>禁止 OOC：{guard.forbidden_ooc.join("；")}</span>
                  </div>
                </div>
              ))}
            </div>
          )}
          {so && so.chapter_obligations.length > 0 && (
            <div className="muted small">
              另含 {so.chapter_obligations.length} 章路标与 {so.foreshadow_windows.length} 条伏笔窗口：
              它们属于规划，已不在新契约里，这里不再展开。
            </div>
          )}
        </div>
      </Card>
    </div>
  );
};
