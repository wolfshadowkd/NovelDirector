"""角色档位归一化：任何来源的 role 字符串都必须收敛到 `character_role` 枚举。

## 为什么需要这个模块

数据库里 `characters.role` 的类型是枚举，只有五个值：

    protagonist / deuteragonist / antagonist / supporting / minor

但角色档位在上游有**多套不同的词汇**：

| 来源 | 字段 | 取值 |
|---|---|---|
| `app.schemas.roles`（唯一权威） | `role_tier` | protagonist / primary_support / key_partner / antagonist / recurring_guest / supporting / minor / other |
| 旧版 Bible 包装层 | `role.value` | 模型自由发挥（mentor / foil / mc / lead / 反派…） |
| 前端表单 | `role` | 同上 |

直接把这些值塞进 `characters.role` 会撞枚举：`invalid input value for enum
character_role: "mentor"`，整次建书以 500 结束——而前面已经生成的圣经、架构、
细纲全白做。作者只看到「服务内部错误」。

反过来，过度保守（全部降级成 supporting）会把主角和核心配角一起抹平，
`projects.protagonist_id` 找不到人，金手指初始知识和关系网整段跳过。

所以：**在写库边界上收敛一次**，且只做「词汇翻译」，不做「重要性判断」。
"""

from __future__ import annotations

#: 必须与 `CREATE TYPE character_role` 完全一致。写库前用它做最后一道断言。
CHARACTER_ROLE_ENUM: frozenset[str] = frozenset(
    {"protagonist", "deuteragonist", "antagonist", "supporting", "minor"}
)

#: 上游词汇 → 枚举值。
#:
#: 映射原则：保留「主角 / 次主角 / 对手」这三档的语义（它们影响 Director 的
#: 视角与冲突对象），其余一律归到 supporting 或 minor。`mentor`、`foil` 这类
#: 原型在枚举里没有对应项——它们是**人物功能**，不是**档位**，塞进 supporting
#: 不丢信息（功能由 traits / core_desire 承载）。
_ALIASES: dict[str, str] = {
    # 主角
    "protagonist": "protagonist",
    "mc": "protagonist",
    "lead": "protagonist",
    "main": "protagonist",
    "main_character": "protagonist",
    "主角": "protagonist",
    # 次主角 / 核心配角：primary_support 是 V2 里的「第一配角」，语义上就是次主角
    "deuteragonist": "deuteragonist",
    "key_partner": "deuteragonist",
    "partner": "deuteragonist",
    "primary_support": "deuteragonist",
    "primary": "deuteragonist",
    "次主角": "deuteragonist",
    # 对手
    "antagonist": "antagonist",
    "villain": "antagonist",
    "rival": "antagonist",
    "反派": "antagonist",
    # 龙套：recurring_guest 是「反复出场的路人」，属于 minor 而不是 supporting
    "minor": "minor",
    "recurring_guest": "minor",
    "extra": "minor",
    "background": "minor",
    "龙套": "minor",
    "路人": "minor",
    # 其余（supporting / mentor / foil / side / other / 未知）
    # `other` 是「没想清楚算什么」的兜底档位，落库时按普通配角处理——
    # 归到 minor 会让它在配角池里消失，反而更不像作者本意。
    "supporting": "supporting",
    "support": "supporting",
    "mentor": "supporting",
    "foil": "supporting",
    "side": "supporting",
    "other": "supporting",
    "配角": "supporting",
    "次要": "supporting",
}

#: 角色 id 命中这些值时直接判为主角——模型常把 role 写错，但 id 是稳定的。
_PROTAGONIST_IDS = frozenset({"char_mc", "char_protagonist", "mc", "protagonist"})


def normalize_character_role(raw: object, *, character_id: str = "") -> str:
    """把任意写法的角色档位收敛成 `character_role` 枚举值。

    永不抛错：认不出来的一律返回 `supporting`。建书流程不该因为一个角色的
    档位写法而整体失败——那正是这个函数存在的理由。
    """
    if isinstance(raw, dict):
        # 旧版 Bible 的字段包装：{"value": "protagonist", "source": ...}
        raw = raw.get("value")

    text = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    resolved = _ALIASES.get(text)

    # 角色 id 是稳定信号，档位文本是模型自由发挥——但只在文本没有明确表态时
    # 才用 id 兜底，否则会把一个明确写成 antagonist 的角色强行升成主角。
    cid = str(character_id or "").strip().lower()
    if cid in _PROTAGONIST_IDS and resolved in (None, "supporting"):
        return "protagonist"

    return resolved or "supporting"
