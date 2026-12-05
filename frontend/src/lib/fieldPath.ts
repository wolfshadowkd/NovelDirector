/**
 * 字段路径的可读化。
 *
 * 审计结果和修复明细里的 field_path 是机器可读的（`core_payoffs[1]`、
 * `power_systems.sys_01.tier_system[3].tier_name`、`world.core_premise`），
 * 对作者不友好。这里把路径映射成与页面中字段显示名称一致的中文标签，
 * 并能解析出该字段的实际内容（用于 tooltip）。
 *
 * 路径有三种真实写法，必须都认：
 *   1. `module[N].subfield`        下标路径，如 `characters[0].appearance`
 *   2. `module.<业务ID>.subfield`   语义 ID 路径，如 `characters.char_protagonist.appearance`
 *      （审计提示词要求模型用这种；`_narrow` 收窄后也产出这种）
 *   3. `a.b.c`                     嵌套路径，如 `world.world_rules[0].description`
 *
 * **兜底不许返回整条原始路径**。早期版本在标签表 miss 时 `return fieldPath`，
 * 于是作者在警告区看到 `[world.setting]`、`[mystery_registry]` 这种键名——
 * 那不是「没翻译」，是把内部数据结构漏给了作者。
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

/**
 * Bible 容器名 → 中文标签。
 *
 * **必须同时收录单数与复数两种写法**：文档本身是单数（`world` / `key_items` /
 * `mystery_registry`），而审计模型常按旧版投影名（`worlds` / `items` /
 * `mysteries`）报路径。只收一种，另一种就会漏成原始键名。
 */
const CONTAINER_LABELS: Record<string, string> = {
  // ---- 当前文档形状 ----
  world: "世界",
  "world.world_rules": "世界运转法则",
  power_systems: "力量体系",
  factions: "势力",
  locations: "地点",
  key_items: "道具",
  characters: "人物",
  relationships: "人物关系",
  mystery_registry: "谜题",
  unresolved_items: "未决设定",
  common_knowledge_baseline: "开局常识基线",
  bible_version: "设定集版本",
  lifecycle_status: "文档状态",
  // ---- 旧版投影名（审计仍会这么报） ----
  worlds: "世界",
  rules: "世界运转法则",
  items: "道具",
  mysteries: "谜题",
};

