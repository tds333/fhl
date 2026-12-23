.DEFAULT_GOAL := help
SRC_DIR = ./src
PY_VERSIONS = 3.15 3.15t
export UV_MANAGED_PYTHON ?= 1

##@ Build
.PHONY: build
build: ## Build wheel and source distribution
	uv build

.PHONY: bundle
bundle: ## Build the single-file standalone CLI executable (dist/fhl)
	sh packaging/bundle-cli.sh

.PHONY: docs
docs: ## Build documentation
	uv run --isolated --locked --group docs zensical build

.PHONY: docs-serve
docs-serve: ## Serve documentation locally
	uv run --isolated --locked --group docs zensical serve

##@ Quality
.PHONY: test-cov
test-cov: ## Run tests with coverage
	uv run pytest --cov-report=term-missing --cov-config=pyproject.toml --cov=src

.PHONY: lint
lint: ## Run code checks
	uvx ruff check src tests

.PHONY: type-check
type-check: ## Run code type checks
	uvx ty check src tests

.PHONY: test
test: ## Run the test suite in parallel with pytest-xdist
	uv run --no-sync pytest -q

.PHONY: test-all
test-all: ## Run all tests on all Python versions in PY_VERSIONS sequentially
	@status=0; \
	for py_v in $(PY_VERSIONS); do \
		echo "==> Python $$py_v"; \
		uv run --isolated -p $$py_v --with-editable . --group dev pytest -q || status=1; \
	done; \
	exit $$status

##@ Utility
.PHONY: clean
clean: ## Delete temporary build and test files
	find . \( -path ./.git -o -path ./.venv \) -prune -o -type d \( -name __pycache__ -o -name .pytest_cache -o -name .ruff_cache -o -name .ty_cache \) -prune -exec rm -rf {} +
	rm -rf build dist test-results htmlcov src/*.egg-info
	rm -f .coverage

.PHONY: install
install: install-uv ## Install the development environment
	uv sync --group dev

.PHONY: install-uv
install-uv: ## Install uv
	@command -v uv >/dev/null 2>&1 || curl -LsSf https://astral.sh/uv/install.sh | sh

.PHONY: update-uv
update-uv: ## Update uv
	uv self update

.PHONY: update-lock
update-lock: ## Update lockfile
	uv lock --upgrade

.PHONY: update-fhl
update-fhl: ## Reinstall the editable fhl package to refresh its dynamic version metadata
	uv sync --reinstall-package fhl

.PHONY: update-model-metadata
update-model-metadata: ## Refresh the bundled models.dev model metadata snapshot
	uv run python scripts/model-metadata.py

.PHONY: help
help: ## Display this help
	@awk 'BEGIN {FS = ":.*##"; printf "\nUsage:\n  make <target>\033[36m\033[0m\n"} /^[a-zA-Z_-]+:.*?##/ { printf "  \033[36m%-15s\033[0m %s\n", $$1, $$2 } /^##@/ { printf "\n\033[1m%s\033[0m\n", substr($$0, 5) } ' $(MAKEFILE_LIST)
