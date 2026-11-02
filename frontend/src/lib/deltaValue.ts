/**
 * DeltaItem.to_value 的可读化。
 *
 * `to_value` 是 JSONB，形状由 `(entity_type, field)` 决定：文本字段是字符串，
 * 但结构化字段是对象——
 *
 *   knowledge.add      → {"fact": "...", "fact_key": "...", "retention": "..."}
 *   timeline.add_event → {"summary": "...", "story_time_sort": 4000}
 *   power_state.*      → {"time_rewind_used": 1}
 *   item_holding.*     → {"item_id": "...", "qty": 2}
 *
 * 直接 `String(to_value)` 会把对象渲染成 `[object Object]`——作者在脚本卡里
 * 看到的就是这串东西，等于什么都没显示。这里按「主可读字段」优先取值，
 * 实在没有主字段才退化成紧凑 JSON（至少信息不丢）。
 */

/** 结构化字段里，哪一个是「作者想看的那句话」。顺序即优先级。 */
const PRIMARY_KEYS = [
  "fact",
  "content",
  "summary",
  "name",
  "title",
  "label",
  "description",
] as const;

export function describeDeltaValue(toValue: unknown): string {
  if (toValue === null || toValue === undefined) return "";
  if (typeof toValue === "string") return toValue;
  if (typeof toValue === "number" || typeof toValue === "boolean") return String(toValue);
  if (Array.isArray(toValue)) {
    return toValue.map((entry) => describeDeltaValue(entry)).join("、");
  }
  if (typeof toValue === "object") {
    const record = toValue as Record<string, unknown>;
    for (const key of PRIMARY_KEYS) {
      const candidate = record[key];
      if (typeof candidate === "string" && candidate.trim()) return candidate;
    }
    try {
      return JSON.stringify(toValue);
    } catch {
      return "";
    }
  }
  return String(toValue);
}