/** Bible 字段名 → 中文标签。措辞与 `BibleCard` 里显示的一致。 */
const FIELD_LABELS: Record<string, string> = {
  // 世界
  background: "世界背景设定",
  setting: "世界背景设定",
  core_premise: "世界核心前提",
  era_and_tech_level: "时代与技术水平",
  macro_environment: "宏观环境",
  world_type: "世界类型",
  era: "时代",
  civilization: "文明",
  spatial_structure: "空间结构",
  world_rules: "世界运转法则",
  // 文明 / 空间结构 / 势力结构 / 人物背景的嵌套子字段
  development_level: "发展水平",
  social_structure: "社会结构",
  institutions: "主要机构",
  regions: "区域划分",
  positions: "内部职位",
  internal_conflicts: "内部矛盾",
  key_history: "关键经历",
  // 世界法则条目
  rule_id: "法则编号",
  statement: "规则陈述",
  scope: "适用范围",
  absolute_limits: "绝对边界",
  domain: "领域",
  conditions: "触发条件",
  effects: "效果",
  exceptions: "例外",
  related_rule_ids: "关联规则",
  description: "描述",
  // 力量体系
  system_id: "体系编号",
  category: "体系类别",
  core_mechanic: "核心机制",
  power_source: "力量来源",
  benefits_or_uses: "收益 / 爽点",
  limitations_and_costs: "代价与限制",
  tier_system: "等级体系",
  tiers_or_stages: "等级序列",
  hard_rules: "绝对边界",
  activation_and_rules: "触发与规则",
  progression_description: "升级描述",
  tier_level: "层级序号",
  tier_name: "层级名",
  requirements: "准入条件",
  capabilities: "层级能力",
  cost_or_limits: "层级代价",
  // 势力
  faction_id: "势力编号",
  nature: "势力性质",
  faction_type: "势力类型",
  doctrine: "行事准则",
  social_status: "声望地位",
  influence_scope: "影响范围",
  purpose: "存在目的",
  base_location_id: "据点",
  structure: "内部结构",
  methods: "行动方法",
  limitations: "客观局限",
  // 地点
  location_id: "地点编号",
  location_type: "地点类型",
  terrain_and_climate: "地形与气候",
  strategic_value: "战略价值",
  features: "场景特征",
  sensory_detail: "感官细节",
  stable_features: "稳定特征",
  access_conditions: "可进入条件",
  connected_location_ids: "连接地点",
  // 道具
  item_id: "道具编号",
  item_type: "道具类型",
  physical_appearance: "外观",
  abnormal_detail: "异常细节",
  inherent_properties: "固有属性",
  origin_lore: "来历",
  origin: "来源",
  usage_conditions: "使用条件",
  // 人物
  character_id: "人物编号",
  role: "身份定位",
  role_tier: "角色层级",
  gender: "性别",
  age: "年龄",
  appearance: "外貌特征与视觉锚点",
  public_identity: "社会身份",
  identity: "社会身份",
  personality: "性格特质",
  speech_style: "语言口吻",
  voice_profile: "声线指纹",
  // 声线指纹的子字段（审计经常单独点这几个）
  sentence_pattern: "句式习惯",
  vocabulary: "用词偏好",
  emotional_expression: "情绪表达方式",
  dialogue_habits: "说话习惯",
  catchphrase: "口头禅",
  voice_distinction: "声线区分点",
  stable_traits: "稳定特质",
  initial_abilities_or_skills: "初始技能与专长",
  baseline_goal: "初始核心目标",
  core_contrast: "性格反差 / 记忆点",
  narrative_value: "叙事功能",
  // 人物关系
  relationship_id: "关系编号",
  character_ids: "关联人物",
  party_a_id: "关系甲方",
  party_b_id: "关系乙方",
  relation_label: "关系标签",
  emotional_foundation: "情感基石",
  emotional_basis: "情感基石",
  interaction_chemistry: "相处化学反应",
  // 谜题
  mystery_id: "谜题编号",
  title: "标题",
  question: "核心疑问",
  truth_summary: "谜底",
  reveal_stage: "揭示阶段",
  decision_deadline_chapter: "决策截止章",
  reveal_plan: "揭示路径",
  must_hide_until_reveal: "禁透清单",
  // 未决设定
  item: "待决事项",
  field: "相关字段",
  importance: "重要度",
  reason: "原因",
  // 通用
  name: "名称",
  summary: "摘要",
  // Kernel 字段（跨文档复用）
  core_payoffs: "核心戏剧回报",
  open_questions: "未知问题",
  secondary_genres: "辅助题材",
  narrative_mechanisms: "特殊叙事机制",
  narrative_tone: "叙事风格与情感基调",
  must_preserve: "必须保留",
  must_avoid: "必须避免",
};

interface Segment {
  name: string;
  index: number | null;
}

const SEGMENT_RE = /^([A-Za-z0-9_]+)(?:\[(\d+)\])?$/;

function parseSegments(path: string): Segment[] {
  const out: Segment[] = [];
  for (const raw of path.split(".")) {
    const trimmed = raw.trim();
    if (!trimmed) continue;
    const match = trimmed.match(SEGMENT_RE);
    if (match) {
      out.push({
        name: match[1],
        index: match[2] ? parseInt(match[2], 10) : null,
      });
    } else {
      out.push({ name: trimmed, index: null });
    }
  }
  return out;
}

/** 数组里按业务 ID 找下标（`characters` 里找 `char_protagonist`）。 */
function entityIndexOf(items: unknown[], key: string): number {
  for (let i = 0; i < items.length; i += 1) {
    const item = items[i];
    if (!item || typeof item !== "object") continue;
    for (const [k, v] of Object.entries(item as Record<string, unknown>)) {
      if ((k === "id" || k.endsWith("_id")) && v === key) return i;
    }
  }
  return -1;
}

/**
 * 按路径取值。同时认 `[n]` 下标与业务 ID 两种写法——
 * `power_systems.sys_01.tier_system[3].tier_name` 和
 * `power_systems[0].tier_system[3].tier_name` 必须取到同一个值。
 */
