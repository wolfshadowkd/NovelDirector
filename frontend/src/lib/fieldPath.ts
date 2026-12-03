/**
 * 字段路径的可读化。
 *
 * 审计结果和修复明细里的 field_path 是机器可读的（如 `core_payoffs[1]`、
 * `protagonist_core.stakes`），对作者不友好。这里把路径映射成与页面中字段显示
 * 名称一致的中文标签，并能解析出该字段的实际内容（用于 tooltip）。
 *
 * 通用的两种模式：
 *   - `module[N].subfield`  数组索引路径，如 `core_payoffs[1]`、`characters[0].appearance`
 *   - `a.b.c`               嵌套路径，如 `protagonist_core.stakes`
 */

/** Kernel 字段路径 → 中文标签。 */
const KERNEL_LABELS: Record<string, string> = {
  story_identity: "作品身份与题材调性",
  "story_identity.title": "小说书名",
  "story_identity.primary_genre": "主要题材",
  "story_identity.secondary_genres": "辅助题材 / 复合元素",
  "story_identity.narrative_mechanisms": "特殊叙事机制",
  "story_identity.narrative_tone": "叙事风格与情感基调",
  story_premise: "一句话故事核心前提",
  central_conflict: "核心对抗双方与矛盾焦点",
  dramatic_question: "全书核心悬念问句",
  "protagonist_core.role": "主角身份定位",
  "protagonist_core.primary_goal": "主角核心行动目标",
  "protagonist_core.core_motivation": "主角深层动机",
  "protagonist_core.stakes": "失去 / 失败的核心代价",
  "narrative_engine.core_mechanism": "基础机制",
  "narrative_engine.progression_mechanism": "推进机制",
  "narrative_engine.escalation_mechanism": "升级机制",
  "reader_promise.core_experience": "主导阅读体验",
  "reader_promise.emotional_experience": "情绪体验与情感基调",
  core_payoffs: "核心戏剧回报模式列表",
  resolution_direction: "核心矛盾破局与解决方向",
  ending_direction: "全书结局走向与终局情感落点",
  "creative_boundaries.must_preserve": "必须保留",
  "creative_boundaries.must_avoid": "必须避免",
  open_questions: "关键未知问题列表",
};

/** Bible 模块名 → 中文标签。 */
const BIBLE_MODULE_LABELS: Record<string, string> = {
  worlds: "世界",
  rules: "规则",
  power_systems: "力量体系",
  characters: "人物",
  relationships: "关系",
  factions: "势力",
  locations: "地点",
  items: "道具",
  mysteries: "谜题",
};

/** Bible 字段名 → 中文标签。 */
const BIBLE_FIELD_LABELS: Record<string, string> = {
  name: "名称",
  gender: "性别",
  age: "年龄",
  appearance: "外貌",
  personality: "性格",
  background: "过往经历",
  stable_traits: "稳定特质",
  initial_abilities_or_skills: "初始技能",
  voice_profile: "声线指纹",
  public_identity: "社会身份",
  core_contrast: "性格反差",
  baseline_goal: "初始核心目标",
  narrative_value: "叙事功能",
  emotional_foundation: "情感基础",
  interaction_chemistry: "互动化学反应",
  doctrine: "行事准则",
  social_status: "声望地位",
  structure: "内部结构",
  methods: "行动方法",
  limitations: "客观局限",
  terrain_and_climate: "地形与气候",
  sensory_detail: "感官细节",
  stable_features: "稳定特征",
  access_conditions: "可进入条件",
  connected_location_ids: "连接地点",
  physical_appearance: "外观",
  abnormal_detail: "异常细节",
  origin: "来源",
  usage_conditions: "使用条件",
  hard_rules: "边界",
  limitations_and_costs: "代价",
  benefits_or_uses: "收益/爽点",
  core_mechanic: "核心机制",
  power_source: "力量来源",
  progression_description: "升级描述",
  tier_system: "等级体系",
  truth_summary: "谜底",
  reveal_plan: "揭示路径",
  must_hide_until_reveal: "禁透清单",
  strategic_value: "战略价值",
  inherent_properties: "固有属性",
  summary: "摘要",
  era: "时代",
  environment: "环境",
  civilization: "文明",
  spatial_structure: "空间结构",
  conditions: "条件",
  effects: "效果",
  exceptions: "例外",
  related_rule_ids: "关联规则",
};

/**
 * 把字段路径格式化成可读的中文标签。
 *
 * @param fieldPath 原始字段路径，如 `core_payoffs[1]`、`protagonist_core.stakes`
 * @param data 文档数据（用于解析数组索引对应的 payoff_id / name 等）
 * @returns 可读标签，如「回报P2」「失去 / 失败的核心代价」
 */
