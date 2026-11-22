from __future__ import annotations

import difflib
import logging
from typing import Any, Union, get_args, get_origin
from pydantic import BaseModel

logger = logging.getLogger(__name__)


def resolve_field_model(annotation: Any) -> tuple[type[BaseModel] | None, bool]:
    """解析字段注解中的目标 BaseModel 类型及其是否为列表容器。

    返回: (TargetModelClass, is_list_container)
    """
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation, False

    origin = get_origin(annotation)
    args = get_args(annotation)

    if origin is list and args:
        sub_m, _ = resolve_field_model(args[0])
        return sub_m, True

    if origin is Union:
        for arg in args:
            if arg is not type(None):
                sub_m, is_list = resolve_field_model(arg)
                if sub_m:
                    return sub_m, is_list

    return None, False


def align_dict_to_schema(
    data: Any,
    model_cls: type[BaseModel],
    path_prefix: str = "",
) -> tuple[Any, list[str]]:
    """对比 JSON 数据与 Pydantic Schema 定义，基于拓扑与相似度自动修复漂移的键名。

    核心逻辑:
    1. 统计 Schema 缺失的字段 (missing) 与数据中未识别的多余字段 (extra)；
    2. 综合多维打分（相对定义位置、词根/子串匹配、单候选消去律、编辑距离相似度）；
    3. 自动将置信度高于阈值的键名重命名为正确字段名；
    4. 递归处理嵌套的子对象 (BaseModel) 与对象列表 (list[BaseModel])。

    返回: (repaired_data, changes_list)
    """
    if not isinstance(data, dict):
        # 若顶层是列表，递归处理每一项
        if isinstance(data, list):
            repaired_list = []
            all_changes: list[str] = []
            for idx, item in enumerate(data):
                rep_item, ch = align_dict_to_schema(
                    item, model_cls, path_prefix=f"{path_prefix}[{idx}]"
                )
                repaired_list.append(rep_item)
                all_changes.extend(ch)
            return repaired_list, all_changes
        return data, []

    fields = model_cls.model_fields
    expected_keys = list(fields.keys())
    actual_keys = list(data.keys())

    missing = [k for k in expected_keys if k not in data]
    extra = [k for k in actual_keys if k not in fields]

    repaired = dict(data)
    changes: list[str] = []

    # 仅当同时存在缺失字段与冗余字段时尝试键名对齐
    if missing and extra:
        for miss in list(missing):
            best_match: str | None = None
            best_score = 0.0

            for ext in extra:
                score = 0.0

                # 1. 相对位置匹配 (大模型通常按字段顺序输出)
                try:
                    ext_idx = actual_keys.index(ext)
                    miss_idx = expected_keys.index(miss)
                    if ext_idx == miss_idx:
                        score += 0.35
                    elif abs(ext_idx - miss_idx) == 1:
                        score += 0.15
                except ValueError:
                    pass

                # 2. 词根/子串包含匹配（去掉下划线与连字符）
                ext_clean = ext.strip("_").replace("-", "").lower()
                miss_clean = miss.strip("_").replace("-", "").lower()

                if ext_clean == miss_clean:
                    score += 0.8
                elif ext_clean in miss_clean or miss_clean in ext_clean:
                    score += 0.65

                # 3. 字符相似度 (SequenceMatcher)
                ratio = difflib.SequenceMatcher(None, ext_clean, miss_clean).ratio()
                score += ratio * 0.4

                # 4. 单候选消去律强化 (刚好只缺 1 个必填字段且刚好只多 1 个冗余字段)
                if len(missing) == 1 and len(extra) == 1:
                    score += 0.4

                if score > best_score and score >= 0.6:
                    best_score = score
                    best_match = ext

            if best_match is not None:
                repaired[miss] = repaired.pop(best_match)
                loc_str = f"{path_prefix}.{miss}" if path_prefix else miss
                changes.append(f"{loc_str} (auto-repaired from {best_match!r}, score={best_score:.2f})")
                missing.remove(miss)
                extra.remove(best_match)

    # 递归遍历子对象及列表
    for f_name, f_info in fields.items():
        if f_name in repaired:
            val = repaired[f_name]
            sub_model, is_list = resolve_field_model(f_info.annotation)

            if sub_model is not None:
                sub_path = f"{path_prefix}.{f_name}" if path_prefix else f_name
                if is_list and isinstance(val, list):
                    rep_list = []
                    for idx, item in enumerate(val):
                        if isinstance(item, dict):
                            rep_item, ch = align_dict_to_schema(
                                item, sub_model, path_prefix=f"{sub_path}[{idx}]"
                            )
                            rep_list.append(rep_item)
                            changes.extend(ch)
                        else:
                            rep_list.append(item)
                    repaired[f_name] = rep_list
                elif not is_list and isinstance(val, dict):
                    rep_dict, ch = align_dict_to_schema(val, sub_model, path_prefix=sub_path)
                    repaired[f_name] = rep_dict
                    changes.extend(ch)

    return repaired, changes
