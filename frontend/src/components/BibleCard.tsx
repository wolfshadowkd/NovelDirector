import React, { useState } from "react";
import type { NovelBibleV0, RoleTier } from "../types";
import {
  Badge,
  BODY_TEXT as BODY,
  FieldRow as ReadOnlyField,
  MUTED_TEXT as MUTED,
  PANEL_STYLE,
  ITEM_STYLE,
  SectionHead,
} from "./ui";
import { EditableFieldCard } from "./EditableFieldCard";

/** 共享版式基元：故事圣经是全站第一个换过来的页面，其余页面复用同一套。 */
const PANEL = PANEL_STYLE;
const ITEM = ITEM_STYLE;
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

/**
 * 生命周期阶段的可见标记。
 *
 * 为什么 `active` 也要标：作者改不了看不见的东西。只标 inactive 时，页面上
 * 「没有徽标」既可能是 active，也可能是字段根本没写进来——两者分不开。统一标出
 * 之后，「已登台」与「未登台 · 后备」一眼可分，作者才知道这个库分两层。
 */
function StageBadge({ stage }: { stage?: string | null }) {
  if (stage === "inactive") return <Badge tone="warn">未登台 · 后备</Badge>;
  return <Badge tone="good">已登台</Badge>;
}

function text(val: any): string {
  if (val === null || val === undefined) return "";
  if (typeof val === "string") return val;
  if (typeof val === "object" && "value" in val) return text(val.value);
  if (Array.isArray(val)) return val.map(text).filter(Boolean).join("、");
  return String(val);
}

/* ------------------------------------------------------------------ 枚举中文名
   v3 的枚举字段落库是英文标识（`fictional` / `supernatural` / `late`）。
   直接摆到界面上等于让作者读 schema。这里只做「看得懂」这一件事，
   值本身是只读的——枚举字段不给自由文本编辑，写错一个字母就会被读库时的
   `_coerce_enums` 静默兜底成第一档，作者以为自己改成功了。 */

const WORLD_TYPE_LABEL: Record<string, string> = {
  realistic: "现实",
  fictional: "虚构",
  alternate_history: "架空历史",
  multiverse: "多重宇宙",
  other: "其他",
};

const RULE_DOMAIN_LABEL: Record<string, string> = {
  physical: "物理",
  social: "社会",
  biological: "生物",
  supernatural: "超自然",
  technological: "科技",
  economic: "经济",
  other: "其他",
};

const RULE_SCOPE_LABEL: Record<string, string> = {
  universal: "全域",
  regional: "区域",
  faction_specific: "势力专属",
};

const POWER_CATEGORY_LABEL: Record<string, string> = {
  supernatural: "超自然",
  tech: "科技",
  cultivation: "修真",
  martial: "武学",
  none: "无",
  power_progression: "力量进阶",
  special_ability: "特殊能力",
  goldfinger_system: "金手指系统",
  social_hierarchy: "社会层级",
  other: "其他",
};

const ITEM_TYPE_LABEL: Record<string, string> = {
  weapon: "武器",
  tool: "工具",
  relic: "遗物",
  artifact: "人造奇物",
  ordinary: "普通物",
  goldfinger_carrier: "金手指载体",
  key_artifact: "关键奇物",
  clue_item: "线索物证",
  resource: "资源",
  other: "其他",
};

const REVEAL_STAGE_LABEL: Record<string, string> = {
  early: "早期",
  mid: "中期",
  late: "后期",
  climax: "高潮",
  finale: "结局",
};

const ANCHOR_LABEL: Record<string, string> = {
  core: "核心",
  recurring: "反复出场",
  background: "背景",
};

const IMPORTANCE_LABEL: Record<string, string> = {
  high: "核心",
  medium: "次要",
  low: "次要",
};

const enumLabel = (map: Record<string, string>, value?: string | null): string =>
  (value && map[value]) || text(value);

/**
 * 骨架阶段还没生成的字段，合并成**每个分区一行**说明。
 *
 * 原来每张人物卡、每条关系、每个体系各挂一个虚线框，一屏能出现十几个——
 * 信息量只有一句「第 5 步会补」，却把真正的设定挤得很散。
 * 现在这一行会把**所有**待补字段逐个点名，避免「折叠」变成「看不见」。
 */
const DeferredLine: React.FC<{ items: string[]; style?: React.CSSProperties }> = ({
  items,
  style,
}) => (
  <div
    style={{
      fontSize: 11,
      color: "var(--muted)",
      lineHeight: 1.6,
      padding: "4px 8px",
      borderLeft: "2px solid var(--line)",
      marginTop: 6,
      ...style,
    }}
  >
    ⏳ 待「圣经扩写」补全：{items.join(" · ")}
  </div>
);

/**
 * 子结构块。`voice_profile` / `background` / `civilization` / `structure` 这些
 * 嵌套对象如果不分组，二十来行字段会摊成一坨，看不出哪几行是同一个概念的。
 */
const SubBlock: React.FC<{
  icon?: string;
  title: string;
  hint?: string;
  children: React.ReactNode;
}> = ({ icon, title, hint, children }) => (
  <div style={{ marginTop: 10, paddingTop: 8, borderTop: "1px dashed var(--line-soft)" }}>
    <div
      style={{
        display: "flex",
        alignItems: "baseline",
        gap: 6,
        flexWrap: "wrap",
        marginBottom: 2,
      }}
    >
      <span style={{ fontSize: 12, fontWeight: 600, color: "var(--text-soft)" }}>
        {icon ? `${icon} ` : ""}
        {title}
      </span>
      {hint && <span style={{ fontSize: 11, color: "var(--muted)" }}>{hint}</span>}
    </div>
    {children}
  </div>
);

/**
 * 标识与交叉引用。
 *
 * `character_id` / `base_location_id` / `related_rule_ids` 这类字段作者不该天天看，
 * 但「页面上到底有没有」是另一回事——它们决定了改一条规则之后谁会跟着失效。
 * 压成一行等宽小字放卡片底部：看得见、不抢视线、也不用给它们留编辑入口。
 */
