.DEFAULT_GOAL := help
PYTHON ?= python3
VENV   ?= .venv

# Prefer the project venv, fall back to PATH so the same targets work in CI.
BIN = $(if $(wildcard $(VENV)/bin/python),$(VENV)/bin/,)

.PHONY: help
help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

$(VENV)/bin/python:
	$(PYTHON) -m venv $(VENV)

.PHONY: install
install: $(VENV)/bin/python ## Install the package and dev tooling into .venv
	$(VENV)/bin/pip install --upgrade pip
	$(VENV)/bin/pip install -e ".[dev]"

.PHONY: install-live
install-live: install ## Also install the Nubra SDK for a real capture
	$(VENV)/bin/pip install -e ".[live]"

.PHONY: lint
lint: ## Run ruff and mypy
	$(BIN)ruff check src tests
	$(BIN)ruff format --check src tests
	$(BIN)mypy

.PHONY: format
format: ## Auto-format and fix what ruff can
	$(BIN)ruff format src tests
	$(BIN)ruff check --fix src tests

.PHONY: test
test: ## Run the test suite
	$(BIN)pytest

.PHONY: check
check: lint test ## Lint and test — what CI runs

.PHONY: dry-run
dry-run: ## Resolve and print the universe without fetching (needs the live SDK + creds)
	$(BIN)nubra-capture --dry-run

.PHONY: run
run: ## Start today's capture (needs the live SDK + creds)
	$(BIN)nubra-capture

.PHONY: clean
clean: ## Remove build artefacts and caches
	rm -rf build dist *.egg-info src/*.egg-info
	rm -rf .pytest_cache .ruff_cache .mypy_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
