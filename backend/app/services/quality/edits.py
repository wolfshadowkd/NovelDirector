"""定点编辑：只改病灶那几句，其余文字逐字节保留。

## 为什么不再"输出全文"

`logs/llm.jsonl` 里三轮「一键精修」的实测（同一章、目标 2800、区间 2000–3000）：

| 轮次 | 改动句 | 落在病灶上 | 字数 |
|---|---|---|---|
| 21:54 | 19 | 7 | 2057 → 1801（跌破下限） |
| 22:26 | 3  | 2 | 2073 → 2066 |
| 22:30 | 11 | 3 | 2066 → 1944（跌破下限） |

六到七成的改动是"顺手润色"——被删掉的往往是氛围句；两次把稿子压到平台验收线
以下，而这一章本来就离目标差 750 字。

问题不在模型水平，在契约：让它"输出全文"，它只有"改得多"（冒险）或"改得少"
（白干）两个选项，没有"只改这一段"。改成提交编辑清单之后，"病灶外的文字不动"
变成代码保证，而不是对模型的期望。

## 锚点策略

编辑只给 `anchor`（正文里逐字存在的一段话）+ `occurrence`（第几次出现），
由 `apply_edits()` 在原文里定位。锚点找不到就**丢弃这一条**（该检查项仍记未过），
绝不退化成"整段重写"——宁可少修一处，也不碰不该碰的地方。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

#: 允许的编辑动作。`insert_*` 是纯加法：锚点本身不动，只在它前后插入新文字。
OPS = ("replace", "delete", "insert_after", "insert_before")

_OP_ALIASES = {
    "replace": "replace",
    "replace_text": "replace",
    "rewrite": "replace",
    "modify": "replace",
    "delete": "delete",
    "remove": "delete",
    "cut": "delete",
    "insert": "insert_after",
    "insert_after": "insert_after",
    "append_after": "insert_after",
    "add_after": "insert_after",
    "insert_before": "insert_before",
    "prepend_before": "insert_before",
    "add_before": "insert_before",
}

_ANCHOR_KEYS = ("anchor", "quote", "target", "old", "original", "anchor_text", "find")
_TEXT_KEYS = ("text", "new", "replacement", "content", "rewrite", "insert_text")


@dataclass
class Edit:
    check_id: str
    op: str
    anchor: str
    text: str = ""
    occurrence: str = "first"
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.check_id,
            "op": self.op,
            "anchor": self.anchor,
            "occurrence": self.occurrence,
            "text": self.text,
            "reason": self.reason,
        }


@dataclass
class EditResult:
    """`apply_edits` 的结果。`applied` / `skipped` 都是给人看的审计记录。"""

    text: str
    applied: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.applied)

    @property
    def applied_checks(self) -> list[str]:
        seen: list[str] = []
        for item in self.applied:
            cid = str(item.get("check_id") or "")
            if cid and cid not in seen:
                seen.append(cid)
        return seen

    def summary(self) -> str:
        if not self.applied and not self.skipped:
            return "没有可用的编辑"
        head = f"定点修改 {len(self.applied)} 处"
        if self.skipped:
            head += f"，丢弃 {len(self.skipped)} 处（锚点对不上）"
        return head


def _first_present(raw: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def parse_edits(payload: Any) -> tuple[list[Edit], list[str]]:
    """把模型输出解析成编辑清单。

    宽容解析（模型会写 `rewrite`/`new`/`quote` 这类近义词），但**不猜语义**：
    动作不认识、锚点为空、`replace` 没有新文字，一律当作无效编辑并记录原因。
    """
    errors: list[str] = []
    items: Any = payload
    if isinstance(payload, dict):
        for key in ("edits", "changes", "patches", "operations"):
            if isinstance(payload.get(key), list):
                items = payload[key]
                break
        else:
            items = [payload] if payload.get("anchor") or payload.get("quote") else []

    if not isinstance(items, list):
        return [], ["模型输出不是编辑清单（既不是数组，也没有 edits 字段）"]

    edits: list[Edit] = []
    for index, raw in enumerate(items):
        if not isinstance(raw, dict):
            errors.append(f"第 {index + 1} 条不是对象")
            continue
        op = _OP_ALIASES.get(str(raw.get("op") or raw.get("action") or "").strip().lower(), "")
        anchor = _first_present(raw, _ANCHOR_KEYS)
        text = _first_present(raw, _TEXT_KEYS)
        if not op:
            errors.append(f"第 {index + 1} 条动作无法识别：{raw.get('op')!r}")
            continue
        if not anchor:
            errors.append(f"第 {index + 1} 条没有锚点（anchor）")
            continue
        if op != "delete" and not text:
            errors.append(f"第 {index + 1} 条（{op}）没有给出新文字")
            continue
        occurrence = raw.get("occurrence", raw.get("index", "first"))
        if isinstance(occurrence, int):
            occurrence = str(occurrence)
        edits.append(
            Edit(
                check_id=str(raw.get("check_id") or raw.get("check") or "").strip(),
                op=op,
                anchor=anchor,
                text=text,
                occurrence=str(occurrence or "first").strip().lower(),
                reason=str(raw.get("reason") or raw.get("why") or "").strip(),
            )
        )
    return edits, errors


def _index_map(text: str) -> tuple[str, list[int]]:
    """去掉所有空白后的字符串 + 每个字符在原文里的下标。"""
    chars: list[str] = []
    where: list[int] = []
    for index, char in enumerate(text):
        if char.isspace():
            continue
        chars.append(char)
        where.append(index)
    return "".join(chars), where


def find_all(text: str, anchor: str) -> list[tuple[int, int]]:
    """锚点在原文里的所有出现位置（不重叠）。

    先精确匹配；失败再退到"忽略空白"的匹配——模型抄锚点时经常把跨段落的
    换行漏掉，或者把两个段落之间的空行吃掉。这种差异不该让整条编辑作废。
    """
    if not anchor:
        return []
    spans: list[tuple[int, int]] = []
    start = text.find(anchor)
    while start >= 0:
        spans.append((start, start + len(anchor)))
        start = text.find(anchor, start + max(1, len(anchor)))
    if spans:
        return spans

    compact, where = _index_map(text)
    needle = re.sub(r"\s+", "", anchor)
    if not needle:
        return []
    pos = compact.find(needle)
    while pos >= 0:
        begin = where[pos]
        end = where[pos + len(needle) - 1] + 1
        spans.append((begin, end))
        pos = compact.find(needle, pos + max(1, len(needle)))
    return spans


def _select(positions: list[tuple[int, int]], occurrence: str) -> tuple[list[tuple[int, int]], str]:
    """按 `occurrence` 选出现次。返回 (选中的位置, 失败原因)。"""
    total = len(positions)
    occ = (occurrence or "first").strip().lower()
    if occ in ("all", "every", "each"):
        return positions, ""
    if occ in ("last",):
        return positions[-1:], ""
    if occ in ("all_but_first", "rest", "others", "除第一处", "其余"):
        return positions[1:], ""
    if occ in ("", "first", "1"):
        return positions[:1], ""
    if occ.isdigit():
        nth = int(occ)
        if 1 <= nth <= total:
            return [positions[nth - 1]], ""
        return [], f"正文里只出现 {total} 次，取不到第 {nth} 次"
    return positions[:1], ""


def _starts_a_sentence(text: str, begin: int) -> bool:
    """锚点是否正好从一句话的开头起。`insert_before` 必须满足，否则会插进半句中间。"""
    if begin <= 0:
        return True
    index = begin - 1
    while index >= 0 and text[index].isspace():
        index -= 1
    if index < 0:
        return True
    return text[index] in "。！？!?…\n" or text[index] in "”\"』」"


def _ends_a_sentence(text: str, end: int) -> bool:
    """锚点是否正好收在一句话的边界上。

    `delete` 必须删整句：删掉「苏晚的膝盖微微一软」这 8 个字，剩下的
    「，这次她自己稳住了。」就是一句残句。这不是模型能力问题，是删除这个动作
    的性质——所以判在代码里，不放在提示词里当建议。
    """
    if end >= len(text):
        return True
    last = text[end - 1] if end > 0 else ""
    if last in "。！？!?…\n":
        return True
    if last in "\"”』」" and end >= 2 and text[end - 2] in "。！？!?…":
        return True
    rest = text[end:]
    return not rest.strip() or rest.lstrip().startswith("\n")


def _conflicts(
    span: tuple[int, int, str, Edit], other: tuple[int, int, str, Edit]
) -> bool:
    """两条编辑是否动到同一段文字。

    零宽编辑（insert_*）只在**落进**另一条编辑的区间里才算冲突——插在边界上
    是合法的（"在这句之后插入"和"把这句删掉"在边界处不矛盾，但仍会被加法优先
    规则拦下，见 `apply_edits`）。
    """
    a_begin, a_end = span[0], span[1]
    b_begin, b_end = other[0], other[1]
    if a_begin == a_end and b_begin == b_end:
        return a_begin == b_begin
    if a_begin == a_end:
        return b_begin < a_begin < b_end
    if b_begin == b_end:
        return a_begin < b_begin < a_end
    return a_begin < b_end and b_begin < a_end


def split_by_length(edits: list[Edit]) -> tuple[list[Edit], list[Edit], list[Edit]]:
    """按「会不会改变字数」分成三组：`(变长, 变短, 不变)`。

    护栏（`_refine_guard`）是**整稿级**的判断：一稿里五条编辑，只要有两条插入
    让稿子变长，另外三条修对的东西也会一起被丢掉。摘掉推到错误方向的那几条
    重贴一次，才能既守住字数，又不把这一轮真正的修复作废。
    """
    longer: list[Edit] = []
    shorter: list[Edit] = []
    same: list[Edit] = []
    for edit in edits:
        if edit.op == "delete":
            delta = -len(edit.anchor)
        elif edit.op in ("insert_after", "insert_before"):
            delta = len(edit.text)
        else:
            delta = len(edit.text) - len(edit.anchor)
        if delta > 0:
            longer.append(edit)
        elif delta < 0:
            shorter.append(edit)
        else:
            same.append(edit)
    return longer, shorter, same


def apply_edits(text: str, edits: list[Edit]) -> EditResult:
    """在原文上应用编辑。**没有被编辑覆盖的字节原样保留。**

    所有编辑先在原文坐标系里定位，再按位置从后往前写回——这样前面的编辑不会
    让后面的锚点失效。重叠的编辑只保留第一条（后一条记 skipped），因为两条
    编辑改同一段话时，谁先谁后没有正确答案，宁可少改。
    """
    spans: list[tuple[int, int, str, Edit]] = []
    skipped: list[dict[str, Any]] = []

    for edit in edits:
        positions = find_all(text, edit.anchor)
        if not positions:
            skipped.append(
                {**edit.to_dict(), "skip_reason": "锚点在正文里找不到（可能被别的编辑改掉了）"}
            )
            continue
        chosen, why = _select(positions, edit.occurrence)
        if not chosen:
            skipped.append({**edit.to_dict(), "skip_reason": why or "取不到指定的出现次"})
            continue
        for begin, end in chosen:
            if edit.op == "replace":
                spans.append((begin, end, edit.text, edit))
            elif edit.op == "delete":
                if not _ends_a_sentence(text, end):
                    skipped.append(
                        {
                            **edit.to_dict(),
                            "skip_reason": (
                                "delete 的锚点不是一整句（删掉会留下残句）："
                                f"{text[begin:min(end + 6, len(text))]!r}"
                            ),
                        }
                    )
                    continue
                spans.append((begin, end, "", edit))
            elif edit.op == "insert_after":
                if not _ends_a_sentence(text, end):
                    skipped.append(
                        {
                            **edit.to_dict(),
                            "skip_reason": (
                                "insert_after 的锚点没收在句末，插进去会把句子截断："
                                f"{text[begin:min(end + 6, len(text))]!r}"
                            ),
                        }
                    )
                    continue
                spans.append((end, end, edit.text, edit))
            else:  # insert_before
                if not _starts_a_sentence(text, begin):
                    skipped.append(
                        {
                            **edit.to_dict(),
                            "skip_reason": (
                                "insert_before 的锚点不是从句子开头起，插进去会截断上一句："
                                f"{text[max(0, begin - 6):end]!r}"
                            ),
                        }
                    )
                    continue
                spans.append((begin, begin, edit.text, edit))

    # 重叠时先保"加法"：replace / insert 比 delete 优先。丢一条删除只是留下一段
    # 冗余（复检会再报 C6），丢一条插入则是少了一场戏——代价不对称。
    adds = [s for s in spans if s[3].op != "delete"]
    dels = [s for s in spans if s[3].op == "delete"]
    adds.sort(key=lambda s: (s[0], -s[1]))
    dels.sort(key=lambda s: (s[0], -s[1]))

    accepted: list[tuple[int, int, str, Edit]] = []
    for span in adds + dels:
        clash = next((a for a in accepted if _conflicts(span, a)), None)
        if clash is not None:
            skipped.append(
                {
                    **span[3].to_dict(),
                    "skip_reason": (
                        "与另一处编辑重叠（改到同一段文字），已丢弃"
                        f"（保留的是 {clash[3].check_id or '?'}/{clash[3].op}）"
                    ),
                }
            )
            continue
        accepted.append(span)
    accepted.sort(key=lambda s: s[0])

    out = text
    for begin, end, replacement, _edit in sorted(accepted, key=lambda s: s[0], reverse=True):
        out = out[:begin] + replacement + out[end:]

    applied = [
        {
            "check_id": edit.check_id,
            "op": edit.op,
            "anchor": edit.anchor[:40],
            "occurrence": edit.occurrence,
            "at": begin,
        }
        for begin, _end, _replacement, edit in accepted
    ]
    return EditResult(text=out, applied=applied, skipped=skipped)


def off_target_changes(before: str, after: str, evidence: list[str]) -> list[str]:
    """`after` 里有多少改动落在病灶之外（按句比对）。

    只用于**全文重写**这条兜底路径的审计：定点编辑天然是 0，不需要算。
    返回被改/被删、且不含任何一条评审证据的句子（最多 8 句，够作者判断了）。
    """
    import difflib

    def sentences(value: str) -> list[str]:
        parts = re.split(r"(?<=[。！？…”\"])", value.replace("\n", ""))
        return [p.strip() for p in parts if p.strip()]

    probes = [e.strip() for e in evidence if e and len(e.strip()) >= 4]
    left, right = sentences(before), sentences(after)
    matcher = difflib.SequenceMatcher(None, left, right, autojunk=False)
    off: list[str] = []
    for tag, i1, i2, _j1, _j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        for sentence in left[i1:i2]:
            if any(probe[:12] in sentence or sentence[:12] in probe for probe in probes):
                continue
            off.append(sentence)
    return off[:8]