const RefLine: React.FC<{ items: Array<[string, any]> }> = ({ items }) => {
  const shown = items.filter(([, value]) => {
    if (value === null || value === undefined) return false;
    if (Array.isArray(value)) return value.length > 0;
    return text(value).trim() !== "";
  });
  if (shown.length === 0) return null;
  return (
    <div
      style={{
        marginTop: 8,
        paddingTop: 6,
        borderTop: "1px solid var(--line-soft)",
        display: "flex",
        flexWrap: "wrap",
        gap: "2px 12px",
        fontSize: 10.5,
        color: "var(--muted)",
        fontFamily: "var(--mono)",
        lineHeight: 1.6,
      }}
    >
      {shown.map(([label, value]) => (
        <span key={label}>
          <span style={{ opacity: 0.7 }}>{label}</span>
          <span style={{ marginLeft: 4, color: "var(--text-soft)" }}>
            {Array.isArray(value) ? value.map(text).join(" / ") : text(value)}
          </span>
        </span>
      ))}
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
  /**
   * `skeleton` = 只生成了骨架，扩写期字段还没写。
   * 默认 `full`：字段一律照常渲染（回看、终审、其他调用方行为不变）。
   */
  phase?: "skeleton" | "full";
  /** 模块扩写进度等状态条，挂在概览卡内部，避免另起一块挤在正文下方。 */
  statusExtra?: React.ReactNode;
}> = ({
  bible,
  projectId,
  fieldSources = {},
  workingVersion = 1,
  isConfirmedDoc,
  onRefreshEnvelope,
  phase = "full",
  statusExtra,
}) => {
  const b = bible || {};
  const skeleton = phase === "skeleton";
  const full = !skeleton;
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

  /** 规则在旧形状里可能挂在 `world.world_rules`，也可能挂在顶层。 */
  const rulesBase = world.world_rules ? "world.world_rules" : "world_rules";
  /** `era` 兼容老数据的一句字符串，取不到对象就当没有。 */
  const era = world.era && typeof world.era === "object" ? world.era : null;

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

  const hasWorldBase = Boolean(
    world.name ||
      world.core_premise ||
      world.background ||
      world.setting ||
      world.summary ||
      world.macro_environment ||
      world.world_state_premise,
  );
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
      countLabel:
        unresolved.length > 0
          ? `${mysteries.length}谜·${unresolved.length}未决`
          : `${mysteries.length}谜·${commonKnowledge.length}常`,
      hasAlert: hasMysteryLeak || highUnresolvedCount > 0 || unresolved.length > 0,
      alertTone: hasMysteryLeak ? "danger" : "warn",
    },
  ];

  const showTab = (id: BibleTabId) => viewMode === "all" || activeTab === id;

  const canEdit = Boolean(projectId);

  /** 一个字段：能编辑时是可点击修改的紧凑行，不能编辑时是同样版式的只读行。 */
  const showField = (
    fieldPath: string,
    label: string,
    value: any,
    opts: {
      multiline?: boolean;
      rows?: number;
      span?: boolean;
      /** 只展示不给编辑入口（枚举、派生字段）。 */
      readOnly?: boolean;
    } = {},
  ) => {
    const style = opts.span ? { gridColumn: "1 / -1" as const } : undefined;
    if (!canEdit || opts.readOnly) {
      return <ReadOnlyField key={fieldPath} label={label} value={value} style={style} />;
    }
    return (
      <EditableFieldCard
        key={fieldPath}
        projectId={projectId}
        docType="bible"
        fieldPath={fieldPath}
        label={label}
        value={value}
        sourceType={fieldSources[fieldPath]}
        isConfirmedDoc={isConfirmed}
        workingVersion={workingVersion}
        multiline={opts.multiline}
        rows={opts.rows}
        onUpdated={onRefreshEnvelope}
        variant="inline"
        style={style}
      />
    );
  };

  const grid = (children: React.ReactNode, columns = "1fr 1fr") => (
    <div style={{ display: "grid", gridTemplateColumns: columns, gap: 2 }}>{children}</div>
  );

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      {/* 概览：阶段 / 规模 / 视图切换 / 分区导航 / 模块进度 */}
      <div
        style={{
          ...PANEL,
          padding: "12px 14px",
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
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 8,
              flexWrap: "wrap",
              fontSize: 12,
              color: "var(--muted)",
            }}
          >
            {/* 骨架阶段按「模块完整度」算必然偏低（常识基线、关系网这些本来就是扩写才写），
                摆一个 4/10 只会让人以为坏了。这里换成阶段说明。 */}
            {skeleton ? (
              <span style={{ color: "var(--accent)" }}>🦴 骨架阶段 · 细节待「圣经扩写」补全</span>
            ) : (
              <span>
                模块完整度 <strong style={{ color: "var(--text)" }}>{filledModules}/10</strong>
              </span>
            )}
            <span style={{ color: "var(--line)" }}>|</span>
            <span>{characters.length} 位人物</span>
            <span>{worldRules.length} 条法则</span>
            {unresolved.length > 0 && (
              <span style={{ color: highUnresolvedCount > 0 ? "var(--warn)" : "var(--muted)" }}>
                {unresolved.length} 条未决设定
              </span>
            )}
            {hasMysteryLeak && (
              <span style={{ color: "var(--bad)", fontWeight: 600 }}>存在谜底泄露风险</span>
            )}
          </div>

          <button
            type="button"
            className="ghost"
            onClick={() => setViewMode((m) => (m === "tabs" ? "all" : "tabs"))}
            style={{ fontSize: 12, padding: "3px 10px" }}
          >
            {viewMode === "tabs" ? "📜 平铺全文" : "📑 分页视图"}
          </button>
        </div>

        {viewMode === "tabs" && (
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
            {tabs.map((tab) => {
              const isActive = activeTab === tab.id;
              const dotColor = tab.alertTone === "danger" ? "var(--bad)" : "var(--warn)";
              return (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setActiveTab(tab.id)}
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 6,
                    padding: "5px 10px",
                    borderRadius: 6,
                    border: `1px solid ${isActive ? "rgba(201, 169, 107, 0.5)" : "var(--line-soft)"}`,
                    backgroundColor: isActive ? "var(--accent-soft)" : "transparent",
                    color: tab.muted && !isActive ? "var(--muted)" : "var(--text)",
                    fontSize: 13,
                    fontWeight: isActive ? 600 : 400,
                    cursor: "pointer",
                    position: "relative",
                    opacity: tab.muted && !isActive ? 0.55 : 1,
                    transition: "background 0.15s ease, border-color 0.15s ease",
                  }}
                >
                  <span>{tab.icon}</span>
                  <span>{tab.label}</span>
                  <span style={{ fontSize: 11, color: "var(--muted)", fontFamily: "var(--mono)" }}>
                    {tab.countLabel}
                  </span>
                  {tab.hasAlert && (
                    <span
                      title={
                        tab.alertTone === "danger" ? "存在需处理的警告" : "存在待完善或未决事项"
                      }
                      style={{
                        width: 6,
                        height: 6,
                        borderRadius: "50%",
                        backgroundColor: dotColor,
                        display: "inline-block",
                      }}
                    />
                  )}
                </button>
              );
            })}
          </div>
        )}

        {statusExtra}
      </div>

      {/* Tab 1: 🌍 世界与法则 */}
      {showTab("world") && (
        <>
          <div style={PANEL}>
            <SectionHead
              icon="🌍"
              title="世界基础与宏观环境"
              hint={skeleton ? "世界前提与核心法则" : "时代背景、文明形态与空间格局"}
              editable
            />
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 2 }}>
              {showField("world.name", "世界名称", world.name ?? "")}
              {showField("world.world_type", "世界类型", enumLabel(WORLD_TYPE_LABEL, world.world_type), {
                readOnly: true,
              })}
              {showField("world.core_premise", "核心前提", world.core_premise ?? "", {
                multiline: true,
                rows: 3,
                span: true,
              })}
              {showField(
                "world.background",
                "世界背景（历史成因）",
                world.background ?? "",
                { multiline: true, rows: 4, span: true },
              )}
              {showField(
                "world.setting",
                "当前世界表象（地理与社会）",
                world.setting ?? "",
                { multiline: true, rows: 4, span: true },
              )}
              {showField(
                "world.summary",
                "一句话推介",
                world.summary ?? "",
                { multiline: true, rows: 2, span: true },
              )}
              {full && showField("world.era.name", "时代名称", era?.name ?? "")}
              {full &&
                showField(
                  "world.era.description",
                  "时代与科技等级",
                  era?.description || world.era_and_tech_level || "",
                  { multiline: true, rows: 3 },
                )}
              {full &&
                showField(
                  "world.environment.description",
                  "宏观环境与社会局势",
                  world.environment?.description || world.macro_environment || "",
                  { multiline: true, rows: 3, span: true },
                )}
              {full &&
                showField(
                  "world.environment.key_features",
                  "环境关键特征",
                  world.environment?.key_features ?? [],
                  { multiline: true, rows: 3, span: true },
                )}
              {full && (
                <SubBlock icon="🏛️" title="文明形态">
                  {grid(
                    <>
                      {showField(
                        "world.civilization.development_level",
                        "文明发展程度",
                        world.civilization?.development_level ?? "",
                        { multiline: true, rows: 2 },
                      )}
                      {showField(
                        "world.civilization.social_structure",
                        "社会结构",
                        world.civilization?.social_structure ?? "",
                        { multiline: true, rows: 2 },
                      )}
                      {showField(
                        "world.civilization.institutions",
                        "制度与机构",
                        world.civilization?.institutions ?? [],
                        { multiline: true, rows: 3, span: true },
                      )}
                    </>,
                  )}
                </SubBlock>
              )}
              {full && (
                <SubBlock icon="🗺️" title="空间格局">
                  {grid(
                    <>
                      {showField(
                        "world.spatial_structure.description",
                        "空间格局描述",
                        world.spatial_structure?.description ?? "",
                        { multiline: true, rows: 2 },
                      )}
                      {showField(
                        "world.spatial_structure.regions",
                        "地理分区",
                        world.spatial_structure?.regions ?? [],
                        { multiline: true, rows: 2 },
                      )}
                    </>,
                  )}
                </SubBlock>
              )}
              {full && (
                <div style={{ padding: "5px 8px", minWidth: 0, gridColumn: "1 / -1" }}>
                  <div style={{ fontSize: 11, color: "var(--muted)", marginBottom: 2 }}>
                    危机成因与生存环境
                  </div>
                  {world.apocalypse?.cause || world.apocalypse?.survival_environment ? (
                    <>
                      {world.apocalypse?.cause && (
                        <ReadOnlyField
                          label="末世成因"
                          value={world.apocalypse.cause}
                          lock
                          style={{ padding: 0 }}
                        />
                      )}
                      {world.apocalypse?.survival_environment && (
                        <ReadOnlyField
                          label="生存环境"
                          value={world.apocalypse.survival_environment}
                          lock
                          style={{ padding: 0 }}
                        />
                      )}
                    </>
                  ) : (
                    <div style={{ ...MUTED, fontStyle: "italic" }}>常规世界观，无宏观毁灭性危机</div>
                  )}
                </div>
              )}
            </div>
            {skeleton && (
              <DeferredLine
                items={[
                  "时代与科技等级",
                  "宏观环境与社会局势",
                  "环境关键特征",
                  "文明形态（发展程度 / 社会结构 / 制度与机构）",
                  "空间格局（描述 / 地理分区）",
                ]}
              />
            )}
            <RefLine
              items={[
                ["world_id", world.world_id],
              ]}
            />
          </div>

          <div style={PANEL}>
            <SectionHead
              icon="📏"
              title="客观世界物理与运转法则"
              count={worldRules.length}
              hint="不可篡改的底层法则、生效条件与硬性约束"
              editable
            />
            {skeleton && (
              <DeferredLine
                items={["生效条件", "生效后发生什么", "已确定的例外", "关联规则"]}
                style={{ marginTop: 0, marginBottom: 8 }}
              />
            )}
            {worldRules.length === 0 ? (
              <div style={{ ...MUTED, fontStyle: "italic" }}>暂无独立规则记录</div>
            ) : (
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))",
                  gap: 10,
                }}
              >
                {worldRules.map((rule, idx) => {
                  const rid = text(rule.rule_id) || `rule_${idx + 1}`;
                  const base = `${rulesBase}.${rid}`;
                  return (
                    <div key={rule.rule_id || `rule-${idx}`} style={ITEM}>
                      <div
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          gap: 8,
                          flexWrap: "wrap",
                          marginBottom: 4,
                          paddingBottom: 6,
                          borderBottom: "1px solid var(--line-soft)",
                        }}
                      >
                        <span style={{ fontWeight: 600, color: "var(--text)", fontSize: 13 }}>
                          {text(rule.name) || `规则 ${idx + 1}`}
                        </span>
                        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                          {rule.domain && (
                            <Badge tone="neutral">{enumLabel(RULE_DOMAIN_LABEL, rule.domain)}</Badge>
                          )}
                          {rule.scope && (
                            <Badge tone="accent">
                              范围: {enumLabel(RULE_SCOPE_LABEL, rule.scope)}
                            </Badge>
                          )}
                        </div>
                      </div>
                      {showField(
                        `${base}.description`,
                        "规则陈述",
                        text(rule.description) || text(rule.rule),
                        { multiline: true, rows: 3, span: true },
                      )}
                      {full &&
                        showField(`${base}.conditions`, "生效条件", rule.conditions ?? [], {
                          multiline: true,
                          rows: 2,
                          span: true,
                        })}
                      {full &&
                        showField(`${base}.effects`, "生效后发生什么", rule.effects ?? [], {
                          multiline: true,
                          rows: 2,
                          span: true,
                        })}
                      {full &&
                        showField(`${base}.exceptions`, "已确定的例外", rule.exceptions ?? [], {
                          multiline: true,
                          rows: 2,
                          span: true,
                        })}
                      {rule.absolute_limits && (
                        <div
                          style={{
                            marginTop: 6,
                            padding: "4px 8px",
                            backgroundColor: "var(--bad-soft)",
                            borderLeft: "2px solid var(--bad)",
                            borderRadius: 4,
                          }}
                        >
                          {showField(
                            `${base}.absolute_limits`,
                            "硬约束（绝对做不到）",
                            text(rule.absolute_limits),
                            { multiline: true, rows: 3, span: true },
                          )}
                        </div>
                      )}
                      <RefLine
                        items={[
                          ["rule_id", rule.rule_id],
                          ["related_rule_ids", rule.related_rule_ids],
                        ]}
                      />
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          <div style={PANEL}>
            <SectionHead
              icon="🗺️"
              title="核心地标"
              count={locations.length}
              hint="地形气候、感官锚点与战略舞台"
              editable
            />
            {skeleton && (
              <DeferredLine
                items={["地形气候", "感官锚点", "稳定特征", "通行条件"]}
                style={{ marginTop: 0, marginBottom: 8 }}
              />
            )}
            {locations.length === 0 ? (
              <div style={{ ...MUTED, fontStyle: "italic" }}>暂无重要地标</div>
            ) : (
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))",
                  gap: 10,
                }}
              >
                {locations.map((loc, idx) => {
                  const lid = text(loc.location_id) || `loc_${idx + 1}`;
                  const base = `locations.${lid}`;
                  return (
                    <div key={loc.location_id || `loc-${idx}`} style={ITEM}>
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 8,
                          flexWrap: "wrap",
                          marginBottom: 4,
                          paddingBottom: 6,
                          borderBottom: "1px solid var(--line-soft)",
                        }}
                      >
                        <span style={{ fontWeight: 600, color: "var(--text)", fontSize: 13 }}>
                          {loc.name}
                        </span>
                        <StageBadge stage={loc.stage} />
                        {loc.location_type && <Badge tone="neutral">{loc.location_type}</Badge>}
                      </div>
                      {showField(`${base}.location_type`, "地标类型", loc.location_type ?? "")}
                      {/* `features` 在 v3 里恒为空（正本是 `stable_features`），
                          老项目迁移过来的数据可能只有它，非空时才补一行。 */}
                      {loc.features && (
                        <ReadOnlyField label="地标特征（旧字段）" value={loc.features} lock />
                      )}
                      {showField(`${base}.strategic_value`, "战略价值", loc.strategic_value ?? "")}
                      {full &&
                        showField(
                          `${base}.terrain_and_climate`,
                          "地形气候",
                          loc.terrain_and_climate ?? "",
                          { multiline: true, rows: 2, span: true },
                        )}
                      {full &&
                        showField(`${base}.sensory_detail`, "感官锚点", loc.sensory_detail ?? "", {
                          multiline: true,
                          rows: 2,
                          span: true,
                        })}
                      {full &&
                        showField(`${base}.stable_features`, "稳定特征", loc.stable_features ?? [], {
                          multiline: true,
                          rows: 2,
                          span: true,
                        })}
                      {full &&
                        showField(
                          `${base}.access_conditions`,
                          "通行条件",
                          loc.access_conditions ?? [],
                          { multiline: true, rows: 2, span: true },
                        )}
                      <RefLine
                        items={[
                          ["location_id", loc.location_id],
                          ["connected_location_ids", loc.connected_location_ids],
                          ["related_rule_ids", loc.related_rule_ids],
                        ]}
                      />
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </>
      )}

      {/* Tab 2: 👤 人物与关系 */}
      {showTab("characters") && (
        <>
          <div style={PANEL}>
            <SectionHead
              icon="👤"
              title="核心人物档案"
              count={characters.length}
              hint={skeleton ? "身份、目标与记忆点" : "身份、性格特质与声线指纹"}
              editable
            />
            {skeleton && (
              <DeferredLine
                items={[
                  "外貌特征",
                  "初始技能",
                  "性格特质",
                  "稳定特质",
                  "过往经历（出身 / 关键履历）",
                  "声线指纹（口吻 / 句式 / 用词 / 情绪 / 对话习惯 / 口头禅 / 区分度）",
                ]}
                style={{ marginTop: 0, marginBottom: 8 }}
              />
            )}
            {characters.length === 0 ? (
              <div style={{ ...MUTED, fontStyle: "italic" }}>尚未建立角色档案</div>
            ) : (
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(auto-fit, minmax(400px, 1fr))",
                  gap: 12,
                }}
              >
                {characters.map((c, idx) => {
                  const cid = text(c.character_id || `char-${idx + 1}`);
                  const base = `characters.${cid}`;
                  const voice = c.voice_profile || null;
                  const bg = c.background || null;
                  return (
                    <div key={c.character_id || `char-${idx}`} style={ITEM}>
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 8,
                          flexWrap: "wrap",
                          paddingBottom: 8,
                          borderBottom: "1px solid var(--line-soft)",
                        }}
                      >
                        {/* 名字曾经被挤成一列竖排的单字：加 nowrap 之后换行由 flex-wrap 决定。 */}
                        <span
                          style={{
                            fontWeight: 600,
                            fontSize: 15,
                            color: "var(--text)",
                            whiteSpace: "nowrap",
                          }}
                        >
                          {c.name}
                        </span>
                        <Badge tone={roleTierMeta(c.role_tier).tone}>
                          {roleTierMeta(c.role_tier).label}
                        </Badge>
                        {/* 后备设定与已登台人物必须一眼分开：两者档案完整度不同，
                            作者若以为他也演过戏，就会在正文里找不到人。 */}
                        <StageBadge stage={c.stage} />
                        {c.gender && <Badge tone="neutral">{c.gender}</Badge>}
                        {c.age && <Badge tone="neutral">{c.age}</Badge>}
                        {c.narrative_anchor && (
                          <Badge tone="neutral">
                            锚点: {enumLabel(ANCHOR_LABEL, c.narrative_anchor)}
                          </Badge>
                        )}
                      </div>

                      <div style={{ marginTop: 6 }}>
                        {grid(
                          <>
                            {showField(`${base}.gender`, "性别", c.gender ?? "")}
                            {showField(`${base}.age`, "年龄", c.age ?? "")}
                            {showField(
                              `${base}.public_identity`,
                              "社会身份",
                              c.public_identity || c.identity || "",
                            )}
                            {showField(
                              `${base}.baseline_goal`,
                              "初始核心目标",
                              c.baseline_goal ?? "",
                            )}
                            {showField(
                              `${base}.core_contrast`,
                              "性格反差 / 记忆点",
                              c.core_contrast ?? "",
                              { span: true },
                            )}
                            {showField(`${base}.narrative_value`, "叙事功能", c.narrative_value ?? "", {
                              span: true,
                            })}
                            {full &&
                              showField(
                                `${base}.appearance`,
                                "外貌特征与视觉锚点",
                                c.appearance ?? "",
                                { multiline: true, rows: 3, span: true },
                              )}
                            {full &&
                              showField(`${base}.personality`, "性格特质", c.personality ?? "", {
                                multiline: true,
                                rows: 3,
                                span: true,
                              })}
                            {full &&
                              showField(
                                `${base}.initial_abilities_or_skills`,
                                "初始技能与专长",
                                c.initial_abilities_or_skills ?? [],
                                { multiline: true, rows: 3, span: true },
                              )}
                            {full &&
                              showField(`${base}.stable_traits`, "稳定特质", c.stable_traits ?? [], {
                                multiline: true,
                                rows: 3,
                                span: true,
                              })}
                          </>,
                        )}
                      </div>

                      {full && (
                        <SubBlock icon="📜" title="过往经历">
                          {grid(
                            <>
                              {showField(
                                `${base}.background.origin`,
                                "出身与来历",
                                bg?.origin ?? "",
                                { multiline: true, rows: 2, span: true },
                              )}
                              {showField(
                                `${base}.background.key_history`,
                                "关键履历",
                                bg?.key_history ?? [],
                                { multiline: true, rows: 3, span: true },
                              )}
                            </>,
                          )}
                        </SubBlock>
                      )}

                      {full && (
                        <SubBlock icon="🗣️" title="声线指纹" hint="决定这个角色「说话像不像自己」">
                          {grid(
                            <>
                              {showField(
                                `${base}.voice_profile.speech_style`,
                                "语言口吻",
                                voice?.speech_style ?? c.speech_style ?? "",
                              )}
                              {showField(
                                `${base}.voice_profile.sentence_pattern`,
                                "句式习惯",
                                voice?.sentence_pattern ?? "",
                              )}
                              {showField(
                                `${base}.voice_profile.vocabulary`,
                                "用词范围",
                                voice?.vocabulary ?? "",
                              )}
                              {showField(
                                `${base}.voice_profile.emotional_expression`,
                                "情绪表达",
                                voice?.emotional_expression ?? "",
                              )}
                              {showField(
                                `${base}.voice_profile.catchphrase`,
                                "口头禅",
                                voice?.catchphrase ?? "",
                              )}
                              {showField(
                                `${base}.voice_profile.dialogue_habits`,
                                "对话习惯",
                                voice?.dialogue_habits ?? [],
                                { multiline: true, rows: 2, span: true },
                              )}
                              {showField(
                                `${base}.voice_profile.voice_distinction`,
                                "与其他角色的区分度",
                                voice?.voice_distinction ?? "",
                                { multiline: true, rows: 3, span: true },
                              )}
                            </>,
                          )}
                        </SubBlock>
                      )}

                      <RefLine
                        items={[
                          ["character_id", c.character_id],
                          ["narrative_anchor", c.narrative_anchor],
                        ]}
                      />
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          <div style={PANEL}>
            <SectionHead
              icon="🔗"
              title="人物关系网络"
              count={relationships.length}
              hint="双向互动动力、情感羁绊与化学反应"
              editable
            />
            {skeleton && (
              <DeferredLine
                items={["情感基石", "相处化学反应"]}
                style={{ marginTop: 0, marginBottom: 8 }}
              />
            )}
            {relationships.length === 0 ? (
              <div style={{ ...MUTED, fontStyle: "italic" }}>暂无明确关系</div>
            ) : (
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))",
                  gap: 10,
                }}
              >
                {relationships.map((rel, idx) => {
                  const namesFromIds =
                    Array.isArray(rel.character_ids) && rel.character_ids.length > 0
                      ? rel.character_ids.map((id) => getCharName(id)).filter(Boolean)
                      : [getCharName(rel.party_a_id), getCharName(rel.party_b_id)].filter(Boolean);
                  const partyNames =
                    namesFromIds.length > 0 ? namesFromIds.join(" ⇄ ") : "未知人物";
                  const rid = rel.relationship_id || `rel_${idx + 1}`;
                  const base = `relationships.${rid}`;

                  return (
                    <div key={`rel-${idx}`} style={ITEM}>
                      <div
                        style={{
                          // 与核心势力同一种对齐：徽标紧跟名字，不左右分居两端。
                          // `space-between` 会把状态徽标推到最右边，中间拉出一条
                          // 空档，两个徽标（已登台 / 被执法者）看着像分属两栏。
                          display: "flex",
                          alignItems: "center",
                          gap: 8,
                          flexWrap: "wrap",
                          marginBottom: 4,
                          paddingBottom: 6,
                          borderBottom: "1px solid var(--line-soft)",
                        }}
                      >
                        <span style={{ fontWeight: 600, color: "var(--text)", fontSize: 13 }}>
                          {partyNames}
                        </span>
                        <StageBadge stage={rel.stage} />
                        {rel.relation_label && <Badge tone="accent">{rel.relation_label}</Badge>}
                      </div>
                      {showField(
                        `${base}.relation_label`,
                        "关系称谓",
                        text(rel.relation_label || rel.relationship || "盟友"),
                      )}
                      {full &&
                        showField(
                          `${base}.emotional_foundation`,
                          "情感基石",
                          rel.emotional_foundation || rel.emotional_basis || "",
                          { multiline: true, rows: 2 },
                        )}
                      {full &&
                        showField(
                          `${base}.interaction_chemistry`,
                          "相处化学反应",
                          rel.interaction_chemistry ?? "",
                          { multiline: true, rows: 2 },
                        )}
                      <RefLine
                        items={[
                          ["relationship_id", rel.relationship_id],
                          ["party_a_id", rel.party_a_id],
                          ["party_b_id", rel.party_b_id],
                        ]}
                      />
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </>
      )}

      {/* Tab 3: ⚡ 力量与物品 */}
      {showTab("power") && (
        <>
          <div style={PANEL}>
            <SectionHead
              icon="⚡"
              title="力量体系与超凡机制"
              count={powerSystems.length}
              hint="核心运转逻辑、可获得优势、代价边界与阶层划分"
              editable
            />
            {skeleton && (
              <DeferredLine
                items={["绝对边界", "力量来源", "进阶方式", "阶层划分"]}
                style={{ marginTop: 0, marginBottom: 8 }}
              />
            )}
            {powerSystems.length === 0 ? (
              <div style={{ ...MUTED, fontStyle: "italic" }}>
                非超凡/无修炼体系题材，能力体系留空
              </div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                {powerSystems.map((ps, idx) => {
                  const sid = text(ps.system_id) || `ps_${idx + 1}`;
                  const base = `power_systems.${sid}`;
                  const costList: string[] = ps.limitations_and_costs ?? [];
                  const extraHardRules: string[] = (ps.hard_rules ?? []).filter(
                    (rule: string) => !costList.includes(rule),
                  );
                  return (
                    <div key={ps.system_id || `ps-${idx}`} style={ITEM}>
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 8,
                          flexWrap: "wrap",
                          marginBottom: 6,
                          paddingBottom: 6,
                          borderBottom: "1px solid var(--line-soft)",
                        }}
                      >
                        <span style={{ fontWeight: 600, color: "var(--text)", fontSize: 14 }}>
                          {text(ps.name) || `体系 ${idx + 1}`}
                        </span>
                        {ps.category && (
                          <Badge tone="accent">
                            {enumLabel(POWER_CATEGORY_LABEL, ps.category)}
                          </Badge>
                        )}
                      </div>

                      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 2 }}>
                        {showField(
                          `${base}.core_mechanic`,
                          "核心运作机制",
                          ps.core_mechanic || ps.core_function || "",
                          { multiline: true, rows: 3, span: true },
                        )}
                        {showField(
                          `${base}.benefits_or_uses`,
                          "可获得优势 / 爽点抓手",
                          ps.benefits_or_uses ?? [],
                          { multiline: true, rows: 3, span: true },
                        )}
                        {full &&
                          showField(
                            `${base}.activation_and_rules`,
                            "力量来源 / 激活条件",
                            ps.activation_and_rules ?? "",
                            { multiline: true, rows: 2, span: true },
                          )}
                        {full &&
                          showField(
                            `${base}.progression_description`,
                            "进阶方式",
                            ps.progression_description ?? "",
                            { multiline: true, rows: 2, span: true },
                          )}
                        {showField(
                          `${base}.limitations_and_costs`,
                          "代价与限制",
                          costList,
                          { multiline: true, rows: 3, span: true },
                        )}
                        {full &&
                          showField(`${base}.hard_rules`, "绝对边界（永远做不到）", extraHardRules, {
                            multiline: true,
                            rows: 3,
                            span: true,
                          })}
                      </div>

                      {full && ps.tier_system && ps.tier_system.length > 0 && (
                        <SubBlock icon="🪜" title="阶层与境界划分">
                          <div
                            style={{
                              display: "grid",
                              gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))",
                              gap: 8,
                            }}
                          >
                            {ps.tier_system.map((tier, tIdx) => {
                              const tbase = `${base}.tier_system[${tIdx}]`;
                              return (
                                <div
                                  key={`tier-${tIdx}`}
                                  style={{
                                    backgroundColor: "var(--panel-2)",
                                    border: "1px solid var(--line-soft)",
                                    borderRadius: 6,
                                    padding: "8px 10px",
                                  }}
                                >
                                  <div
                                    style={{
                                      display: "flex",
                                      alignItems: "baseline",
                                      flexWrap: "wrap",
                                      gap: 6,
                                      marginBottom: 2,
                                    }}
                                  >
                                    <span
                                      style={{
                                        fontSize: 10.5,
                                        color: "var(--muted)",
                                        fontFamily: "var(--mono)",
                                      }}
                                    >
                                      L{tier.tier_level ?? tIdx + 1}
                                    </span>
                                    <span
                                      style={{
                                        fontWeight: 600,
                                        color: "var(--text)",
                                        fontSize: 12,
                                        whiteSpace: "nowrap",
                                      }}
                                    >
                                      {tier.tier_name}
                                    </span>
                                  </div>
                                  {showField(
                                    `${tbase}.requirements`,
                                    "晋级要求",
                                    tier.requirements ?? [],
                                    { multiline: true, rows: 2, span: true },
                                  )}
                                  {showField(
                                    `${tbase}.capabilities`,
                                    "该层能力",
                                    tier.capabilities ?? [],
                                    { multiline: true, rows: 2, span: true },
                                  )}
                                  {showField(
                                    `${tbase}.cost_or_limits`,
                                    "该层限制",
                                    tier.cost_or_limits ?? "",
                                    { multiline: true, rows: 2, span: true },
                                  )}
                                </div>
                              );
                            })}
                          </div>
                        </SubBlock>
                      )}

                      <RefLine
                        items={[
                          ["system_id", ps.system_id],
                          ["tiers_or_stages", ps.tiers_or_stages],
                          ["related_rule_ids", ps.related_rule_ids],
                        ]}
                      />
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          <div style={PANEL}>
            <SectionHead
              icon="📦"
              title="关键物品与遗物"
              count={keyItems.length}
              hint="关键线索物证、特殊道具与机制载体"
              editable
            />
            {skeleton && (
              <DeferredLine
                items={["外观特质", "异常细节", "来历与传说", "使用条件", "限制与代价"]}
                style={{ marginTop: 0, marginBottom: 8 }}
              />
            )}
            {keyItems.length === 0 ? (
              <div style={{ ...MUTED, fontStyle: "italic" }}>暂无关键物品建档</div>
            ) : (
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))",
                  gap: 10,
                }}
              >
                {keyItems.map((item, idx) => {
                  const iid = text(item.item_id) || `item_${idx + 1}`;
                  const base = `key_items.${iid}`;
                  return (
                    <div key={item.item_id || `item-${idx}`} style={ITEM}>
                      <div
                        style={{
                          // 同核心势力：左对齐连排，避免空间在名字与徽标之间被吃掉。
                          display: "flex",
                          alignItems: "center",
                          gap: 8,
                          flexWrap: "wrap",
                          marginBottom: 4,
                          paddingBottom: 6,
                          borderBottom: "1px solid var(--line-soft)",
                        }}
                      >
                        <span style={{ fontWeight: 600, color: "var(--text)", fontSize: 13 }}>
                          {item.name}
                        </span>
                        <StageBadge stage={item.stage} />
                        {item.item_type && (
                          <Badge tone="warn">{enumLabel(ITEM_TYPE_LABEL, item.item_type)}</Badge>
                        )}
                      </div>
                      {showField(`${base}.item_type`, "物品类型", item.item_type ?? "")}
                      {full &&
                        showField(
                          `${base}.physical_appearance`,
                          "外观特质",
                          item.physical_appearance,
                        )}
                      {full &&
                        showField(`${base}.abnormal_detail`, "异常细节", item.abnormal_detail)}
                      {showField(`${base}.inherent_properties`, "固有属性", item.inherent_properties)}
                      {showField(`${base}.narrative_value`, "叙事功能", item.narrative_value)}
                      {full &&
                        showField(
                          `${base}.origin`,
                          "来历与传说",
                          item.origin ?? item.origin_lore ?? "",
                          { multiline: true, rows: 2, span: true },
                        )}
                      {full &&
                        showField(
                          `${base}.usage_conditions`,
                          "使用条件",
                          item.usage_conditions ?? [],
                          { multiline: true, rows: 2, span: true },
                        )}
                      {full &&
                        showField(`${base}.limitations`, "限制与代价", item.limitations ?? [], {
                          multiline: true,
                          rows: 2,
                          span: true,
                        })}
                      <RefLine
                        items={[
                          ["item_id", item.item_id],
                          ["linked_system_id", item.linked_system_id],
                          ["related_rule_ids", item.related_rule_ids],
                        ]}
                      />
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </>
      )}

      {/* Tab 4: 🏰 核心势力 */}
      {showTab("factions") && (
        <div style={PANEL}>
          <SectionHead
            icon="🏰"
            title="核心势力"
            count={factions.length}
            hint="阵营宗旨、社会地位与组织结构"
            editable
          />
          {skeleton && (
            <DeferredLine
              items={[
                "社会地位",
                "宗旨与行事准则",
                "影响力范围",
                "常用手段",
                "组织短板",
                "组织结构（描述 / 职位 / 内部矛盾）",
              ]}
              style={{ marginTop: 0, marginBottom: 8 }}
            />
          )}
          {factions.length === 0 ? (
            <div style={{ ...MUTED, fontStyle: "italic" }}>开篇无外部势力</div>
          ) : (
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))",
                gap: 10,
              }}
            >
              {factions.map((f, idx) => {
                const fid = text(f.faction_id) || `fac_${idx + 1}`;
                const base = `factions.${fid}`;
                const structure = f.structure || null;
                return (
                  <div key={f.faction_id || `fac-${idx}`} style={ITEM}>
                    <div
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 8,
                        flexWrap: "wrap",
                        marginBottom: 4,
                        paddingBottom: 6,
                        borderBottom: "1px solid var(--line-soft)",
                      }}
                    >
                      <span style={{ fontWeight: 600, color: "var(--text)", fontSize: 13 }}>
                        {f.name}
                      </span>
                      {/* 势力分两层最需要显式标记：未登台的那条就是「影子上的位接口」，
                          它管着当前阻力，阻力倒下后才派出下一位。 */}
                      <StageBadge stage={f.stage} />
                      {f.faction_type && <Badge tone="neutral">{f.faction_type}</Badge>}
                    </div>
                    {showField(`${base}.faction_type`, "势力类型", f.faction_type ?? "")}
                    {/* `nature` 是旧形状字段，投影时等于 `doctrine or purpose`。
                        只在 doctrine 没填、它确实带着独立信息时才单独列一行，
                        否则就是同一段话摆两次。 */}
                    {f.nature && f.nature !== (f.doctrine ?? "") && (
                      <ReadOnlyField label="势力性质（旧字段）" value={f.nature} lock />
                    )}
                    {full &&
                      showField(`${base}.social_status`, "社会地位", f.social_status ?? "")}
                    {showField(`${base}.purpose`, "核心诉求", f.purpose ?? "", {
                      multiline: true,
                      rows: 2,
                      span: true,
                    })}
                    {full &&
                      showField(`${base}.doctrine`, "宗旨与行事准则", f.doctrine ?? "", {
                        multiline: true,
                        rows: 2,
                        span: true,
                      })}
                    {showField(`${base}.narrative_value`, "叙事功能", f.narrative_value ?? "", {
                      span: true,
                    })}
                    {full &&
                      showField(`${base}.influence_scope`, "影响力范围", f.influence_scope ?? "", {
                        span: true,
                      })}
                    {full &&
                      showField(`${base}.methods`, "常用手段", f.methods ?? [], {
                        multiline: true,
                        rows: 2,
                        span: true,
                      })}
                    {full &&
                      showField(`${base}.limitations`, "组织短板", f.limitations ?? [], {
                        multiline: true,
                        rows: 2,
                        span: true,
                      })}
                    {full && (
                      <SubBlock icon="🏛️" title="组织结构">
                        {grid(
                          <>
                            {showField(
                              `${base}.structure.description`,
                              "结构描述",
                              structure?.description ?? "",
                              { multiline: true, rows: 2, span: true },
                            )}
                            {showField(
                              `${base}.structure.positions`,
                              "职位与层级",
                              structure?.positions ?? [],
                              { multiline: true, rows: 2, span: true },
                            )}
                            {showField(
                              `${base}.structure.internal_conflicts`,
                              "内部矛盾",
                              structure?.internal_conflicts ?? [],
                              { multiline: true, rows: 2, span: true },
                            )}
                          </>,
                        )}
                      </SubBlock>
                    )}
                    <RefLine
                      items={[
                        ["faction_id", f.faction_id],
                        ["base_location_id", f.base_location_id],
                      ]}
                    />
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* Tab 5: 🔮 谜题与基线 */}
      {showTab("mysteries") && (
        <>
          <div style={PANEL}>
            <SectionHead
              icon="🕵️"
              title="核心谜题与真相保护"
              count={mysteries.length}
              hint="牵引剧情探索的核心秘密、揭示路径与禁透清单"
              editable
            />
            {skeleton && (
              <DeferredLine
                items={["揭示路径", "揭晓前禁透清单"]}
                style={{ marginTop: 0, marginBottom: 8 }}
              />
            )}
            {mysteries.length === 0 ? (
              <div style={{ ...MUTED, fontStyle: "italic" }}>暂无悬疑谜题</div>
            ) : (
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))",
                  gap: 10,
                }}
              >
                {mysteries.map((m, idx) => {
                  const mid = text(m.mystery_id) || `mys_${idx + 1}`;
                  const base = `mystery_registry.${mid}`;
                  return (
                    <div key={m.mystery_id || `mys-${idx}`} style={ITEM}>
                      <div
                        style={{
                          // 同核心势力：标题与状态徽标连排，不两头分居。
                          display: "flex",
                          alignItems: "center",
                          gap: 8,
                          flexWrap: "wrap",
                          marginBottom: 4,
                          paddingBottom: 6,
                          borderBottom: "1px solid var(--line-soft)",
                        }}
                      >
                        <span style={{ fontWeight: 600, color: "var(--text)", fontSize: 13 }}>
                          {m.title || `谜题 ${idx + 1}`}
                        </span>
                        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                          <StageBadge stage={m.stage} />
                          <Badge tone="neutral">
                            阶段: {enumLabel(REVEAL_STAGE_LABEL, m.reveal_stage || "mid")}
                          </Badge>
                          {m.truth_summary ? (
                            <Badge tone="bad">已泄露谜底</Badge>
                          ) : (
                            <Badge tone="good">真相保护中</Badge>
                          )}
                        </div>
                      </div>
                      {showField(`${base}.title`, "谜题标题", m.title ?? "")}
                      {showField(
                        `${base}.decision_deadline_chapter`,
                        "必须定稿的章节",
                        m.decision_deadline_chapter ?? "",
                      )}
                      {showField(`${base}.question`, "疑问简述", text(m.question), {
                        multiline: true,
                        rows: 2,
                        span: true,
                      })}
                      {showField(`${base}.truth_summary`, "谜底摘要", m.truth_summary ?? "", {
                        multiline: true,
                        rows: 2,
                        span: true,
                      })}
                      {full &&
                        showField(`${base}.reveal_plan`, "揭示路径（表象 → 机制 → 代价）", m.reveal_plan ?? [], {
                          multiline: true,
                          rows: 4,
                          span: true,
                        })}
                      {full &&
                        showField(
                          `${base}.must_hide_until_reveal`,
                          "揭晓前禁透清单",
                          m.must_hide_until_reveal ?? [],
                          { multiline: true, rows: 3, span: true },
                        )}
                      <RefLine items={[["mystery_id", m.mystery_id]]} />
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          <div
            style={{
              display: "grid",
              gridTemplateColumns: skeleton ? "1fr" : "1fr 1fr",
              gap: 12,
            }}
          >
            {full && (
              <div style={PANEL}>
                <SectionHead
                  icon="📖"
                  title="开局常识基线"
                  count={commonKnowledge.length}
                  hint="开局即已知的事实，一行一条"
                  editable
                />
                {commonKnowledge.length === 0 ? (
                  <div style={{ ...MUTED, fontStyle: "italic" }}>暂无开局常识</div>
                ) : (
                  <ul style={{ margin: 0, paddingLeft: 18, ...BODY, fontSize: 12 }}>
                    {commonKnowledge.map((k, idx) => (
                      <li key={`ck-${idx}`} style={{ marginBottom: 4 }}>
                        {text(k)}
                      </li>
                    ))}
                  </ul>
                )}
                <div style={{ marginTop: 4 }}>
                  {showField("common_knowledge_baseline", "整条基线（一行一条）", commonKnowledge, {
                    multiline: true,
                    rows: Math.min(Math.max(commonKnowledge.length + 1, 4), 10),
                    span: true,
                  })}
                </div>
              </div>
            )}

            <div style={PANEL}>
              <SectionHead
                icon="📌"
                title="未决设定与后续扩写"
                count={unresolved.length}
                hint="预留待明确的设定条目"
                editable
              />
              {unresolved.length === 0 ? (
                <div style={{ ...MUTED, fontStyle: "italic" }}>全部设定均已确立</div>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  {unresolved.map((item, idx) => (
                    <div
                      key={`unres-${idx}`}
                      style={{
                        backgroundColor: "var(--bg)",
                        border: "1px solid var(--line-soft)",
                        borderRadius: 6,
                        padding: "6px 10px",
                        display: "flex",
                        flexDirection: "column",
                        gap: 2,
                      }}
                    >
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 6,
                          flexWrap: "wrap",
                          paddingBottom: 4,
                          borderBottom: "1px solid var(--line-soft)",
                        }}
                      >
                        <Badge tone={item.importance === "high" ? "warn" : "neutral"}>
                          {enumLabel(IMPORTANCE_LABEL, item.importance)}
                        </Badge>
                        <span style={{ fontSize: 11, color: "var(--muted)" }}>
                          [{item.domain || "world"}]
                        </span>
                      </div>
                      {showField(
                        `unresolved_items[${idx}].item`,
                        "待定问题",
                        item.item || item.field,
                        { multiline: true, rows: 2, span: true },
                      )}
                      {showField(
                        `unresolved_items[${idx}].reason`,
                        "为什么先挂着",
                        item.reason ?? "",
                        { multiline: true, rows: 2, span: true },
                      )}
                      {showField(
                        `unresolved_items[${idx}].impact`,
                        "卡住什么",
                        item.impact ?? "",
                        { multiline: true, rows: 2, span: true },
                      )}
                      <RefLine
                        items={[
                          ["decision_id", item.decision_id],
                          ["related_entity_ids", item.related_entity_ids],
                        ]}
                      />
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
};
