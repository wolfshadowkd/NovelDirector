-- 0040: Bible 实体生命周期阶段（active / inactive）
--
-- 为什么加这一列：
--   骨架期不再只写「t=0 在场的那一小块」。用户原始创意里声明过的后期人物、
--   反派、势力、物品也要在骨架期落库——否则导演台推进到那一幕时，同一个实体
--   会被「现编」出来，导致前期伏笔和后期登场对不上。
--
-- 但这类实体还没登台：它们只需要 ID + 名称（作者声明了什么就存什么），
--   不做完整性审计，也不参与 Genesis / 契约的实例化。于是用 stage 区分：
--     active    已登台或即将登台（下游只认它）
--     inactive  存在但未登场（stub），按需调度后才补全并转 active
--
-- 为什么不加 retired：人物"死亡/退场"是剧情事实，由运行时 exist/status 表达
--   （尸体可以被提及，但不能再上场）。生命周期只描述「这条数据是否已进入正史」。
--
-- 默认 active：旧数据与既有写入路径都没写过这个字段，它们都是已经上台的正史。

ALTER TABLE bible_worlds        ADD COLUMN IF NOT EXISTS stage VARCHAR(16) NOT NULL DEFAULT 'active';
ALTER TABLE bible_rules         ADD COLUMN IF NOT EXISTS stage VARCHAR(16) NOT NULL DEFAULT 'active';
ALTER TABLE bible_power_systems ADD COLUMN IF NOT EXISTS stage VARCHAR(16) NOT NULL DEFAULT 'active';
ALTER TABLE bible_characters    ADD COLUMN IF NOT EXISTS stage VARCHAR(16) NOT NULL DEFAULT 'active';
ALTER TABLE bible_relationships ADD COLUMN IF NOT EXISTS stage VARCHAR(16) NOT NULL DEFAULT 'active';
ALTER TABLE bible_factions      ADD COLUMN IF NOT EXISTS stage VARCHAR(16) NOT NULL DEFAULT 'active';
ALTER TABLE bible_locations     ADD COLUMN IF NOT EXISTS stage VARCHAR(16) NOT NULL DEFAULT 'active';
ALTER TABLE bible_items         ADD COLUMN IF NOT EXISTS stage VARCHAR(16) NOT NULL DEFAULT 'active';
ALTER TABLE bible_mysteries     ADD COLUMN IF NOT EXISTS stage VARCHAR(16) NOT NULL DEFAULT 'active';

-- 调度候选查询：按阶段筛选（导演台要「从 inactive 库里挑合适的实体登场」）。
CREATE INDEX IF NOT EXISTS idx_bible_characters_stage  ON bible_characters  (bible_id, stage);
CREATE INDEX IF NOT EXISTS idx_bible_factions_stage    ON bible_factions    (bible_id, stage);
CREATE INDEX IF NOT EXISTS idx_bible_locations_stage   ON bible_locations   (bible_id, stage);
CREATE INDEX IF NOT EXISTS idx_bible_items_stage       ON bible_items       (bible_id, stage);
