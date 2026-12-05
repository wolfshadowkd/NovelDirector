-- 0038: `bible_worlds` 增加独立的世界背景 / 当前表象
--
-- 之前世界只有一段 `core_premise`，投影层把同一句话复制进
-- `background` / `setting` / `summary`，页面和审计都会看到四段一模一样的文字。
-- 现在四个字段各写一件事，必须分开存：
--   core_premise  底层运转逻辑
--   background    历史成因 / 故事开始前的状态
--   setting       当前可见的地理与社会表象
--   summary       面向读者的一句话推介
--
-- 老数据的 `summary` 其实是当年的「世界背景」（`from_legacy_document` 曾把
-- background 写进 summary），本次把它搬回 `background`，避免历史项目出现
-- 「背景为空、推介语却是背景」的错位。

ALTER TABLE bible_worlds ADD COLUMN IF NOT EXISTS background TEXT NOT NULL DEFAULT '';
ALTER TABLE bible_worlds ADD COLUMN IF NOT EXISTS setting    TEXT NOT NULL DEFAULT '';

-- 老数据的 `summary` 有两种来历：
--   1. 真正的「世界背景」——搬回 background；
--   2. 旧投影用 `summary or core_premise` 复制出来的回声——不能搬，否则
--      刚修完「四段一模一样」又立刻制造一组新的复制。
-- 所以只搬「和 core_premise 不同」的那部分，纯回声直接清空。
UPDATE bible_worlds
   SET background = summary,
       summary = NULL
 WHERE COALESCE(background, '') = ''
   AND summary IS NOT NULL
   AND btrim(summary) <> btrim(COALESCE(core_premise, ''));

UPDATE bible_worlds
   SET summary = NULL
 WHERE summary IS NOT NULL
   AND btrim(summary) = btrim(COALESCE(core_premise, ''));
