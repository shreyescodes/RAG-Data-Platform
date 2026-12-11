.DEFAULT_GOAL := help
.PHONY: help install dev-backend dev-frontend migrate seed index lint format typecheck \
        test test-backend test-frontend test-e2e eval eval-offline eval-retrieval eval-hallucination \
        check check-training bench-local docker-up docker-up-ollama docker-down clean

BACKEND  := cd backend &&
FRONTEND := cd frontend &&
TRAINING := cd training &&
# Mac-only packages (MLX) are installed on macOS only; Linux runs the tests without them.
TRAINING_EXTRAS := $(if $(filter Darwin,$(shell uname -s)),--extra mac,)
BENCH_SERVER ?= mlx_lm

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-15s\033[0m %s\n", $$1, $$2}'

install: ## Install backend (dev) and frontend dependencies, and git hooks
	$(BACKEND) pip install torch --index-url https://download.pytorch.org/whl/cpu
	$(BACKEND) pip install -r requirements-dev.txt
	$(FRONTEND) npm ci
	pre-commit install

dev-backend: ## Run the API with auto-reload on :8000
	$(BACKEND) uvicorn app.main:app --reload --port 8000

dev-frontend: ## Run the Vite dev server on :5173 (proxies /api to :8000)
	$(FRONTEND) npm run dev

migrate: ## Apply database migrations
	$(BACKEND) alembic upgrade head

seed: ## Load real market data and SEC 13F fund holdings, then index the schema
	$(BACKEND) python -m app.cli seed

index: ## Rebuild the schema vector index
	$(BACKEND) python -m app.cli index-schema

lint: ## Lint backend and frontend
	$(BACKEND) ruff check . && ruff format --check .
	$(FRONTEND) npm run lint

format: ## Auto-format the backend
	$(BACKEND) ruff check --fix . && ruff format .

typecheck: ## Static type-check the backend
	$(BACKEND) mypy

test-backend: ## Run backend tests with coverage
	$(BACKEND) pytest --cov

test-frontend: ## Run frontend tests
	$(FRONTEND) npm test

test-e2e: ## Playwright browser tests against a production build (mocked API)
	cd frontend && npx playwright test

test: test-backend test-frontend ## Run all tests

eval: ## Score the live pipeline on eval/cases.json (needs seeded DB + an LLM)
	$(BACKEND) python -m eval.run

eval-retrieval: ## Dense vs hybrid (vs reranked) schema search (local models, no DB or LLM)
	$(BACKEND) python -m eval.retrieval

eval-hallucination: ## Hallucination detector on labelled claims (no DB or LLM)
	$(BACKEND) python -m eval.hallucination

eval-offline: eval-retrieval eval-hallucination ## Every evaluation that needs no database or LLM

check-training: ## Lint, type-check and test training/ (uv; no GPU needed)
	$(TRAINING) uv run --locked $(TRAINING_EXTRAS) ruff check . && uv run ruff format --check .
	$(TRAINING) uv run --locked $(TRAINING_EXTRAS) mypy
	$(TRAINING) uv run --locked $(TRAINING_EXTRAS) pytest

bench-local: ## Benchmark the base models on this Mac, plugged in (needs a seeded DB)
	$(TRAINING) uv sync --locked --extra mac
	$(TRAINING) uv run python -m bench.prepare
	$(TRAINING) uv run python -m bench.gguf
	$(TRAINING) uv run python -m bench.checks
	$(TRAINING) uv run python -m bench.runner stack
	$(TRAINING) uv run python -m bench.runner prompts
	$(TRAINING) uv run python -m bench.runner run --server $(BENCH_SERVER) --runs 3
	$(TRAINING) uv run python -m bench.aggregate --server $(BENCH_SERVER)

check: lint typecheck test check-training ## Everything CI runs (except Docker builds)

docker-up: ## Build and start the full stack
	docker compose up -d --build

docker-up-ollama: ## Full stack plus a GPU Ollama server (LLM_BASE_URL=http://ollama:11434/v1)
	docker compose --profile ollama up -d --build

docker-down: ## Stop the stack (data volumes are kept)
	docker compose down

clean: ## Remove caches and build output
	find . -type d \( -name __pycache__ -o -name .pytest_cache -o -name .mypy_cache -o -name .ruff_cache \) -prune -exec rm -rf {} +
	rm -rf backend/.coverage backend/coverage.xml frontend/dist frontend/coverage
