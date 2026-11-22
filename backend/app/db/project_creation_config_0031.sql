-- 0031: 项目级创作配置字段 (Project Creation Config)
-- 在 projects 表中增加 pov_mode, story_scale, chapter_word_target, opening_style，
-- 并补充 platform_profiles 中的种子平台记录。

ALTER TABLE projects
    ADD COLUMN IF NOT EXISTS pov_mode VARCHAR(20) NOT NULL DEFAULT 'third_limited',
    ADD COLUMN IF NOT EXISTS story_scale VARCHAR(20) NOT NULL DEFAULT 'long',
    ADD COLUMN IF NOT EXISTS chapter_word_target INTEGER NOT NULL DEFAULT 2500,
    ADD COLUMN IF NOT EXISTS opening_style VARCHAR(20) NOT NULL DEFAULT 'auto';

-- 回填已有项目的 word_count_target（若为 NULL）
UPDATE projects
SET word_count_target = 800000
WHERE word_count_target IS NULL;

-- 补齐常用平台，避免前端选择后出现外键约束违规
INSERT INTO platform_profiles (id, name, chapter_word_min, chapter_word_max, hook_min_score,
        emotion_fit_min, review_pass_score, pacing_gap_words, water_gap_words, ooc_similarity_min, extra_rules)
VALUES
    ('faloo', '飞卢小说', 2000, 2500, 7.5, 75, 75, 800, 1200, 0.65, '{
        "daily_words_suggest": [6000, 10000],
        "golden_three": {"first_conflict_within_chars": 300, "hook_ch1_required": true, "first_payoff_by_chapter": 1},
        "payoff_density": "per_chapter_min_2",
        "dialogue_ratio": [0.40, 0.60],
        "director_weights": {"emotion": 1.3, "pacing": 1.4},
        "narrative_style": "极快节奏、开局爆点、高密度正反馈、强刺激",
        "title_max_chars": 20, "blurb_max_chars": 150,
        "content_scale": "standard, 通用敏感词硬校验"
    }'::jsonb),
    ('jjwxc', '晋江文学城', 3000, 4000, 6.5, 70, 70, 1500, 2000, 0.60, '{
        "daily_words_suggest": [3000, 6000],
        "golden_three": {"first_conflict_within_chars": 1000, "hook_ch1_required": false, "first_payoff_by_chapter": 5},
        "payoff_density": "per_3chapters_min_1",
        "dialogue_ratio": [0.35, 0.55],
        "director_weights": {"character_arc": 1.3, "emotion": 1.25},
        "narrative_style": "重人物心理互动、感情线拉扯细腻、世界观氛围感强",
        "title_max_chars": 25, "blurb_max_chars": 300,
        "content_scale": "standard, 晋江绿网规范"
    }'::jsonb),
    ('zhihu', '知乎故事/盐选', 3000, 5000, 8.0, 75, 75, 1200, 1600, 0.65, '{
        "daily_words_suggest": [3000, 5000],
        "golden_three": {"first_conflict_within_chars": 400, "hook_ch1_required": true, "first_payoff_by_chapter": 1},
        "payoff_density": "per_chapter_min_1",
        "dialogue_ratio": [0.30, 0.50],
        "director_weights": {"hook": 1.4, "reversal": 1.3},
        "narrative_style": "第一人称真实感、高反转、悬念前置、紧凑干练",
        "title_max_chars": 30, "blurb_max_chars": 200,
        "content_scale": "standard, 通用规范"
    }'::jsonb)
ON CONFLICT (id) DO NOTHING;
