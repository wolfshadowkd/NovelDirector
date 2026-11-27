"""提示词序列化：把喂给模型的上下文从「缩进 JSON」换成紧凑 DSL。

为什么要有这一层
----------------
输出必须是严格 JSON（程序要解析），但**输入不需要**。模型读的是语义，不是
花括号、引号、逗号和每层两个空格的缩进。日志里最胖的两个请求
（Architecture 15.6k tokens / Blueprint 12.7k tokens）中，纯格式开销占
20%~30%，同源信息重复投喂占 45%。

同一份 `{"characters":[{"name":"陈屿","gender":"男"}]}`：

    indent=2 JSON（~48 tokens）        紧凑 DSL（~14 tokens）
    {                                   ## 人物
      "characters": [                   - char_protagonist: name=陈屿, gender=男
        {                               （空值与镜像字段不出现）
          "name": "陈屿",
          "gender": "男"
        }
      ]
    }

三条硬约束
----------
1. **无损**：只去掉语法噪声与空值（`None` / `""` / `[]` / `{}`），信息量不变。
   空值可以安全省略——输入侧「缺键」与「空值」对模型是同一件事。
2. **确定性**：键序固定、格式固定，同一份输入永远渲染成同一段文本。
   这是**前缀缓存**的前提：Director 每章跑 3 次，前缀 90% 相同，
   稳定块排前面能让 llama.cpp / ollama 跳过重复 prefill。
3. **只管 prompt**：持久化仍用 `json.dumps`。改落库序列化会让已存 JSON 的字节
   变化（`bible_sync` 的 blob 参与自检、`contract_document` 的 hash 参与去重）。
   所以这里是**新增**一层，不是替换 `common.json_dumps`。

为什么不做成「手写的六份投影视图」
----------------------------------
手写的投影一个月就会和 schema 漂移：schema 加字段、投影没加，于是新信息静默
丢失。这里的渲染器**按形状自适应**（dict → 键值行、list[dict] → 记录行、
list[scalar] → 内联），不需要为每个节点维护字段清单；只有「这个节点不该看到
这个字段」这种**职责判断**才需要显式配置，见 `drop_fields`。
"""

from __future__ import annotations

import json
from typing import Any, Iterable, Sequence

__all__ = [
    "compact_json",
    "render_block",
    "render_inline",
    "render_title_block",
    "prune_bible_for_prompt",
    "estimate_tokens",
]


#: 视为「空」的值：输入侧省略它们不损失任何信息。
def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, dict, set)):
        return len(value) == 0
    return False


