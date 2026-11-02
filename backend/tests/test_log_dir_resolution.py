"""日志目录必须跟着仓库走，不跟着启动目录走。

真实问题：`.env` 里写的是 `LOG_DIR=./logs`，而 `uvicorn` 与 `pytest` 的工作目录
都是 `backend/`，于是日志落到 `backend/logs/`；从仓库根启动又变成 `logs/`。
同一个项目两套日志，日志面板只读其中一份，看问题时永远缺一半。
"""

from __future__ import annotations

from pathlib import Path

from app.core.config import REPO_ROOT, Settings


def test_relative_log_dir_is_anchored_to_repo_root() -> None:
    assert Path(Settings(log_dir="./logs").log_dir) == REPO_ROOT / "logs"


def test_bare_relative_log_dir_is_anchored_to_repo_root() -> None:
    assert Path(Settings(log_dir="logs").log_dir) == REPO_ROOT / "logs"


def test_absolute_log_dir_is_left_alone(tmp_path: Path) -> None:
    target = tmp_path / "somewhere"
    assert Path(Settings(log_dir=str(target)).log_dir) == target