function resolvePath(data: unknown, path: string): unknown {
  let current: unknown = data;
  for (const segment of parseSegments(path)) {
    if (current === null || current === undefined) return undefined;
    if (Array.isArray(current)) {
      const index = entityIndexOf(current, segment.name);
      if (index < 0) return undefined;
      current = current[index];
    } else if (typeof current === "object") {
      current = (current as Record<string, unknown>)[segment.name];
    } else {
      return undefined;
    }
    if (segment.index !== null) {
      if (!Array.isArray(current)) return undefined;
      current = current[segment.index];
    }
  }
  return current;
}

/** 数组里取一个能代表实体的名字（名称 → 标题 → 编号 → 兜底）。 */
function entityName(item: unknown, fallback: string): string {
  if (!item || typeof item !== "object") return fallback;
  const d = item as Record<string, unknown>;
  for (const key of [
    "name",
    "title",
    "relation_label",
    "item",
    "mystery_id",
    "payoff_id",
    "rule_id",
    "system_id",
    "world_id",
    "faction_id",
    "location_id",
    "item_id",
    "character_id",
    "relationship_id",
  ]) {
    const value = d[key];
    if (typeof value === "string" && value.trim()) {
      const text = value.trim();
      // 有些实体没有名字（`unresolved_items` 的 `item` 就是一整句话），
      // 整句塞进标签会把那一行撑爆。
      return text.length > 24 ? `${text.slice(0, 24)}…` : text;
    }
  }
  return fallback;
}

/**
 * 同一个键在不同实体里意思不同，必须按容器覆盖。
 *
 * `background` 在世界里是「世界背景设定」，在人物里是「过往经历」——只用一张
 * 平表，人物卡的「过往经历」会被标成「世界背景设定」，读起来莫名其妙。
 */
const FIELD_LABEL_OVERRIDES: Record<string, Record<string, string>> = {
  characters: { background: "过往经历", name: "姓名" },
  world: { name: "世界名称", background: "世界背景设定" },
  relationships: { name: "关系名称" },
};

/** 未知键的兜底：至少把蛇形命名拆成可读短语，而不是原样吐键名。 */
function humanizeKey(key: string): string {
  return key.replace(/_/g, " ").trim() || "未命名字段";
}

function segmentLabel(segment: Segment, container?: string): string {
  const override = container
    ? FIELD_LABEL_OVERRIDES[container]?.[segment.name]
    : undefined;
  const base = override || FIELD_LABELS[segment.name] || humanizeKey(segment.name);
  if (segment.index === null) return base;
  const ordinal = segment.index + 1;
  if (segment.name === "tier_system" || segment.name === "tiers_or_stages") {
    return `${base} 第 ${ordinal} 层`;
  }
  return `${base} 第 ${ordinal} 项`;
}

function fieldChain(segments: Segment[], container?: string): string {
  return segments
    .map((segment, index) => segmentLabel(segment, index === 0 ? container : undefined))
    .join("·");
}

/**
 * 把字段路径格式化成可读的中文标签。
 *
 * @param fieldPath 原始字段路径，如 `core_payoffs[1]`、`world.core_premise`
 * @param data 文档数据（用于解析实体名）
 * @returns 可读标签，如「回报P2」「世界·世界核心前提」
 */
