# 契约文档

本目录把 PRD、`docs/schema.sql`、M1 设计文档与实现代码之间的差异收敛为
可执行契约。设计原件不被改写；所有结构性修正通过
`backend/app/db/contract_fixes*.sql` 与 Alembic 迁移落地。

| 文件 | 内容 | 对应实现 |
|---|---|---|
| `delta_field_dictionary.yaml` | `(entity_type, field)` 的合法组合、目标列、`to_value` 形状、CAS 与硬规则 | `backend/app/services/state/field_dictionary.py`、`projector.py`、`rules.py` |
| `enums.md` | 24 个 PostgreSQL 枚举、使用位置与兼容规则 | 数据库枚举、`backend/app/schemas/contracts.py` |
| `chapter_state_machine.md` | 章节状态、合法迁移、渲染/校审/定稿门禁 | `director.py`、`render.py`、`rollback.py` |
| `project_lifecycle.md` | 项目状态机（立项/连载/暂停/完结/归档）、书架行派生字段、`setup_state`、继续写作定位 | `services/projects.py`、`routes_projects.py` |
| `versioning.md` | `seq`、`state_version`、`branch_no`、`plan_version`、正文版本、快照、幂等 | `state/service.py`、`state/replay.py`、`state/rollback.py` |

## 优先级

1. 数据库迁移（实际可执行 DDL）
2. `backend/app/services/state/field_dictionary.py` 与 Pydantic 契约
3. 本目录文档
4. 原始设计文档（只作为背景，不直接修改）

若代码与文档不一致，先补测试再修代码，并同步更新本目录；不要把
“代码能跑”当成契约已冻结。

## 契约测试

```bash
cd backend
.venv/bin/python -m pytest tests/test_contracts.py -q
```

覆盖：

- Alembic head 为 `0007`，公共表数 ≥ 43；
- `delta_source`、`delta_item_entity`、`presentation_requirement` 的数据库枚举
  与 Pydantic `Literal` 一致；
- 种子类型（genres、platform_profiles）存在。

字段级行为由 `tests/test_state_kernel.py`、`test_replay_rollback.py`、
`test_director_render.py` 覆盖。

## 已知后续项

- 实体与字段集合已由 `test_field_dictionary_matches_contract` 自动比对；
  `to_value` 形状与规则语义仍靠人工同步。
- `checksum` 失败时的快照降级重放尚未实现。
- 跨分支 fork（从非当前分支回滚）未开放。
