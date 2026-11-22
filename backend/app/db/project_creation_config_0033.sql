-- 0033: 拓宽创作配置字段长度并允许新版枚举 (short_1_5w, chronological_from_zero 等)
ALTER TABLE projects
    ALTER COLUMN pov_mode TYPE VARCHAR(50),
    ALTER COLUMN story_scale TYPE VARCHAR(50),
    ALTER COLUMN opening_style TYPE VARCHAR(50);
