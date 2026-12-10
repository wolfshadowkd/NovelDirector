#!/usr/bin/env bash
set -e

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

# 1. 确保 .env 存在
if [ ! -f .env ]; then
  echo "📄 未检测到 .env 文件，正在从 .env.example 复制..."
  cp .env.example .env
fi

# 2. 检查并确保 PostgreSQL 数据库就绪 (免 Docker 本地启动 / Docker 兼容)
if pg_isready -h 127.0.0.1 -p 5433 >/dev/null 2>&1; then
  echo "🐘 检测到本地 PostgreSQL (端口 5433) 已经运行中。"
elif [ -x "/opt/homebrew/opt/postgresql@16/bin/pg_ctl" ] && [ -d "/opt/homebrew/var/postgresql@16" ]; then
  echo "🐘 检测到本机 PostgreSQL 16，正在免 Docker 直接启动 (端口 5433)..."
  /opt/homebrew/opt/postgresql@16/bin/pg_ctl \
    -D /opt/homebrew/var/postgresql@16 \
    -l /opt/homebrew/var/postgresql@16/server.log \
    -o "-p 5433 -k /tmp" start
  sleep 1
elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  echo "🐘 检测到 Docker 运行中，正在启动数据库容器 (pgvector/pg16)..."
  docker compose -f infra/compose.yaml up -d db
else
  echo "⚠️ 未检测到 5433 端口的数据库，将直接尝试连接并执行迁移..."
fi

# 3. 检查后端虚拟环境（backend/pyproject.toml 要求 Python >= 3.12）
REQUIRED_PY="3.12"

py_version_ok() {
  "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1
}

find_python() {
  for candidate in python3.14 python3.13 python3.12 python3; do
    if command -v "$candidate" >/dev/null 2>&1 && py_version_ok "$(command -v "$candidate")"; then
      command -v "$candidate"
      return 0
    fi
  done
  return 1
}

if [ -d "backend/.venv" ] && ! py_version_ok "backend/.venv/bin/python"; then
  echo "♻️  现有虚拟环境 Python 版本过低（$(backend/.venv/bin/python --version 2>&1 | sed 's/^Python //')），需要 >= ${REQUIRED_PY}，正在重建..."
  rm -rf backend/.venv
fi

if [ ! -d "backend/.venv" ]; then
  if ! PYTHON_BIN="$(find_python)"; then
    echo ""
    echo "❌ 未找到 Python ${REQUIRED_PY}+ 解释器（当前 python3 为 $(python3 --version 2>&1)）。"
    echo "👉 请先安装 Python ${REQUIRED_PY}+："
    echo "   brew install python@3.12        # 或 python@3.13"
    echo "   安装后重新运行 bash dev.sh（脚本会自动选用 3.12+ 的解释器）。"
    exit 1
  fi
  echo "🐍 使用 $PYTHON_BIN ($($PYTHON_BIN --version 2>&1 | sed 's/^Python //')) 创建后端虚拟环境..."
  "$PYTHON_BIN" -m venv backend/.venv
fi

# 依赖缺失（首次创建或上次安装中断）时补装
if [ ! -x "backend/.venv/bin/uvicorn" ]; then
  echo "📦 安装后端依赖..."
  backend/.venv/bin/pip install -q --upgrade pip
  backend/.venv/bin/pip install -e "backend[dev]"
fi

# 4. 执行数据库迁移
echo "🔄 执行数据库迁移 (Alembic)..."
if ! (cd backend && .venv/bin/alembic upgrade head); then
  echo ""
  echo "❌ 数据库迁移失败：无法连接到数据库。"
  echo "👉 原因排查与解决办法："
  echo "   1. 【推荐】如果安装了 Docker Desktop，请启动 Docker Desktop 应用，然后重新运行 bash dev.sh；"
  echo "   2. 如果使用本机原生 PostgreSQL，请确认 PostgreSQL 16 + pgvector 已在运行，并检查 .env 中的 DATABASE_URL 与端口。"
  exit 1
fi

# 5. 检查前端依赖
if [ ! -d "frontend/node_modules" ]; then
  echo "📦 安装前端依赖..."
  (cd frontend && npm install)
fi

# 6. 同时启动前后端
echo ""
echo "🚀 启动开发服务："
echo "   - 后端 API: http://127.0.0.1:8000 (文档: http://127.0.0.1:8000/docs)"
# 前端实际地址以 vite 启动日志为准：不带 --host 时只监听 localhost，
# 带 --host 时会多打印局域网地址。这里不写死，避免提示与真实监听不符。
if printf '%s\n' "$@" | grep -q -- '--host'; then
  echo "   - 前端页面: http://localhost:5173（已开放局域网，局域网地址见下方 vite 日志）"
else
  echo "   - 前端页面: http://localhost:5173（仅本机；要开放局域网请用 npm run dev -- --host）"
fi
echo "按 Ctrl+C 可同时停止前后端服务。"
echo ""

cleanup() {
  echo ""
  echo "🛑 正在停止前后端服务..."
  kill $(jobs -p) 2>/dev/null || true
  wait 2>/dev/null || true
  echo "✅ 服务已停止。"
}

trap cleanup SIGINT SIGTERM EXIT

# 启动后端
(cd backend && .venv/bin/uvicorn app.main:app --reload --host 127.0.0.1 --port 8000) &

# 启动前端
#
# 参数必须原样转发给 vite：`npm run dev` 在这个仓库里执行的是 `bash dev.sh`，
# 而不是 `vite`。不转发的话，`npm run dev -- --host` 里的 `--host` 只会挂到
# 末尾的 `wait` 上——脚本照旧起一个只绑回环地址的 vite，日志里也照样提示
# 「use --host to expose」，作者会以为参数没生效。
#
# 默认行为保持不变：不带参数时只监听本机。只有显式传 `--host`（或 `--open` 等
# vite 自带参数）才把端口开给局域网——公开 Wi-Fi 下这是有风险的，必须有意识地开。
(cd frontend && npm run dev -- "$@") &

wait
