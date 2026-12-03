import React, { useState } from "react";
import type { NovelBibleV0, RoleTier } from "../types";
import { Badge } from "./ui";
import { EditableFieldCard } from "./EditableFieldCard";

type BibleTabId = "world" | "characters" | "power" | "factions" | "mysteries";

/**
 * 角色档位的展示元数据。与后端 `app/schemas/roles.py` 的 `RoleTier` 一一对应：
 * 核心档位（主角/搭档/对手）给强色，次要档位一律中性——它们本来就不该抢视觉。
 */
const ROLE_TIER_META: Record<RoleTier, { label: string; tone: "good" | "bad" | "neutral" }> = {
  protagonist: { label: "主角", tone: "good" },
  primary_support: { label: "核心搭档", tone: "good" },
  key_partner: { label: "核心搭档", tone: "good" },
  antagonist: { label: "主要对手", tone: "bad" },
  recurring_guest: { label: "反复出场", tone: "neutral" },
  supporting: { label: "重要配角", tone: "neutral" },
  minor: { label: "次要角色", tone: "neutral" },
  other: { label: "其他", tone: "neutral" },
};

const UNKNOWN_TIER = { label: "配角", tone: "neutral" as const };

function roleTierMeta(tier?: string | null) {
  return (tier && ROLE_TIER_META[tier as RoleTier]) || UNKNOWN_TIER;
}

const CARD: React.CSSProperties = {
  backgroundColor: "#12171f",
  border: "1px solid #30363d",
  borderRadius: 8,
  padding: "14px 16px",
  marginBottom: 14,
};

const SECTION: React.CSSProperties = {
  fontSize: 13,
  color: "#a371f7",
  fontWeight: 600,
  marginBottom: 12,
  display: "flex",
  alignItems: "center",
  justifyContent: "space-between",
  borderBottom: "1px solid #21262d",
  paddingBottom: 6,
};

const ITEM_CARD: React.CSSProperties = {
  backgroundColor: "#161b22",
  border: "1px solid #21262d",
  borderRadius: 6,
  padding: "12px 14px",
  boxSizing: "border-box",
  display: "flex",
  flexDirection: "column",
};

const MUTED: React.CSSProperties = {
  color: "#8b949e",
  fontSize: 12,
  lineHeight: 1.5,
};

const BODY: React.CSSProperties = {
  color: "#c9d1d9",
  fontSize: 13,
  lineHeight: 1.6,
  whiteSpace: "pre-wrap",
};

function text(val: any): string {
  if (val === null || val === undefined) return "";
  if (typeof val === "string") return val;
  if (typeof val === "object" && "value" in val) return text(val.value);
  if (Array.isArray(val)) return val.map(text).filter(Boolean).join("、");
  return String(val);
}

const FieldRow: React.FC<{ label: string; value?: any; style?: React.CSSProperties }> = ({ label, value, style }) => {
  const content = text(value);
  if (!content) return null;
  return (
    <div style={{ marginBottom: 6, ...style }}>
      <span style={{ fontSize: 12, color: "#8b949e", fontWeight: 500 }}>{label}：</span>
      <span style={BODY}>{content}</span>
    </div>
  );
};

/**
 * 骨架阶段还没生成的字段，折叠成一行说明。
 *
 * 这些字段属于**扩写期**（见后端 `bible_spec.py` 的 `expansion_fields`），
 * 骨架阶段渲染出来只会是一排「（空）」——作者看到的是「坏了」，而不是
 * 「还没轮到」。列出来比藏起来好：知道第 5 步会补什么，才敢往下走。
 */
const DeferredNote: React.FC<{ items: string[]; style?: React.CSSProperties }> = ({
  items,
  style,
}) => (
  <div
    style={{
      fontSize: 11,
      color: "#8b949e",
      lineHeight: 1.6,
      padding: "5px 8px",
      backgroundColor: "#0d111766",
      border: "1px dashed #30363d",
      borderRadius: 4,
      ...style,
    }}
  >
    ⏳ 待扩写：{items.join(" / ")}
    <span style={{ color: "#6e7681" }}>　（确认初始状态后自动补齐）</span>
  </div>
);