def _scalar(value: Any) -> str:
    """标量 → 文本。布尔用小写，与 JSON 字面量一致，避免模型误读。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value.strip()
    if hasattr(value, "model_dump"):
        return _scalar(value.model_dump(mode="json"))
    return str(value)


def _as_mapping(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        try:
            return value.model_dump(mode="json")
        except Exception:  # noqa: BLE001 - 序列化失败时退回原对象
            return value
    return value


def _maybe_json(value: Any) -> Any:
    """有些上游把文档存成 JSON **字符串**（断点、快照、旧数据）。

    渲染前先尝试解析，否则整份文档会退化成一行字面量——比 indent=2 还糟。
    """
    if isinstance(value, str):
        text = value.strip()
        if text[:1] in ("{", "[") and text[-1:] in ("}", "]"):
            try:
                return json.loads(text)
            except (TypeError, ValueError):
                return value
    return value


def _is_scalar_list(value: Any) -> bool:
    return isinstance(value, (list, tuple)) and all(
        not isinstance(item, (dict, list, tuple)) for item in value
    )


def _sorted_keys(mapping: dict[str, Any]) -> list[str]:
    """键序固定。顺序一旦漂移，前缀缓存就失效，而且日志对比会失真。"""
    return sorted(mapping.keys(), key=lambda k: str(k))


#: 记录内部的字段顺序：身份类字段排前面，其余按字母序。
#: 纯粹为了可读——`age=24, appearance=…, character_id=…` 读起来是乱的，
#: 而模型对「第一个字段是身份」有很强的先验。
_FIELD_ORDER = (
    "character_id",
    "system_id",
    "faction_id",
    "location_id",
    "item_id",
    "thread_id",
    "foreshadow_id",
    "mystery_id",
    "guard_id",
    "arc_id",
    "spine_id",
    "stage_id",
    "waypoint_id",
    "name",
    "title",
    "label",
    "order",
    "category",
    "role_tier",
)


def _ordered_fields(record: dict[str, Any]) -> list[str]:
    def rank(key: str) -> tuple[int, str]:
        try:
            return (_FIELD_ORDER.index(key), "")
        except ValueError:
            return (len(_FIELD_ORDER), str(key))

    return sorted((str(k) for k in record.keys()), key=rank)


def compact_json(value: Any) -> str:
    """单行 JSON，去掉所有缩进与空格。

    只在**必须保留 JSON 语法**的地方用（例如输出格式示例、模型需要逐字回显的
    结构）。纯展示用的输入优先用 `render_inline` / `render_block`。
    """
    value = _as_mapping(value)
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
    except (TypeError, ValueError):
        return str(value)


def _leaf(value: Any) -> str:
    """叶子节点的渲染：标量列表内联成 `a / b / c`。"""
    value = _as_mapping(value)
    if _is_scalar_list(value):
        return " / ".join(_scalar(item) for item in value)
    if isinstance(value, dict):
        return compact_json(value)
    return _scalar(value)


def render_inline(value: Any) -> str:
    """把任意结构压成**一行**，用于「- 标签：<这里>」这种行内位置。

    dict → `k=v, k=v`；标量列表 → `a / b / c`；嵌套列表 → `k=v / k=v`。
    """
    value = _maybe_json(value)
    if isinstance(value, dict):
        parts = [
            f"{k}={_leaf(v)}" for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))
            if not _is_empty(v)
        ]
        return ", ".join(parts)
    if isinstance(value, (list, tuple)):
        if _is_scalar_list(value):
            return " / ".join(_scalar(item) for item in value)
        return " / ".join(render_inline(item) for item in value if not _is_empty(item))
    return _scalar(value)


#: 递归深度上限：超过之后退回单行紧凑 JSON。
#: 再深的树用缩进列表也不会更好读，只会让行首空格吃掉 token。
_MAX_DEPTH = 6


def _pick_id_key(record: dict[str, Any]) -> str | None:
    """挑记录主键，优先级：`id`/`key` → 任意 `*_id` → `name`/`label`/`title`。

    `*_id` 优先于 `name`：模型必须**回显 ID**（`character_id`、`waypoint_id`），
    把 ID 放在行首能显著降低「输出时用名字代替 ID」的概率。
    """
    for candidate in ("id", "key"):
        if candidate in record and not _is_empty(record[candidate]):
            return candidate
    for key in _sorted_keys(record):
        if str(key).endswith("_id") and not _is_empty(record[key]):
            return key
    for candidate in ("name", "label", "title", "code"):
        if candidate in record and not _is_empty(record[candidate]):
            return candidate
    return None


def _split_record(record: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """把一条记录拆成「一行主键 + 标量」和「需要下沉的嵌套字段」。

    这是紧凑化的关键：一条记录里 8 个标量字段压成一行，
    而 JSON 里它们要占 8 行 + 8 组引号冒号。
    """
    id_key = _pick_id_key(record)
    inline_parts: list[str] = []
    nested: dict[str, Any] = {}
    for key in _ordered_fields(record):
        value = record[key]
        if _is_empty(value) or key == id_key:
            continue
        if isinstance(value, (dict, list, tuple)) and not _is_scalar_list(value):
            nested[key] = value
        else:
            inline_parts.append(f"{key}={_leaf(value)}")

    head = ""
    if id_key is not None:
        head = _scalar(record[id_key])
    if inline_parts:
        head = f"{head}: {', '.join(inline_parts)}" if head else ", ".join(inline_parts)
    return head or "item", nested


def _render_node(value: Any, depth: int, drop_fields: set[str]) -> list[str]:
    pad = "  " * depth
    value = _as_mapping(value)

    if isinstance(value, dict):
        lines: list[str] = []
        for key in _sorted_keys(value):
            if key in drop_fields:
                continue
            item = value[key]
            if _is_empty(item):
                continue
            nested = isinstance(item, (dict, list, tuple)) and not _is_scalar_list(item)
            if nested and depth < _MAX_DEPTH:
                lines.append(f"{pad}- {key}:")
                lines.extend(_render_node(item, depth + 1, drop_fields))
            else:
                lines.append(f"{pad}- {key}: {_leaf(item)}")
        return lines

    if isinstance(value, (list, tuple)):
        lines = []
        for item in value:
            if _is_empty(item):
                continue
            item = _as_mapping(item)
            if isinstance(item, dict) and depth < _MAX_DEPTH:
                head, nested = _split_record(item)
                lines.append(f"{pad}- {head}")
                if nested:
                    lines.extend(_render_node(nested, depth + 1, drop_fields))
            elif isinstance(item, (dict, list, tuple)) and depth >= _MAX_DEPTH:
                lines.append(f"{pad}- {compact_json(item)}")
            else:
                lines.append(f"{pad}- {_leaf(item)}")
        return lines

    return [f"{pad}- {_leaf(value)}"]


def render_block(value: Any, *, drop_fields: Iterable[str] = ()) -> str:
    """多行紧凑块：顶层键渲染成 `- 键: 值`，嵌套逐层缩进。

    用在「这一整段是一份文档」的位置（Story Kernel / Bible / Genesis…）。
    """
    value = _maybe_json(value)
    if _is_empty(value):
        return "（空）"
    lines = _render_node(value, 0, {str(f) for f in drop_fields})
    return "\n".join(lines) if lines else "（空）"


def render_title_block(title: str, value: Any, *, drop_fields: Iterable[str] = ()) -> str:
    """带标题的紧凑块。标题让模型知道这一段是什么，省掉一堆自述。"""
    body = render_block(value, drop_fields=drop_fields)
    return f"## {title}\n{body}" if title else body


# ---------------------------------------------------------------------------
# Bible 提示词裁剪：剔除**镜像字段**（不是删 schema）
# ---------------------------------------------------------------------------

#: `contracts.py` 里有一批字段是**互为镜像**的（validator 直接互相赋值）：
#: `core_mechanic ↔ core_function`、`hard_rules ↔ limitations_and_costs`、
#: `doctrine ↔ stance_and_goal`、`tier_system ↔ tiers_or_stages`，
#: 以及 `locations.features`（由 terrain_and_climate + strategic_value 拼出来）。
#:
#: 这些字段**不能从 schema 删**——它们是老数据与老前端的兼容层。但喂给模型时
#: 只需要一份：同一句话在同一个对象里出现两次，只会让模型以为这是两个不同的
#: 设定，然后在 <think> 里核对它们的差异。
#:
#: 注意：`faction_type` / `influence_scope` / `location_type` **不是**镜像字段
#: （阵营类型和势力范围是独立信息），不在此列。
_MIRROR_RULES: dict[str, tuple[tuple[str, str], ...]] = {
    # 容器字段 -> ((要删的字段, 只有它存在时才删), ...)
    "power_systems": (
        ("core_function", "core_mechanic"),
        ("limitations_and_costs", "hard_rules"),
        ("tiers_or_stages", "tier_system"),
    ),
    "ability_systems": (
        ("core_function", "core_mechanic"),
        ("limitations_and_costs", "hard_rules"),
        ("tiers_or_stages", "tier_system"),
    ),
    "factions": (("stance_and_goal", "doctrine"),),
    "locations": (("features", "terrain_and_climate"),),
}


def _prune_items(items: Any, rules: Sequence[tuple[str, str]]) -> Any:
    if not isinstance(items, list):
        return items
    out = []
    for item in items:
        if not isinstance(item, dict):
            out.append(item)
            continue
        pruned = dict(item)
        for redundant, canonical in rules:
            # 只在"正本"存在且非空时才删副本。否则删了就是真的丢信息。
            if redundant in pruned and not _is_empty(pruned.get(canonical)):
                pruned.pop(redundant, None)
        out.append(pruned)
    return out


def prune_bible_for_prompt(bible: Any) -> Any:
    """给**提示词**用的 Bible：剔除镜像字段。

    不修改入参，返回浅拷贝；落库与自检仍用原始对象。
    """
    bible = _as_mapping(bible)
    if not isinstance(bible, dict):
        return bible
    pruned = dict(bible)
    for container, rules in _MIRROR_RULES.items():
        if container in pruned:
            pruned[container] = _prune_items(pruned[container], rules)
    return pruned


def estimate_tokens(text: str) -> int:
    """粗略 token 估算，**只用于预算测试与日志**，不参与计费。

    中文按 1 字 ≈ 0.75 token、ASCII 按 4 字符 ≈ 1 token 混合估算。实测
    Qwen 系中文分词在 0.6~0.9 之间浮动，所以这只是量级判断。
    真正的数字以服务端返回的 `usage.prompt_tokens` 为准。
    """
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return int(cjk * 0.75 + other / 4)
