.PHONY: install lint type test check eval eval-live run zip verify-zip

VENV ?= .venv
BIN := $(VENV)/bin

install:
	uv sync --frozen

lint:
	$(BIN)/ruff check src tests mcp_servers evals
	$(BIN)/ruff format --check src tests mcp_servers evals

type:
	$(BIN)/mypy

test:
	$(BIN)/pytest -q

check: lint type test

eval:
	$(BIN)/python -m evals.runner.cli --provider fake

eval-live:
	$(BIN)/python -m evals.runner.cli --provider litellm --live-report --include-sweep

run:
	$(BIN)/python -m aiplatform.cli seed-demo
	$(BIN)/uvicorn aiplatform.bootstrap:build_app --factory --host 127.0.0.1 --port 8000

zip:
	bash scripts/make_zip.sh

verify-zip:
	bash scripts/verify_zip.sh