export const BibleCard: React.FC<{
  bible: NovelBibleV0;
  projectId?: string;
  fieldSources?: Record<string, "user_input" | "user_edited">;
  workingVersion?: number;
  isConfirmedDoc?: boolean;
  onRefreshEnvelope?: () => void;
  /**
   * `skeleton` = 只生成了骨架，扩写期字段还没写。
   * 默认 `full`：字段一律照常渲染（回看、终审、其他调用方行为不变）。
   */
  phase?: "skeleton" | "full";
}> = ({
  bible,
  projectId,
  fieldSources = {},
  workingVersion = 1,
  isConfirmedDoc,
  onRefreshEnvelope,
  phase = "full",
}) => {
  const b = bible || {};
  const skeleton = phase === "skeleton";
  const isConfirmed = isConfirmedDoc ?? (b.lifecycle_status === "confirmed");
  const world = b.world || {};
  const worldRules = world.world_rules || b.world_rules || [];
  const powerSystems = b.power_systems || b.ability_systems || [];
  const keyItems = b.key_items || [];
  const factions = b.factions || [];
  const locations = b.locations || [];
  const characters = b.characters || [];
  const relationships = b.relationships || [];
  const mysteries = b.mystery_registry || [];
  const commonKnowledge = b.common_knowledge_baseline || [];
  const unresolved = b.unresolved_items || [];

  // 建立角色 ID -> 名字映射
  const charMap: Record<string, string> = {};
  for (const c of characters) {
    const id = text(c.character_id || (c as any).id);
    const name = text(c.name);
    if (id && name) {
      charMap[id] = name;
    }
  }

  const getCharName = (id?: string | null): string => {
    if (!id) return "";
    const cleanId = text(id);
    return charMap[cleanId] || cleanId;
  };

  const [activeTab, setActiveTab] = useState<BibleTabId>("world");
  const [viewMode, setViewMode] = useState<"tabs" | "all">("tabs");

  const hasWorldBase = Boolean(world.background || world.setting || world.macro_environment || world.world_state_premise);
  const hasMysteryLeak = mysteries.some((m) => Boolean(m.truth_summary));
  const highUnresolvedCount = unresolved.filter((u) => u.importance === "high").length;

  const filledModules = [
    hasWorldBase,
    worldRules.length > 0,
    locations.length > 0,
    characters.length > 0,
    relationships.length > 0,
    powerSystems.length > 0,
    keyItems.length > 0,
    factions.length > 0,
    mysteries.length > 0,
    commonKnowledge.length > 0,
  ].filter(Boolean).length;

  const tabs: Array<{
    id: BibleTabId;
    icon: string;
    label: string;
    countLabel: string;
    hasAlert?: boolean;
    alertTone?: "danger" | "warn";
    muted?: boolean;
  }> = [
    {
      id: "world",
      icon: "🌍",
      label: "世界与法则",
      countLabel: `${worldRules.length}法·${locations.length}地`,
      hasAlert: !hasWorldBase,
      alertTone: "warn",
    },
    {
      id: "characters",
      icon: "👤",
      label: "人物与关系",
      countLabel: `${characters.length}人·${relationships.length}关`,
      hasAlert: characters.length === 0,
      alertTone: "warn",
    },
    {
      id: "power",
      icon: "⚡",
      label: "力量与物品",
      countLabel: `${powerSystems.length}系·${keyItems.length}物`,
      muted: powerSystems.length === 0 && keyItems.length === 0,
    },
    {
      id: "factions",
      icon: "🏰",
      label: "核心势力",
      countLabel: `${factions.length}`,
      muted: factions.length === 0,
    },
    {
      id: "mysteries",
      icon: "🔮",
      label: "谜题与基线",
      countLabel: unresolved.length > 0 ? `${mysteries.length}谜·${unresolved.length}未决` : `${mysteries.length}谜·${commonKnowledge.length}常`,
      hasAlert: hasMysteryLeak || highUnresolvedCount > 0 || unresolved.length > 0,
      alertTone: hasMysteryLeak ? "danger" : "warn",
    },
  ];

  const showTab = (id: BibleTabId) => viewMode === "all" || activeTab === id;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {/* 顶部精简总览 + 视图切换 + Tab 导航栏 */}
      <div
        style={{
          backgroundColor: "#12171f",
          border: "1px solid #30363d",
          borderRadius: 8,
          padding: "10px 14px",
          display: "flex",
          flexDirection: "column",
          gap: 10,
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            flexWrap: "wrap",
            gap: 8,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", fontSize: 12, color: "#8b949e" }}>
            {/* 骨架阶段按「模块完整度」算必然偏低（常识基线、关系网这些本来就是扩写才写），
                摆一个 4/10 只会让人以为坏了。这里换成阶段说明。 */}
            {skeleton ? (
              <span style={{ color: "#d2a8ff" }}>🦴 骨架阶段 · 细节待第 5 步补全</span>
            ) : (
              <span>
                模块完整度 <strong style={{ color: "#f0f6fc" }}>{filledModules}/10</strong>
              </span>
            )}
            <span>·</span>
            <span>{characters.length} 位人物</span>
            <span>·</span>
            <span>{worldRules.length} 条法则</span>
            {unresolved.length > 0 && (
              <>
                <span>·</span>
                <span style={{ color: highUnresolvedCount > 0 ? "#d29922" : "#8b949e" }}>
                  {unresolved.length} 条未决设定
                </span>
              </>
            )}
            {hasMysteryLeak && (
              <>
                <span>·</span>
                <span style={{ color: "#f85149", fontWeight: 600 }}>存在谜底泄露风险</span>
              </>
            )}
          </div>

          <button
            type="button"
            onClick={() => setViewMode((m) => (m === "tabs" ? "all" : "tabs"))}
            style={{
              backgroundColor: viewMode === "all" ? "#a371f722" : "#161b22",
              border: `1px solid ${viewMode === "all" ? "#a371f7" : "#30363d"}`,
              color: viewMode === "all" ? "#d2a8ff" : "#8b949e",
              borderRadius: 6,
              padding: "4px 10px",
              fontSize: 12,
              cursor: "pointer",
            }}
          >
            {viewMode === "tabs" ? "📜 平铺全文" : "📑 分页视图"}
          </button>
        </div>

        {viewMode === "tabs" && (
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
            {tabs.map((tab) => {
              const isActive = activeTab === tab.id;
              const dotColor = tab.alertTone === "danger" ? "#f85149" : "#d29922";
              return (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setActiveTab(tab.id)}
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 6,
                    padding: "6px 12px",
                    borderRadius: 6,
                    border: `1px solid ${isActive ? "#a371f7" : "#30363d"}`,
                    backgroundColor: isActive ? "#a371f720" : "#161b22",
                    color: isActive ? "#f0f6fc" : tab.muted ? "#6e7681" : "#c9d1d9",
                    fontSize: 13,
                    fontWeight: isActive ? 600 : 500,
                    cursor: "pointer",
                    position: "relative",
                    transition: "all 0.15s ease",
                  }}
                >
                  <span>{tab.icon}</span>
                  <span>{tab.label}</span>
                  <span
                    style={{
                      fontSize: 11,
                      padding: "1px 6px",
                      borderRadius: 10,
                      backgroundColor: isActive ? "#a371f733" : "#21262d",
                      color: isActive ? "#d2a8ff" : "#8b949e",
                      fontWeight: 500,
                    }}
                  >
                    {tab.countLabel}
                  </span>
                  {tab.hasAlert && (
                    <span
                      title={tab.alertTone === "danger" ? "存在需处理的警告" : "存在待完善或未决事项"}
                      style={{
                        width: 7,
                        height: 7,
                        borderRadius: "50%",
                        backgroundColor: dotColor,
                        display: "inline-block",
                        marginLeft: 2,
                      }}
                    />
                  )}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* Tab 1: 🌍 世界与法则（世界基础 + 物理法则 + 核心地标） */}
      {showTab("world") && (
        <>
          {/* 1. 世界基础与宏观环境 */}
      <div style={CARD}>
        <div style={SECTION}>
          <span>🌍 世界基础与宏观环境</span>
          <span style={{ fontSize: 11, color: "#8b949e", fontWeight: "normal" }}>
            {skeleton ? "世界前提与核心法则" : "时代背景、科技等级与宏观局势"}
          </span>
        </div>

        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          {projectId ? (
            <>
              <EditableFieldCard
                projectId={projectId}
                docType="bible"
                fieldPath="world.background"
                label="世界背景设定"
                value={world.background || world.setting || ""}
                sourceType={fieldSources["world.background"]}
                isConfirmedDoc={isConfirmed}
                workingVersion={workingVersion}
                multiline
                rows={3}
                onUpdated={onRefreshEnvelope}
                style={{ marginBottom: 0, height: "100%" }}
              />
              {skeleton ? (
                <DeferredNote items={["时代与科技等级"]} style={{ height: "100%", boxSizing: "border-box", display: "flex", alignItems: "center" }} />
              ) : (
                <EditableFieldCard
                  projectId={projectId}
                  docType="bible"
                  fieldPath="world.era_and_tech_level"
                  label="时代与科技等级"
                  value={world.era_and_tech_level ?? ""}
                  sourceType={fieldSources["world.era_and_tech_level"]}
                  isConfirmedDoc={isConfirmed}
                  workingVersion={workingVersion}
                  multiline
                  rows={3}
                  onUpdated={onRefreshEnvelope}
                  style={{ marginBottom: 0, height: "100%" }}
                />
              )}
            </>
          ) : (
            <>
              <div style={ITEM_CARD}>
                <div style={{ fontWeight: 600, fontSize: 12, color: "#8b949e", marginBottom: 4 }}>世界背景设定</div>
                <div style={BODY}>{world.background || world.setting || "（未设定）"}</div>
              </div>
              {skeleton ? (
                <DeferredNote items={["时代与科技等级"]} style={{ height: "100%", boxSizing: "border-box", display: "flex", alignItems: "center" }} />
              ) : (
                <div style={ITEM_CARD}>
                  <div style={{ fontWeight: 600, fontSize: 12, color: "#8b949e", marginBottom: 4 }}>时代与科技等级</div>
                  <div style={BODY}>{world.era_and_tech_level || "（未设定）"}</div>
                </div>
              )}
            </>
          )}
        </div>

        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12, marginTop: 12 }}>
          {skeleton ? (
            <DeferredNote items={["宏观环境与社会局势"]} style={{ height: "100%", boxSizing: "border-box", display: "flex", alignItems: "center" }} />
          ) : projectId ? (
            <EditableFieldCard
              projectId={projectId}
              docType="bible"
              fieldPath="world.macro_environment"
              label="宏观环境与社会局势"
              value={world.macro_environment || world.world_state_premise || ""}
              sourceType={fieldSources["world.macro_environment"]}
              isConfirmedDoc={isConfirmed}
              workingVersion={workingVersion}
              multiline
              rows={3}
              onUpdated={onRefreshEnvelope}
              style={{ marginBottom: 0, height: "100%" }}
            />
          ) : (
            <div style={ITEM_CARD}>
              <div style={{ fontWeight: 600, fontSize: 12, color: "#8b949e", marginBottom: 4 }}>宏观环境与社会局势</div>
              <div style={BODY}>{world.macro_environment || world.world_state_premise || "（未设定）"}</div>
            </div>
          )}

          <div style={ITEM_CARD}>
            <div style={{ fontWeight: 600, fontSize: 12, color: "#8b949e", marginBottom: 4 }}>危机成因与生存环境</div>
            {world.apocalypse?.cause || world.apocalypse?.survival_environment ? (
              <>
                {world.apocalypse?.cause && <FieldRow label="末世成因" value={world.apocalypse.cause} />}
                {world.apocalypse?.survival_environment && (
                  <FieldRow label="生存环境" value={world.apocalypse.survival_environment} />
                )}
              </>
            ) : (
              <div style={{ ...MUTED, fontStyle: "italic" }}>常规世界观，无宏观毁灭性危机</div>
            )}
          </div>
        </div>
      </div>

      {/* 2. 客观世界规则 (World Rules - Responsive 2-Col Grid) */}
      <div style={CARD}>
        <div style={SECTION}>
          <span>📏 客观世界物理与运转法则 ({worldRules.length})</span>
          <span style={{ fontSize: 11, color: "#8b949e", fontWeight: "normal" }}>
            不可篡改的底层法则、作用范围与硬性约束
          </span>
        </div>

        {worldRules.length === 0 ? (
          <div style={{ ...MUTED, fontStyle: "italic", padding: "6px 8px" }}>暂无独立规则记录</div>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))", gap: 12 }}>
            {worldRules.map((rule, idx) => (
              <div key={rule.rule_id || `rule-${idx}`} style={ITEM_CARD}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
                  <span style={{ fontWeight: 600, color: "#58a6ff", fontSize: 13 }}>
                    {text(rule.name) || `规则 ${idx + 1}`}
                  </span>
                  {rule.scope && <Badge tone="neutral">范围: {text(rule.scope)}</Badge>}
                </div>
                <div style={{ ...BODY, flex: 1 }}>{text(rule.description) || text(rule.rule)}</div>
                {rule.absolute_limits && (
                  <div
                    style={{
                      marginTop: 8,
                      padding: "4px 8px",
                      backgroundColor: "#f8514915",
                      border: "1px solid #f8514933",
                      borderRadius: 4,
                      fontSize: 12,
                    }}
                  >
                    <span style={{ color: "#f85149", fontWeight: 600 }}>硬约束：</span>
                    <span style={{ color: "#ff7b72" }}>{text(rule.absolute_limits)}</span>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

          {/* 3. 核心地标 (Locations - Responsive Grid) */}
          <div style={CARD}>
            <div style={SECTION}>
              <span>🗺️ 核心地标 ({locations.length})</span>
              <span style={{ fontSize: 11, color: "#8b949e", fontWeight: "normal" }}>地形气候与战略舞台</span>
            </div>
            {locations.length === 0 ? (
              <div style={{ ...MUTED, fontStyle: "italic", padding: "6px 8px" }}>暂无重要地标</div>
            ) : (
              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))", gap: 12 }}>
                {locations.map((loc, idx) => (
                  <div key={loc.location_id || `loc-${idx}`} style={ITEM_CARD}>
                    <div style={{ fontWeight: 600, color: "#79c0ff", marginBottom: 4 }}>{loc.name}</div>
                    <FieldRow label="地形气候" value={loc.terrain_and_climate} />
                    <FieldRow label="感官锚点" value={loc.sensory_detail} />
                    <FieldRow label="稳定特征" value={loc.stable_features} />
                    <FieldRow label="通行条件" value={loc.access_conditions} />
                    <FieldRow label="战略价值" value={loc.strategic_value} />
                  </div>
                ))}
              </div>
            )}
          </div>
        </>
      )}

      {/* Tab 3: ⚡ 力量与物品（力量体系 + 关键物品） */}
      {showTab("power") && (
        <>
          {/* 3. 能力与力量体系 (Power Systems) */}
      <div style={CARD}>
        <div style={SECTION}>
          <span>⚡ 力量体系与超凡机制 ({powerSystems.length})</span>
          <span style={{ fontSize: 11, color: "#8b949e", fontWeight: "normal" }}>
            核心运转逻辑、阶层划分与代价法则
          </span>
        </div>

        {powerSystems.length === 0 ? (
          <div style={{ ...MUTED, fontStyle: "italic", padding: "6px 8px" }}>
            非超凡/无修炼体系题材，能力体系留空
          </div>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            {powerSystems.map((ps, idx) => (
              <div key={ps.system_id || `ps-${idx}`} style={ITEM_CARD}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8, borderBottom: "1px solid #21262d", paddingBottom: 6 }}>
                  <span style={{ fontWeight: 600, color: "#d2a8ff", fontSize: 14 }}>
                    {text(ps.name) || `体系 ${idx + 1}`}
                  </span>
                  {ps.category && <Badge tone="accent">{ps.category}</Badge>}
                </div>

                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
                  <div>
                    <div style={{ fontWeight: 600, fontSize: 12, color: "#8b949e", marginBottom: 4 }}>核心运作机制</div>
                    <div style={BODY}>{ps.core_mechanic || ps.core_function || "（未设定）"}</div>
                  </div>

                  <div>
                    <div style={{ fontWeight: 600, fontSize: 12, color: "#8b949e", marginBottom: 4 }}>绝对法则与施展代价</div>
                    {/* 代价（limitations_and_costs）是骨架字段，边界（hard_rules）是扩写字段。
                        两者混在一栏时，骨架阶段会只显示「无特殊施展代价」——把已经写好的
                        代价藏了起来，反而像是没写。 */}
                    {ps.limitations_and_costs && ps.limitations_and_costs.length > 0 && (
                      <>
                        <div style={{ fontSize: 11, color: "#8b949e", marginBottom: 2 }}>代价与限制</div>
                        <ul style={{ margin: "0 0 6px 16px", padding: 0, ...BODY }}>
                          {ps.limitations_and_costs.map((cost: string, cIdx: number) => (
                            <li key={`lc-${cIdx}`}>{cost}</li>
                          ))}
                        </ul>
                      </>
                    )}
                    {skeleton ? (
                      <DeferredNote items={["硬边界"]} style={{ marginTop: 4 }} />
                    ) : ps.hard_rules && ps.hard_rules.length > 0 ? (
                      <>
                        <div style={{ fontSize: 11, color: "#8b949e", marginBottom: 2 }}>绝对边界</div>
                        <ul style={{ margin: "0 0 0 16px", padding: 0, ...BODY }}>
                          {ps.hard_rules.map((rule, rIdx) => (
                            <li key={`hr-${rIdx}`}>{rule}</li>
                          ))}
                        </ul>
                      </>
                    ) : (
                      <div style={{ ...MUTED, fontStyle: "italic" }}>无额外硬边界</div>
                    )}
                  </div>
                </div>

                {ps.tier_system && ps.tier_system.length > 0 && (
                  <div style={{ marginTop: 12 }}>
                    <div style={{ fontWeight: 600, fontSize: 12, color: "#8b949e", marginBottom: 6 }}>阶层与境界划分</div>
                    <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 8 }}>
                      {ps.tier_system.map((tier, tIdx) => (
                        <div
                          key={`tier-${tIdx}`}
                          style={{
                            backgroundColor: "#0d1117",
                            border: "1px solid #30363d",
                            borderRadius: 6,
                            padding: "8px 10px",
                          }}
                        >
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
                            <span style={{ fontWeight: 600, color: "#d2a8ff", fontSize: 12 }}>{tier.tier_name}</span>
                            {tier.cost_or_limits && (
                              <span style={{ fontSize: 11, color: "#f85149" }}>限制: {tier.cost_or_limits}</span>
                            )}
                          </div>
                          <div style={{ fontSize: 12, color: "#8b949e", lineHeight: 1.4 }}>{tier.description}</div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* 4. 关键物理物品 (Key Items - Responsive Grid) */}
      <div style={CARD}>
        <div style={SECTION}>
          <span>📦 关键物品与遗物清单 ({keyItems.length})</span>
          <span style={{ fontSize: 11, color: "#8b949e", fontWeight: "normal" }}>
            关键线索物证、特殊道具与机制载体
          </span>
        </div>

        {keyItems.length === 0 ? (
          <div style={{ ...MUTED, fontStyle: "italic", padding: "6px 8px" }}>暂无关键物品建档</div>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))", gap: 12 }}>
            {keyItems.map((item, idx) => (
              <div key={item.item_id || `item-${idx}`} style={ITEM_CARD}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
                  <span style={{ fontWeight: 600, color: "#ffa657", fontSize: 13 }}>
                    {item.name}
                  </span>
                  {item.item_type && <Badge tone="warn">{item.item_type}</Badge>}
                </div>
                <FieldRow label="外观特质" value={item.physical_appearance} />
                <FieldRow label="异常细节" value={item.abnormal_detail} />
                <FieldRow label="固有属性" value={item.inherent_properties} />
                <FieldRow label="叙事功能" value={item.narrative_value} />
                <FieldRow label="来源" value={item.origin} />
                <FieldRow label="使用条件" value={item.usage_conditions} />
                <FieldRow label="限制与代价" value={item.limitations} />
                {item.linked_system_id && (
                  <div style={{ ...MUTED, marginTop: 4 }}>关联机制: {item.linked_system_id}</div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
        </>
      )}

      {/* Tab 4: 🏰 核心势力 */}
      {showTab("factions") && (
        <div style={CARD}>
          <div style={SECTION}>
            <span>🏰 核心势力 ({factions.length})</span>
            <span style={{ fontSize: 11, color: "#8b949e", fontWeight: "normal" }}>阵营宗旨与地缘格局</span>
          </div>
          {factions.length === 0 ? (
            <div style={{ ...MUTED, fontStyle: "italic", padding: "6px 8px" }}>开篇无外部势力</div>
          ) : (
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))", gap: 12 }}>
              {factions.map((f, idx) => (
                <div key={f.faction_id || `fac-${idx}`} style={ITEM_CARD}>
                  <div style={{ fontWeight: 600, color: "#7ee787", marginBottom: 4 }}>{f.name}</div>
                  <FieldRow label="性质" value={f.nature} />
                  <FieldRow label="核心诉求" value={f.purpose} />
                  <FieldRow label="宗旨" value={f.doctrine} />
                  <FieldRow label="叙事功能" value={f.narrative_value} />
                  <FieldRow label="常用手段" value={f.methods} />
                  <FieldRow label="组织短板" value={f.limitations} />
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Tab 2: 👤 人物与关系（核心人物档案 + 人物关系网络） */}
      {showTab("characters") && (
        <>
          {/* 6. 核心人物档案 (Character Profiles - Responsive Grid) */}
      <div style={CARD}>
        <div style={SECTION}>
          <span>👤 核心人物档案 ({characters.length})</span>
          <span style={{ fontSize: 11, color: "#8b949e", fontWeight: "normal" }}>
            开篇关键出场人物身份、性格特质与口吻风格
          </span>
        </div>

        {characters.length === 0 ? (
          <div style={{ ...MUTED, fontStyle: "italic", padding: "6px 8px" }}>尚未建立角色档案</div>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(360px, 1fr))", gap: 14 }}>
            {characters.map((c, idx) => (
              <div key={c.character_id || `char-${idx}`} style={{ ...ITEM_CARD, padding: "14px 16px" }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10, borderBottom: "1px solid #21262d", paddingBottom: 6 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <span style={{ fontWeight: 600, fontSize: 15, color: "#f0f6fc" }}>
                      {c.name}
                    </span>
                    <Badge tone={roleTierMeta(c.role_tier).tone}>
                      {roleTierMeta(c.role_tier).label}
                    </Badge>
                    {c.gender && (
                      <span style={{ fontSize: 11, color: "#8b949e", backgroundColor: "#21262d", padding: "1px 6px", borderRadius: 4 }}>
                        {c.gender}
                      </span>
                    )}
                    {c.age && (
                      <span style={{ fontSize: 11, color: "#8b949e", backgroundColor: "#21262d", padding: "1px 6px", borderRadius: 4 }}>
                        {c.age}
                      </span>
                    )}
                  </div>
                  {c.stable_traits && c.stable_traits.length > 0 && (
                    <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
                      {c.stable_traits.map((trait, tIdx) => (
                        <span
                          key={`trait-${tIdx}`}
                          style={{
                            fontSize: 11,
                            backgroundColor: "#21262d",
                            border: "1px solid #30363d",
                            borderRadius: 4,
                            padding: "1px 6px",
                            color: "#c9d1d9",
                          }}
                        >
                          {text(trait)}
                        </span>
                      ))}
                    </div>
                  )}
                </div>

                {projectId ? (
                  <>
                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10, marginBottom: 10 }}>
                      <EditableFieldCard
                        projectId={projectId}
                        docType="bible"
                        fieldPath={`characters.${c.character_id}.gender`}
                        label="性别"
                        value={c.gender ?? ""}
                        sourceType={fieldSources[`characters.${c.character_id}.gender`]}
                        isConfirmedDoc={isConfirmed}
                        workingVersion={workingVersion}
                        onUpdated={onRefreshEnvelope}
                        style={{ marginBottom: 0 }}
                      />
                      <EditableFieldCard
                        projectId={projectId}
                        docType="bible"
                        fieldPath={`characters.${c.character_id}.age`}
                        label="年龄"
                        value={c.age ?? ""}
                        sourceType={fieldSources[`characters.${c.character_id}.age`]}
                        isConfirmedDoc={isConfirmed}
                        workingVersion={workingVersion}
                        onUpdated={onRefreshEnvelope}
                        style={{ marginBottom: 0 }}
                      />
                    </div>

                    <EditableFieldCard
                      projectId={projectId}
                      docType="bible"
                      fieldPath={`characters.${c.character_id}.core_contrast`}
                      label="性格反差 / 记忆点"
                      value={c.core_contrast ?? ""}
                      sourceType={fieldSources[`characters.${c.character_id}.core_contrast`]}
                      isConfirmedDoc={isConfirmed}
                      workingVersion={workingVersion}
                      onUpdated={onRefreshEnvelope}
                      style={{ marginBottom: 10 }}
                    />

                    <EditableFieldCard
                      projectId={projectId}
                      docType="bible"
                      fieldPath={`characters.${c.character_id}.narrative_value`}
                      label="叙事功能"
                      value={c.narrative_value ?? ""}
                      sourceType={fieldSources[`characters.${c.character_id}.narrative_value`]}
                      isConfirmedDoc={isConfirmed}
                      workingVersion={workingVersion}
                      onUpdated={onRefreshEnvelope}
                      style={{ marginBottom: 10 }}
                    />

                    {!skeleton && (
                      <EditableFieldCard
                        projectId={projectId}
                        docType="bible"
                        fieldPath={`characters.${c.character_id}.appearance`}
                        label="外貌特征与视觉锚点"
                        value={c.appearance ?? ""}
                        sourceType={fieldSources[`characters.${c.character_id}.appearance`]}
                        isConfirmedDoc={isConfirmed}
                        workingVersion={workingVersion}
                        multiline
                        rows={2}
                        onUpdated={onRefreshEnvelope}
                        style={{ marginBottom: 10 }}
                      />
                    )}

                    <EditableFieldCard
                      projectId={projectId}
                      docType="bible"
                      fieldPath={`characters.${c.character_id}.public_identity`}
                      label="社会身份"
                      value={c.public_identity || c.identity || ""}
                      sourceType={fieldSources[`characters.${c.character_id}.public_identity`]}
                      isConfirmedDoc={isConfirmed}
                      workingVersion={workingVersion}
                      onUpdated={onRefreshEnvelope}
                      style={{ marginBottom: 10 }}
                    />

                    <EditableFieldCard
                      projectId={projectId}
                      docType="bible"
                      fieldPath={`characters.${c.character_id}.baseline_goal`}
                      label="初始核心目标"
                      value={c.baseline_goal ?? ""}
                      sourceType={fieldSources[`characters.${c.character_id}.baseline_goal`]}
                      isConfirmedDoc={isConfirmed}
                      workingVersion={workingVersion}
                      onUpdated={onRefreshEnvelope}
                      style={{ marginBottom: 10 }}
                    />

                    {!skeleton && (
                      <EditableFieldCard
                        projectId={projectId}
                        docType="bible"
                        fieldPath={`characters.${c.character_id}.initial_abilities_or_skills`}
                        label="初始技能与专长"
                        value={
                          Array.isArray(c.initial_abilities_or_skills)
                            ? c.initial_abilities_or_skills.join("、")
                            : (c.initial_abilities_or_skills ?? "")
                        }
                        sourceType={fieldSources[`characters.${c.character_id}.initial_abilities_or_skills`]}
                        isConfirmedDoc={isConfirmed}
                        workingVersion={workingVersion}
                        onUpdated={onRefreshEnvelope}
                        style={{ marginBottom: 10 }}
                      />
                    )}

                    {skeleton ? (
                      <DeferredNote
                        items={["外貌特征", "初始技能", "性格特质", "语言口吻"]}
                        style={{ marginBottom: 0 }}
                      />
                    ) : (
                      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
                        <EditableFieldCard
                          projectId={projectId}
                          docType="bible"
                          fieldPath={`characters.${c.character_id}.personality`}
                          label="性格特质"
                          value={c.personality ?? ""}
                          sourceType={fieldSources[`characters.${c.character_id}.personality`]}
                          isConfirmedDoc={isConfirmed}
                          workingVersion={workingVersion}
                          multiline
                          rows={2}
                          onUpdated={onRefreshEnvelope}
                          style={{ marginBottom: 0, height: "100%" }}
                        />
                        <EditableFieldCard
                          projectId={projectId}
                          docType="bible"
                          fieldPath={`characters.${c.character_id}.speech_style`}
                          label="语言口吻"
                          value={c.speech_style ?? ""}
                          sourceType={fieldSources[`characters.${c.character_id}.speech_style`]}
                          isConfirmedDoc={isConfirmed}
                          workingVersion={workingVersion}
                          onUpdated={onRefreshEnvelope}
                          style={{ marginBottom: 0, height: "100%" }}
                        />
                      </div>
                    )}
                  </>
                ) : (
                  <>
                    <div style={{ display: "flex", gap: 16, marginBottom: 4 }}>
                      {c.gender && <FieldRow label="性别" value={c.gender} style={{ marginTop: 0 }} />}
                      {c.age && <FieldRow label="年龄" value={c.age} style={{ marginTop: 0 }} />}
                    </div>
                    {c.appearance && <FieldRow label="外貌与视觉锚点" value={c.appearance} />}
                    <FieldRow label="社会身份" value={c.public_identity || c.identity} />
                    <FieldRow label="初始目标" value={c.baseline_goal} />
                    <FieldRow
                      label="初始专长"
                      value={
                        Array.isArray(c.initial_abilities_or_skills)
                          ? c.initial_abilities_or_skills.join("、")
                          : c.initial_abilities_or_skills
                      }
                    />
                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10, marginTop: 4 }}>
                      <FieldRow label="性格特质" value={c.personality} />
                      <FieldRow label="语言口吻" value={c.speech_style} />
                    </div>
                  </>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* 7. 人物关系网络 (Relationships - Responsive Grid) */}
      <div style={CARD}>
        <div style={SECTION}>
          <span>🔗 人物关系网络 ({relationships.length})</span>
          <span style={{ fontSize: 11, color: "#8b949e", fontWeight: "normal" }}>
            双向互动动力、情感羁绊与化学反应
          </span>
        </div>

        {relationships.length === 0 ? (
          <div style={{ ...MUTED, fontStyle: "italic", padding: "6px 8px" }}>暂无明确关系</div>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))", gap: 12 }}>
            {relationships.map((rel, idx) => {
              const namesFromIds =
                Array.isArray(rel.character_ids) && rel.character_ids.length > 0
                  ? rel.character_ids.map((id) => getCharName(id)).filter(Boolean)
                  : [getCharName(rel.party_a_id), getCharName(rel.party_b_id)].filter(Boolean);
              const partyNames = namesFromIds.length > 0 ? namesFromIds.join(" ⇄ ") : "未知人物";

              return (
                <div key={`rel-${idx}`} style={ITEM_CARD}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8, borderBottom: "1px solid #21262d", paddingBottom: 4 }}>
                    <span style={{ fontWeight: 600, color: "#58a6ff", fontSize: 13 }}>
                      {partyNames}
                    </span>
                    <Badge tone="accent">
                      {text(rel.relation_label || rel.relationship || "盟友")}
                    </Badge>
                  </div>

                  {skeleton ? (
                    <DeferredNote items={["情感基石", "相处化学反应"]} />
                  ) : projectId ? (
                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
                      <EditableFieldCard
                        projectId={projectId}
                        docType="bible"
                        fieldPath={`relationships.${rel.relationship_id || `rel_${idx + 1}`}.emotional_foundation`}
                        label="情感基石"
                        value={rel.emotional_foundation || rel.emotional_basis || ""}
                        sourceType={fieldSources[`relationships.${rel.relationship_id || `rel_${idx + 1}`}.emotional_foundation`]}
                        isConfirmedDoc={isConfirmed}
                        workingVersion={workingVersion}
                        onUpdated={onRefreshEnvelope}
                        style={{ marginBottom: 0, height: "100%" }}
                      />
                      <EditableFieldCard
                        projectId={projectId}
                        docType="bible"
                        fieldPath={`relationships.${rel.relationship_id || `rel_${idx + 1}`}.interaction_chemistry`}
                        label="相处化学反应"
                        value={rel.interaction_chemistry ?? ""}
                        sourceType={fieldSources[`relationships.${rel.relationship_id || `rel_${idx + 1}`}.interaction_chemistry`]}
                        isConfirmedDoc={isConfirmed}
                        workingVersion={workingVersion}
                        onUpdated={onRefreshEnvelope}
                        style={{ marginBottom: 0, height: "100%" }}
                      />
                    </div>
                  ) : (
                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
                      <FieldRow label="情感基石" value={rel.emotional_foundation || rel.emotional_basis} />
                      <FieldRow label="相处化学反应" value={rel.interaction_chemistry} />
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
        </>
      )}

      {/* Tab 5: 🔮 谜题与基线（核心谜题 + 常识基线 + 未决设定） */}
      {showTab("mysteries") && (
        <>
          {/* 8. 核心谜题与真相保护 (Mysteries - Responsive Grid) */}
      <div style={CARD}>
        <div style={SECTION}>
          <span>🕵️ 核心谜题与真相保护 ({mysteries.length})</span>
          <span style={{ fontSize: 11, color: "#8b949e", fontWeight: "normal" }}>
            牵引剧情探索的核心秘密与阶段性真相揭露
          </span>
        </div>

        {mysteries.length === 0 ? (
          <div style={{ ...MUTED, fontStyle: "italic", padding: "6px 8px" }}>暂无悬疑谜题</div>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))", gap: 12 }}>
            {mysteries.map((m, idx) => (
              <div key={m.mystery_id || `mys-${idx}`} style={ITEM_CARD}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
                  <span style={{ fontWeight: 600, color: "#f0f6fc", fontSize: 13 }}>
                    {m.title || `谜题 ${idx + 1}`}
                  </span>
                  <div style={{ display: "flex", gap: 6 }}>
                    <Badge tone="warn">阶段: {m.reveal_stage || "mid"}</Badge>
                    {m.truth_summary ? (
                      <Badge tone="bad">已泄露谜底</Badge>
                    ) : (
                      <Badge tone="good">真相保护中</Badge>
                    )}
                  </div>
                </div>
                <FieldRow label="疑问简述" value={m.question} />
                {m.truth_summary && (
                  <FieldRow label="谜底摘要" value={m.truth_summary} style={{ marginTop: 4 }} />
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* 9 & 10. 常识基线与未决事项 (2 Columns) */}
      {(viewMode === "tabs" || commonKnowledge.length > 0 || unresolved.length > 0) && (
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 14 }}>
          {/* 常识基线 */}
          <div style={CARD}>
            <div style={SECTION}>
              <span>📖 故事开局常识基线 ({commonKnowledge.length})</span>
              <span style={{ fontSize: 11, color: "#8b949e", fontWeight: "normal" }}>开局即已知的事实</span>
            </div>
            {commonKnowledge.length === 0 ? (
              <div style={{ ...MUTED, fontStyle: "italic", padding: "6px 8px" }}>暂无开局常识</div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                {commonKnowledge.map((k, idx) => (
                  <div
                    key={`ck-${idx}`}
                    style={{
                      backgroundColor: "#161b22",
                      border: "1px solid #21262d",
                      borderRadius: 4,
                      padding: "6px 10px",
                      fontSize: 12,
                      color: "#c9d1d9",
                      lineHeight: 1.5,
                    }}
                  >
                    • {text(k)}
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* 未决事项 */}
          <div style={CARD}>
            <div style={SECTION}>
              <span>📌 未决设定与后续扩写 ({unresolved.length})</span>
              <span style={{ fontSize: 11, color: "#8b949e", fontWeight: "normal" }}>预留待明确的设定条目</span>
            </div>
            {unresolved.length === 0 ? (
              <div style={{ ...MUTED, fontStyle: "italic", padding: "6px 8px" }}>全部设定均已确立</div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                {unresolved.map((item, idx) => (
                  <div
                    key={`unres-${idx}`}
                    style={{
                      backgroundColor: "#161b22",
                      border: "1px solid #21262d",
                      borderRadius: 4,
                      padding: "6px 10px",
                      fontSize: 12,
                      color: "#c9d1d9",
                      lineHeight: 1.5,
                      display: "flex",
                      flexDirection: "column",
                      gap: 2,
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      <Badge tone={item.importance === "high" ? "warn" : "neutral"}>
                        {item.importance === "high" ? "核心" : "次要"}
                      </Badge>
                      <strong style={{ color: "#f0f6fc" }}>
                        [{item.domain || "world"}] {item.item || item.field}
                      </strong>
                    </div>
                    {item.reason && (
                      <div style={{ color: "#8b949e", fontSize: 11, paddingLeft: 2 }}>
                        原因: {item.reason}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
        </>
      )}
    </div>
  );
};
