-- 0023: Baseline Contract v0 作为一份文档存进圣经
--
-- 契约一直有两种形态，混在一起是这一层最乱的地方：
--
--   world_bibles.rules   条款（clause）：{id, name, category, layer, content,
--                        judge, params, source}。闸门读的是它——每条必须绑
--                        一个判定器键，否则只能是「判不了」。
--   Contract v0 文档      约束（rule）：{rule_id, category, rule_type, severity,
--                        statement, scope, condition, source_refs, status,
--                        source, validation{method, criterion}}。这是作者看的
--                        那一份，也是提示词 §5 定义的 Schema。
--
-- 两者回答的问题不同：clause 是「这一章机器能查什么」，rule 是「这本书必须
-- 遵守什么」。把 rule 硬压成 clause，`validation.method=semantic` 的那些会变成
-- `judge=none` 的空壳；把 clause 当 rule 展示，作者看到的就只是四条平台不变量。
--
-- 所以：条款留在 rules（闸门用），契约文档新开一列 contract（作者用）。
-- 同一行、同一个版本号（projects.contract_version），改哪一边都不会漏另一边。

BEGIN;

ALTER TABLE world_bibles ADD COLUMN IF NOT EXISTS contract JSONB;

COMMENT ON COLUMN world_bibles.contract IS
    'Baseline Contract v0 文档（提示词 §5 Schema）：'
    '{contract_version, contract_type, compilation_scope, rules[], '
    'unresolved_constraints[], change_policy{}}。'
    '与 rules 列分工：rules 是闸门条款（带 judge），contract 是作者约束（带 source_refs）。'
    'NULL = 这本书还没编译过契约（老项目），读取方要能区分「空契约」和「没契约」。';

COMMIT;