export function formatFieldPath(fieldPath: string, data?: unknown): string {
  if (!fieldPath) return "（未标注字段）";

  // Kernel 数组索引路径：open_questions[N] → 未知问题「q1」
  const openQuestionMatch = fieldPath.match(/^open_questions\[(\d+)\](?:\.(.+))?$/);
  if (openQuestionMatch) {
    const index = parseInt(openQuestionMatch[1], 10);
    const subField = openQuestionMatch[2];
    const questions = extractModuleItems(data, "open_questions");
    const q = questions?.[index] as { question_id?: string; question?: string } | undefined;
    const qId = q?.question_id || `q${index + 1}`;
    const base = `未知问题「${qId}」`;
    if (subField) {
      const subLabel = KERNEL_LABELS[`open_questions.${subField}`] || BIBLE_FIELD_LABELS[subField] || subField;
      return `${base}（${subLabel}）`;
    }
    return base;
  }

  // 数组索引路径：module[N] 或 module[N].subfield
  const arrayMatch = fieldPath.match(/^(\w+)\[(\d+)\](?:\.(.+))?$/);
  if (arrayMatch) {
    const [, module, indexStr, subField] = arrayMatch;
    const index = parseInt(indexStr, 10);
    const items = extractModuleItems(data, module);
    const item = items?.[index];

    if (module === "core_payoffs") {
      const payoffId = (item as { payoff_id?: string } | undefined)?.payoff_id || `p${index + 1}`;
      const base = `回报P${payoffId.replace(/^p/i, "")}`;
      if (subField) {
        const subLabel = KERNEL_LABELS[`core_payoffs.${subField}`] || BIBLE_FIELD_LABELS[subField] || subField;
        return `${base}（${subLabel}）`;
      }
      return base;
    }

    const moduleLabel = BIBLE_MODULE_LABELS[module] || module;
    const itemName = getItemName(item, module, index);
    if (subField) {
      const subLabel = BIBLE_FIELD_LABELS[subField] || subField;
      return `${moduleLabel}「${itemName}」${subLabel}`;
    }
    return `${moduleLabel}「${itemName}」`;
  }

  // Kernel 数组索引路径：story_identity.narrative_mechanisms[N] 等
  const identityArrayMatch = fieldPath.match(/^story_identity\.(secondary_genres|narrative_mechanisms|narrative_tone)\[(\d+)\]$/);
  if (identityArrayMatch) {
    const [, field, indexStr] = identityArrayMatch;
    const index = parseInt(indexStr, 10);
    const items = extractStoryIdentityArray(data, field);
    const item = items?.[index];
    const fieldLabel = KERNEL_LABELS[`story_identity.${field}`] || field;
    return `${fieldLabel}「${item || `项${index + 1}`}」`;
  }

  // Kernel 数组索引路径：creative_boundaries.must_preserve[N] 等
  const boundaryArrayMatch = fieldPath.match(/^creative_boundaries\.(must_preserve|must_avoid)\[(\d+)\]$/);
  if (boundaryArrayMatch) {
    const [, field, indexStr] = boundaryArrayMatch;
    const index = parseInt(indexStr, 10);
    const items = extractBoundaryArray(data, field);
    const item = items?.[index];
    const fieldLabel = KERNEL_LABELS[`creative_boundaries.${field}`] || field;
    return `${fieldLabel}「${item || `项${index + 1}`}」`;
  }

  // Kernel 已知字段路径
  if (KERNEL_LABELS[fieldPath]) {
    return KERNEL_LABELS[fieldPath];
  }

  // 兜底：取最后一段，转为中文标签
  const parts = fieldPath.split(".");
  const last = parts[parts.length - 1];
  if (BIBLE_FIELD_LABELS[last]) {
    return BIBLE_FIELD_LABELS[last];
  }
  return fieldPath;
}

/**
 * 获取字段路径对应的实际内容（用于 tooltip）。
 *
 * @param fieldPath 原始字段路径
 * @param data 文档数据
 * @returns 可读内容，如 payoff 文本、外貌文本；无法解析时返回空字符串
 */
