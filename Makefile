.PHONY: install lint typecheck test check up down seed migrate replay eval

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

check: lint typecheck test   ## Everything CI runs

up:                 ## Build and start the local stack, then register the demo service
	docker compose up -d --build --wait
	docker compose exec -T api python -m rr_api.cli seed

down:
	docker compose down

seed:
	uv run --env-file .env python -m rr_api.cli seed

migrate:
	uv run --env-file .env alembic upgrade head

replay:             ## make replay FIXTURE=revision_regression_01
	@echo "TODO(week 2): post fixtures/$(FIXTURE)/alert.json and point telemetry at it"

eval:               ## make eval MODEL=replay
	@echo "TODO(week 4): uv run python -m rr_eval.runner"
