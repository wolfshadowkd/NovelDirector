from __future__ import annotations

import os
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = ROOT.parent

# Canonical file is <repo>/.env; backend/.env remains supported as a local
# override for developers who only work inside backend/. Later files win.
ENV_FILES = (str(REPO_ROOT / ".env"), str(ROOT / ".env"))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ENV_FILES, extra="ignore")

    app_name: str = "NovelDirector"
    app_env: str = "dev"
    auth_mode: str = "dev"  # dev | prod
    jwt_secret: str = ""
    dev_user_id: str = "00000000-0000-0000-0000-000000000001"
    database_url: str = "postgresql+asyncpg://sean@127.0.0.1:5433/noveldirector"
    database_url_sync: str = "postgresql+psycopg2://sean@127.0.0.1:5433/noveldirector"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    log_level: str = "INFO"
    log_dir: str = str(REPO_ROOT / "logs")
    max_delta_items: int = 50
    # Cost guardrails (PRD cost breaker / SYSTEM_ARCHITECTURE §10).
    max_render_rounds: int = 2  # extra render rounds allowed per Beat
    max_chapter_rerenders: int = 4  # chapter-level re-render rounds before tripping
    # FR-DIR-06：每章 5 次、每场 2 次（PRD 原文数字，之前实现写成 4）。
    max_rerolls_per_chapter: int = 5  # chapter-level option re-roll budget
    max_rerolls_per_scene: int = 2  # scene-level option re-roll budget
    # 降级选项能不能被提交进正典。默认不允许：模板选项可以看（否则模型挂掉时
    # 界面全空），但不能静默变成故事事实——这与 `finalize` 拒绝降级正文是同一条
    # 原则（「降级可以，不可逆的那一步必须被拦住」）。
    # 模型不可用时请「换一批」重试，或走自定义输入。
    # 设 DIRECTOR_BLOCK_TEMPLATE_COMMIT=0 可放宽（离线演示用）。
    director_block_template_commit: bool = True
    snapshot_every_versions: int = 20
    # FR-DIR-07：试演超时先降级显示摘要，不阻塞确认流程。
    preview_timeout_seconds: float = 20.0
    # 试演结果缓存时长。试演不落库（FR-DIR-07），这里只是进程内缓存，
    # 目的是不让同一个选项被反复预演三次（评审 §2.1：84 秒）。
    preview_cache_seconds: float = 600.0

    # --- FR-DIR-14 偏航软提示的判据阈值（可调，不需要改代码） ---
    # 偏离点占比达到 drift_ratio 才提示。默认 0.5：3 项里 1 项偏离（0.33）属于正常
    # 创作，一半以上都在规划外才值得提醒。阈值调低会让提示变多（假阳性上升），
    # 调高会让真偏离被漏掉——标定方法见 docs/architecture/DECISIONS.md ADR-018。
    drift_ratio: float = 0.5
    # 字面重合判定阈值（字符二元组覆盖率）。0.6 是「换个说法但说的是同一件事」的
    # 经验分界；新建实体没有名字可对，用 0.9 的严格阈值避免误判为计划内。
    drift_match_threshold: float = 0.6
    drift_new_entity_threshold: float = 0.9
    # 小分母兜底：可判定的条目数少于 drift_min_items 时，比例阈值没有分辨率
    # （2 项里 1 项偏离就是 0.5，刚好压线）。此时除非全部偏离，否则要求至少
    # drift_min_off_plan 条，避免「1 条真偏离 + 1 条其它」被判成「一半在规划外」。
    drift_min_items: int = 3
    drift_min_off_plan: int = 2

    # --- v4.0 质量闸门开关（可回滚，见改造方案 §12 Sprint 1 回滚点） ---
    # Bible 未闭合（缺力量体系代价/谜题答案/地点势力/道具外观）时，禁止生成 Genesis。
    # 关掉即回到 v3.0 行为：Bible 有多少空白都放行，正文现编。
    bible_gate_enforce: bool = True
    # 开篇三章契约的结构校验（W1–W4 槽位）。关掉即回到"模型自述已达标"的旧行为。
    opening_gate_enabled: bool = True

    # --- 摘要先行（Narrator v3.1，可回滚） ---
    # 开：逐回合只产出 300~500 字场景摘要 + 3~6 个 beat，正文在整章末尾**一次**渲染。
    # 关：回到逐回合渲染 600~1000 字正文的旧行为。
    #
    # 为什么开：逐回合渲染时，一次 500 秒的渲染跑完才发现闸门不过，整章重来；
    # 而"Turn2 已经捡了表、Turn3 又捡一次"的串台，根源是正文太长、每次调用只看得到
    # 部分上文。摘要短到可以全量喂给下一回合，正文一次性成稿时全部 beat 同时在
    # 上下文里，道具与动作的连续性由模型自己盯住。
    # 设 CHAPTER_SUMMARY_FIRST=0 可退回旧链路做 A/B 对比。
    chapter_summary_first: bool = True

    # --- 章节策略层（P2 / P3，默认关闭） ---
    # 开：章节开写之前先生成 3 组章节策略（本章目标 / 核心冲突 / 锚点 / 场景功能位 /
    #     钩子指向），作者选定后才有第一批场景选项。
    # 关：跳过策略选择，直接用蓝图派生的默认策略（S0），开章即进第一回合的
    #     行动选项。
    #
    # 为什么默认关（2026-12-12 决定，日志 d61184d1 / d31e9d9b 为证）：
    # 1. **假分化**：蓝图已经把本章的 waypoints 与 exit_hook 定死，策略层只能在
    #    这组硬约束里换措辞。实测三套策略的 anchor_ids 全部塞满 wp_1_1~wp_1_3、
    #    hook_target 全部收在同一个画面上——作者选的是"米饭/面条/饺子"，最后都得
    #    咽下同一碗面。
    # 2. **越权改设定**：为了硬凑差异，模型把不属于本章场地的压力牌（盐仓过秤房）
    #    和不属于当前人数的描述（全队）搬进第 1 章。
    # 3. **剧透式交互**：开写前就把"本章结束时丢了什么、付哪个 cost_id"摊给作者，
    #    与"身临其境自己走出结局"的玩法相反。
    # 4. **白花一次调用**：建书 93 秒 + 策略 57 秒，换来一份与蓝图同构的三选一。
    #
    # 真正的分化应该发生在第一回合的**行动**上（硬闯 / 交涉 / 险中求变），
    # 那由 `director_v3` 从 `scene_affordances` 直接产出，不需要这一层。
    # 保留开关是为了将来给"先定整章写法再写"的传统模式用，那时顺序要反过来：
    # 先出策略、再按选中的策略组装局面，而不是先定死局面再编策略。
    chapter_strategy_enabled: bool = False

    # --- LLM / Model Gateway Configuration ---
    # Provider: "fake" | "local" | "openai_compatible"
    llm_provider: str = "omlx"
    # Local model endpoint (Ollama / vLLM / LM Studio / LocalAI default OpenAI-compatible port)
    llm_base_url: str = "http://127.0.0.1:8888/v1"
    llm_api_key: str = "sean"
    llm_model: str = "Qwen3.6-35B-A3B-MXFP4-CRACK-MTP"
    # Optional node-specific overrides
    llm_director_model: str = ""
    llm_actor_model: str = ""
    llm_narrator_model: str = ""
    llm_reviewer_model: str = ""
    llm_timeout: float = 60.0
    llm_temperature: float = 0.7
    llm_max_tokens: int = 16384
    # When local model is unavailable or encounters error, gracefully fallback to fake
    llm_fallback_to_fake: bool = True

    @field_validator("log_dir", mode="after")
    @classmethod
    def _anchor_log_dir(cls, value: str) -> str:
        """相对路径一律按仓库根目录解析，而不是启动进程的工作目录。

        `LOG_DIR=./logs` 曾经跟着 cwd 走：uvicorn 在 `backend/` 下启动就写
        `backend/logs/`，在仓库根启动就写 `logs/`，于是同一个项目会出现两套
        日志目录，日志面板还只读其中一份。日志属于整个仓库，不属于启动目录。
        需要真正的 cwd 语义时传绝对路径即可。
        """
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = REPO_ROOT / path
        return str(path)

    @property
    def sync_database_url(self) -> str:
        return os.getenv("DATABASE_URL_SYNC", self.database_url_sync)

    @property
    def async_database_url(self) -> str:
        return os.getenv("DATABASE_URL", self.database_url)

    @property
    def cors_origin_list(self) -> list[str]:
        return [x.strip() for x in self.cors_origins.split(",") if x.strip()]


settings = Settings()