export function getFieldContent(fieldPath: string, data?: unknown): string {
  if (!fieldPath || !data) return "";

  // open_questions[N] → 返回 question 文本
  const openQuestionContent = fieldPath.match(/^open_questions\[(\d+)\](?:\.(.+))?$/);
  if (openQuestionContent) {
    const index = parseInt(openQuestionContent[1], 10);
    const subField = openQuestionContent[2];
    const questions = extractModuleItems(data, "open_questions");
    const q = questions?.[index] as Record<string, unknown> | undefined;
    if (!q) return "";
    if (subField) {
      return formatValue(q[subField]);
    }
    return String(q.question || "");
  }

  // 数组索引路径
  const arrayMatch = fieldPath.match(/^(\w+)\[(\d+)\](?:\.(.+))?$/);
  if (arrayMatch) {
    const [, module, indexStr, subField] = arrayMatch;
    const index = parseInt(indexStr, 10);
    const items = extractModuleItems(data, module);
    const item = items?.[index];
    if (!item) return "";
    if (subField) {
      const value = (item as Record<string, unknown>)[subField];
      return formatValue(value);
    }
    // 无子字段：返回实体的核心内容
    return getItemContent(item, module);
  }

  // story_identity.narrative_mechanisms[N] → 返回该项文本
  const identityContent = fieldPath.match(/^story_identity\.(secondary_genres|narrative_mechanisms|narrative_tone)\[(\d+)\]$/);
  if (identityContent) {
    const [, field, indexStr] = identityContent;
    const index = parseInt(indexStr, 10);
    const items = extractStoryIdentityArray(data, field);
    return String(items?.[index] || "");
  }

  // creative_boundaries.must_preserve[N] → 返回该项文本
  const boundaryContent = fieldPath.match(/^creative_boundaries\.(must_preserve|must_avoid)\[(\d+)\]$/);
  if (boundaryContent) {
    const [, field, indexStr] = boundaryContent;
    const index = parseInt(indexStr, 10);
    const items = extractBoundaryArray(data, field);
    return String(items?.[index] || "");
  }

  // 嵌套路径：a.b.c
  const parts = fieldPath.split(".");
  let current: unknown = data;
  for (const part of parts) {
    if (current === null || current === undefined) return "";
    if (typeof current !== "object") return "";
    current = (current as Record<string, unknown>)[part];
  }
  return formatValue(current);
}

function extractStoryIdentityArray(data: unknown, field: string): unknown[] | null {
  if (!data || typeof data !== "object") return null;
  const d = data as Record<string, unknown>;
  const identity = d.story_identity as Record<string, unknown> | undefined;
  if (!identity) return null;
  const items = identity[field];
  if (Array.isArray(items)) return items;
  return null;
}

function extractBoundaryArray(data: unknown, field: string): unknown[] | null {
  if (!data || typeof data !== "object") return null;
  const d = data as Record<string, unknown>;
  const boundaries = d.creative_boundaries as Record<string, unknown> | undefined;
  if (!boundaries) return null;
  const items = boundaries[field];
  if (Array.isArray(items)) return items;
  return null;
}

function extractModuleItems(data: unknown, module: string): unknown[] | null {
  if (!data || typeof data !== "object") return null;
  const d = data as Record<string, unknown>;
  // core_payoffs 可能在顶层或在 reader_promise 里
  if (module === "core_payoffs") {
    const payoffs = d.core_payoffs ?? (d.reader_promise as Record<string, unknown> | undefined)?.core_payoffs;
    if (Array.isArray(payoffs)) return payoffs;
    return null;
  }
  const items = d[module];
  if (Array.isArray(items)) return items;
  return null;
}

function getItemName(item: unknown, module: string, index: number): string {
  if (!item || typeof item !== "object") return `${module}${index + 1}`;
  const d = item as Record<string, unknown>;
  const name = d.name || d.title || d.mystery_id || d.payoff_id || d.rule_id || d.system_id || d.world_id || d.faction_id || d.location_id || d.item_id || d.character_id || d.relationship_id;
  return String(name || `${module}${index + 1}`);
}

function getItemContent(item: unknown, module: string): string {
  if (!item || typeof item !== "object") return "";
  const d = item as Record<string, unknown>;
  // payoff: 返回 payoff 文本
  if (module === "core_payoffs") {
    return String(d.payoff || "");
  }
  // characters: 返回 appearance 或 public_identity
  if (module === "characters") {
    return String(d.appearance || d.public_identity || d.core_contrast || "");
  }
  // items: 返回 physical_appearance
  if (module === "items") {
    return String(d.physical_appearance || d.inherent_properties || "");
  }
  // locations: 返回 strategic_value
  if (module === "locations") {
    return String(d.strategic_value || d.terrain_and_climate || "");
  }
  // power_systems: 返回 core_mechanic 或 hard_rules
  if (module === "power_systems") {
    return String(d.core_mechanic || d.power_source || "");
  }
  // mysteries: 返回 truth_summary
  if (module === "mysteries") {
    return String(d.truth_summary || d.question || "");
  }
  // factions: 返回 doctrine 或 purpose
  if (module === "factions") {
    return String(d.doctrine || d.purpose || "");
  }
  // rules: 返回 statement
  if (module === "rules") {
    return String(d.statement || "");
  }
  // worlds: 返回 summary
  if (module === "worlds") {
    return String(d.summary || "");
  }
  // relationships: 返回 emotional_foundation
  if (module === "relationships") {
    return String(d.emotional_foundation || "");
  }
  // 兜底：取第一个字符串字段
  for (const value of Object.values(d)) {
    if (typeof value === "string" && value.trim()) return value;
  }
  return "";
}


function formatValue(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  if (Array.isArray(value)) {
    return value.map((v) => formatValue(v)).filter(Boolean).join("；");
  }
  if (typeof value === "object") {
    // 取第一个字符串字段
    for (const v of Object.values(value as Record<string, unknown>)) {
      const s = formatValue(v);
      if (s) return s;
    }
  }
  return "";
}
