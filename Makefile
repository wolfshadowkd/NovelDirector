.PHONY: dev up down test lint clean

# 一键启动完整开发环境 (数据库 + 迁移 + 后端 + 前端)
dev:
	@bash dev.sh

# 启动 Docker 数据库
up:
	docker compose -f infra/compose.yaml up -d db

# 停止 Docker 数据库
down:
	docker compose -f infra/compose.yaml down

# 运行后端单元测试
test:
	cd backend && .venv/bin/python -m pytest -q

# 后端静态检查与前端类型检查
lint:
	cd backend && .venv/bin/python -m ruff check app tests
	cd frontend && npx tsc -b

# 构建前端产物
build:
	cd frontend && npm run build
