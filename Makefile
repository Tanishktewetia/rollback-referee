.PHONY: install lint typecheck test check up down seed migrate replay eval e2e sim-up sim sim-load sim-down

install:            ## Install all Python and dashboard dependencies
	uv sync --all-packages
	npm --prefix apps/dashboard install

lint:
	uv run ruff check .
	uv run ruff format --check .

typecheck:
	uv run mypy packages apps/api apps/worker apps/executor eval services sim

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

replay:             ## make replay FIXTURE=revision_regression_01 [ARGS=--duplicate]
	uv run python -m rr_eval.replay $(FIXTURE) $(ARGS)

MODEL ?= replay
eval:               ## make eval [MODEL=replay] [ARGS="--report eval/results/<date>.md"]
	MODEL=$(MODEL) uv run python -m rr_eval.runner $(ARGS)

e2e:                ## browser tests against `make up` with both demo incidents replayed
	uv run python -m rr_eval.replay revision_regression_01
	uv run python -m rr_eval.replay shared_dependency_01
	npm --prefix apps/dashboard run e2e

SIM = docker compose -f sim/docker-compose.yml
sim-up:             ## the simulation lab: replicated referee + simulated Cloud Run region
	$(SIM) up -d --build --wait

sim:                ## make sim [ARGS="--chaos --only bad_canary"]
	uv run python -m rr_sim.director $(ARGS)

sim-load:           ## load and chaos suite; workers on the replayed model
	SIM_MODEL=replay $(SIM) up -d --wait worker
	uv run python -m rr_sim.load $(ARGS)
	$(SIM) up -d --wait worker

sim-down:
	$(SIM) down -v
