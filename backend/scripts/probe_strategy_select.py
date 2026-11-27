"""真模型探针：选完策略后，场景方案到底出不出得来、三案是不是真的不同。

2026-11-26 的线上事故：`POST /execution/strategy/select` 返回 422（119 秒），
页面停在"选策略"那一屏。日志里策略其实已经写进 checkpoint 了，只是随后的
选项生成被 `validate_matrix` 判「三案同构」打回两次，整个请求跟着失败。

这个脚本复现那条路径：真的调模型，真的过校验器，把每案的 cost_id 打出来。
用法：
    .venv/bin/python scripts/probe_strategy_select.py <project_id> <chapter_id>
"""

from __future__ import annotations

import asyncio
import sys

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.services import chapter_execution as ce
from app.services.director_v3 import _available_cost_ids
from app.services.story_pressure import build_l2_block


async def main(project_id: str, chapter_id: str) -> int:
    engine = create_async_engine(settings.database_url, echo=False)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        ctx = await ce.get_or_create_execution_context(session, project_id, chapter_id)
        print(f"策略来源: {ctx.strategy_source}  回合: {ctx.current_turn}/{ctx.estimated_turns}")
        print(f"已有选项: {len(ctx.current_options)}")

        cp = None
        try:
            raw = ce._EXECUTION_STATE_CACHE.get(f"{project_id}:{chapter_id}") or {}
            cp = await ce._chapter_pressure_for(raw, session, project_id, None)
        except Exception as exc:  # noqa: BLE001
            print(f"（取压力包失败，跳过 L2 检查：{exc}）")

        if cp is not None:
            print("\n--- 本回合的牌 ---")
            print(build_l2_block(cp, None))
            print(f"\n可用代价 id: {_available_cost_ids(cp)}")

        print("\n--- 调模型生成三个方案 ---")
        try:
            options = await ce.generate_director_turn_options(session, project_id, chapter_id)
        except Exception as exc:  # noqa: BLE001
            print(f"❌ 失败: {type(exc).__name__}: {exc}")
            await engine.dispose()
            return 1

        for opt in options:
            paid = getattr(opt, "cost_paid", None)
            print(
                f"  {opt.option_id}  strategy={opt.strategy_type:<20} "
                f"cost_id={getattr(paid, 'cost_id', '')!r:<12} "
                f"irreversible={getattr(paid, 'irreversible', None)}  {opt.title}"
            )

        from app.services.chapter_strategy import validate_option_divergence

        errs = validate_option_divergence(list(options))
        print(f"\n同构校验: {'通过' if not errs else '不通过'}")
        for e in errs:
            print(f"  - {e}")

    await engine.dispose()
    return 0 if not errs else 2


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(__doc__)
        raise SystemExit(64)
    raise SystemExit(asyncio.run(main(sys.argv[1], sys.argv[2])))
