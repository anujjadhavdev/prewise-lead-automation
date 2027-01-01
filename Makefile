PYTHON ?= .venv/bin/python

.PHONY: format lint typecheck test test-unit test-regression render-prompts check

render-prompts:
	$(PYTHON) -m backend.scripts.render_prompts

format:
	$(PYTHON) -m black src/backend tests
	$(PYTHON) -m ruff check --fix src/backend tests

lint:
	$(PYTHON) -m ruff check src/backend tests
	$(PYTHON) -m black --check src/backend tests

typecheck:
	$(PYTHON) -m mypy src/backend tests

test-unit:
	$(PYTHON) -m pytest -m "not regression"

test-regression:
	$(PYTHON) -m pytest -m regression

test:
	$(PYTHON) -m pytest

check: lint typecheck test