export function formatFieldPath(fieldPath: string, data?: unknown): string {
  if (!fieldPath) return "（未标注字段）";
  const path = fieldPath.trim();
  if (!path) return "（未标注字段）";

  // ---- 1. Kernel 数组路径：带业务语义的短标签 ----
  const openQuestionMatch = path.match(/^open_questions\[(\d+)\](?:\.(.+))?$/);
  if (openQuestionMatch) {
    const index = parseInt(openQuestionMatch[1], 10);
    const subField = openQuestionMatch[2];
    const questions = resolvePath(data, "open_questions");
    const q = Array.isArray(questions)
      ? (questions[index] as { question_id?: string } | undefined)
      : undefined;
    const base = `未知问题「${q?.question_id || `q${index + 1}`}」`;
    if (!subField) return base;
    const subLabel = FIELD_LABELS[subField] || humanizeKey(subField);
    return `${base}（${subLabel}）`;
  }

  const payoffMatch = path.match(/^core_payoffs\[(\d+)\](?:\.(.+))?$/);
  if (payoffMatch) {
    const index = parseInt(payoffMatch[1], 10);
    const subField = payoffMatch[2];
    const payoffs = resolvePath(data, "core_payoffs");
    const item = Array.isArray(payoffs)
      ? (payoffs[index] as { payoff_id?: string } | undefined)
      : undefined;
    const base = `回报P${(item?.payoff_id || `p${index + 1}`).replace(/^p/i, "")}`;
    if (!subField) return base;
    const subLabel = FIELD_LABELS[subField] || humanizeKey(subField);
    return `${base}（${subLabel}）`;
  }

  const identityArrayMatch = path.match(
    /^story_identity\.(secondary_genres|narrative_mechanisms|narrative_tone)\[(\d+)\]$/,
  );
  if (identityArrayMatch) {
    const [, field, indexStr] = identityArrayMatch;
    const index = parseInt(indexStr, 10);
    const items = resolvePath(data, `story_identity.${field}`);
    const item = Array.isArray(items) ? items[index] : undefined;
    const fieldLabel = KERNEL_LABELS[`story_identity.${field}`] || humanizeKey(field);
    return `${fieldLabel}「${typeof item === "string" && item ? item : `项${index + 1}`}」`;
  }

  const boundaryArrayMatch = path.match(
    /^creative_boundaries\.(must_preserve|must_avoid)\[(\d+)\]$/,
  );
  if (boundaryArrayMatch) {
    const [, field, indexStr] = boundaryArrayMatch;
    const index = parseInt(indexStr, 10);
    const items = resolvePath(data, `creative_boundaries.${field}`);
    const item = Array.isArray(items) ? items[index] : undefined;
    const fieldLabel = KERNEL_LABELS[`creative_boundaries.${field}`] || humanizeKey(field);
    return `${fieldLabel}「${typeof item === "string" && item ? item : `项${index + 1}`}」`;
  }

  // ---- 2. Kernel 精确匹配 ----
  if (KERNEL_LABELS[path]) return KERNEL_LABELS[path];

  // ---- 3. 按段解析（语义 ID 与下标两种写法都走这里） ----
  const segments = parseSegments(path);
  if (segments.length === 0) return humanizeKey(path);

  const [head, ...rest] = segments;
  const containerLabel = CONTAINER_LABELS[head.name] ?? KERNEL_LABELS[head.name];
  if (!containerLabel) {
    // 不是已知容器：整条按字段链翻译（末段有标签就够用了）
    return fieldChain(segments);
  }

  const headValue = resolvePath(data, head.name);
  if (Array.isArray(headValue)) {
    // `characters[0].appearance`：实体由下标指定
    if (head.index !== null) {
      const entity = headValue[head.index];
      const displayName = entityName(entity, `第 ${head.index + 1} 项`);
      const chain = fieldChain(rest, head.name);
      return chain
        ? `${containerLabel}「${displayName}」${chain}`
        : `${containerLabel}「${displayName}」`;
    }
    // `characters.char_protagonist.appearance`：实体由业务 ID 指定
    if (rest.length > 0 && rest[0].index === null) {
      const [entitySegment, ...tail] = rest;
      const entity = resolvePath(data, `${head.name}.${entitySegment.name}`);
      const displayName = entityName(entity, entitySegment.name);
      const chain = fieldChain(tail, head.name);
      return chain
        ? `${containerLabel}「${displayName}」${chain}`
        : `${containerLabel}「${displayName}」`;
    }
  }

  const chain = fieldChain(rest, head.name);
  return chain ? `${containerLabel}·${chain}` : containerLabel;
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
  const value = resolvePath(data, fieldPath.trim());
  if (value === undefined || value === null) return "";
  return formatValue(value);
}

function formatValue(value: unknown, depth = 0): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  if (Array.isArray(value)) {
    // 实体数组：列名字比列 ID 有用（`mystery_registry` 这种粗路径会落到这里）
    const parts = value
      .map((item) => (depth < 2 ? formatValue(item, depth + 1) : ""))
      .filter(Boolean);
    if (parts.length > 6) {
      return `${parts.slice(0, 6).join("；")}…（共 ${parts.length} 项）`;
    }
    return parts.join("；");
  }
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    // 实体对象：优先给名字，其次给第一个有内容的字段
    for (const key of ["name", "title", "relation_label", "item", "description", "summary"]) {
      const candidate = record[key];
      if (typeof candidate === "string" && candidate.trim()) return candidate;
    }
    for (const candidate of Object.values(record)) {
      const text = formatValue(candidate, depth + 1);
      if (text) return text;
    }
  }
  return "";
}
