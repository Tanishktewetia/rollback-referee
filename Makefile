.PHONY: install lint typecheck test up down migrate replay eval

install:            ## Install all Python and dashboard dependencies
	uv sync --all-packages
	npm --prefix apps/dashboard install

lint:
	uv run ruff check .
	uv run ruff format --check .

typecheck:
	uv run mypy packages apps/api apps/worker apps/executor eval services

test:
	uv run pytest

up:
	docker compose up -d

down:
	docker compose down

migrate:
	uv run --env-file .env alembic upgrade head

replay:             ## make replay FIXTURE=revision_regression_01
	@echo "TODO(week 2): post fixtures/$(FIXTURE)/alert.json and point telemetry at it"

eval:               ## make eval MODEL=replay
	@echo "TODO(week 4): uv run python -m rr_eval.runner"
