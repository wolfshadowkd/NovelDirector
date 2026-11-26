import React from "react";
import type { NovelBibleV0 } from "../types";
import { Badge } from "./ui";
import { EditableFieldCard } from "./EditableFieldCard";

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

export const BibleCard: React.FC<{
  bible: NovelBibleV0;
  projectId?: string;
  fieldSources?: Record<string, "user_input" | "user_edited">;
  workingVersion?: number;
  isConfirmedDoc?: boolean;
  onRefreshEnvelope?: () => void;
}> = ({
  bible,
  projectId,
  fieldSources = {},
  workingVersion = 1,
  isConfirmedDoc,
  onRefreshEnvelope,
}) => {
  const b = bible || {};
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

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {/* 1. 世界基础与宏观环境 */}
      <div style={CARD}>
        <div style={SECTION}>
          <span>🌍 世界基础与宏观环境</span>
          <span style={{ fontSize: 11, color: "#8b949e", fontWeight: "normal" }}>
            时代背景、科技等级与宏观局势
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
            </>
          ) : (
            <>
              <div style={ITEM_CARD}>
                <div style={{ fontWeight: 600, fontSize: 12, color: "#8b949e", marginBottom: 4 }}>世界背景设定</div>
                <div style={BODY}>{world.background || world.setting || "（未设定）"}</div>
              </div>
              <div style={ITEM_CARD}>
                <div style={{ fontWeight: 600, fontSize: 12, color: "#8b949e", marginBottom: 4 }}>时代与科技等级</div>
                <div style={BODY}>{world.era_and_tech_level || "（未设定）"}</div>
              </div>
            </>
          )}
        </div>

        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12, marginTop: 12 }}>
          {projectId ? (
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
                    {ps.hard_rules && ps.hard_rules.length > 0 ? (
                      <ul style={{ margin: "4px 0 0 16px", padding: 0, ...BODY }}>
                        {ps.hard_rules.map((rule, rIdx) => (
                          <li key={`hr-${rIdx}`}>{rule}</li>
                        ))}
                      </ul>
                    ) : (
                      <div style={{ ...MUTED, fontStyle: "italic" }}>无特殊施展代价</div>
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
                <FieldRow label="固有属性" value={item.inherent_properties} />
                {item.linked_system_id && (
                  <div style={{ ...MUTED, marginTop: 4 }}>关联机制: {item.linked_system_id}</div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* 5. 核心势力与地理地标 (2 Columns) */}
      {(factions.length > 0 || locations.length > 0) && (
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 14 }}>
          {/* 势力 */}
          <div style={CARD}>
            <div style={SECTION}>
              <span>🏰 核心势力 ({factions.length})</span>
              <span style={{ fontSize: 11, color: "#8b949e", fontWeight: "normal" }}>阵营宗旨与地缘格局</span>
            </div>
            {factions.length === 0 ? (
              <div style={{ ...MUTED, fontStyle: "italic", padding: "6px 8px" }}>开篇无外部势力</div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                {factions.map((f, idx) => (
                  <div key={f.faction_id || `fac-${idx}`} style={ITEM_CARD}>
                    <div style={{ fontWeight: 600, color: "#7ee787", marginBottom: 4 }}>{f.name}</div>
                    <FieldRow label="性质" value={f.nature} />
                    <FieldRow label="宗旨" value={f.doctrine} />
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* 地标 */}
          <div style={CARD}>
            <div style={SECTION}>
              <span>🗺️ 核心地标 ({locations.length})</span>
              <span style={{ fontSize: 11, color: "#8b949e", fontWeight: "normal" }}>地形气候与战略舞台</span>
            </div>
            {locations.length === 0 ? (
              <div style={{ ...MUTED, fontStyle: "italic", padding: "6px 8px" }}>暂无重要地标</div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                {locations.map((loc, idx) => (
                  <div key={loc.location_id || `loc-${idx}`} style={ITEM_CARD}>
                    <div style={{ fontWeight: 600, color: "#79c0ff", marginBottom: 4 }}>{loc.name}</div>
                    <FieldRow label="地形气候" value={loc.terrain_and_climate} />
                    <FieldRow label="战略价值" value={loc.strategic_value} />
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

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
                    <Badge
                      tone={
                        c.role_tier === "protagonist"
                          ? "good"
                          : c.role_tier === "antagonist"
                          ? "bad"
                          : "neutral"
                      }
                    >
                      {c.role_tier === "protagonist"
                        ? "主角"
                        : c.role_tier === "primary_support"
                        ? "核心主角搭档"
                        : c.role_tier === "antagonist"
                        ? "主要对手"
                        : "重要配角"}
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
                        hint="男 | 女 | 其他"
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
                        hint="准确年龄或大约年龄，如24岁/30岁出头"
                        onUpdated={onRefreshEnvelope}
                        style={{ marginBottom: 0 }}
                      />
                    </div>

                    <EditableFieldCard
                      projectId={projectId}
                      docType="bible"
                      fieldPath={`characters.${c.character_id}.appearance`}
                      label="外貌特征与视觉锚点"
                      value={c.appearance ?? ""}
                      sourceType={fieldSources[`characters.${c.character_id}.appearance`]}
                      isConfirmedDoc={isConfirmed}
                      workingVersion={workingVersion}
                      hint="常规外貌，含1~2个视觉锚点让读者一眼记住"
                      multiline
                      rows={2}
                      onUpdated={onRefreshEnvelope}
                      style={{ marginBottom: 10 }}
                    />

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
                      hint="承接内核的核心动机与行动目标"
                      onUpdated={onRefreshEnvelope}
                      style={{ marginBottom: 10 }}
                    />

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
                      hint="角色开局已具备的具体特长或技能，多个以顿号或逗号隔开"
                      onUpdated={onRefreshEnvelope}
                      style={{ marginBottom: 10 }}
                    />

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

                  {projectId ? (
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
      {(commonKnowledge.length > 0 || unresolved.length > 0) && (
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
    </div>
  );
};
