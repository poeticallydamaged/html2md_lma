# Convenience targets. Everything runs inside .venv; run `make venv` first
# (or let each target bootstrap it for you).

VENV ?= .venv
PY := $(VENV)/bin/python
ifeq ($(OS),Windows_NT)
PY := $(VENV)/Scripts/python.exe
endif

.DEFAULT_GOAL := help
.PHONY: help venv install app test test-converter test-ui lint format build clean

help:  ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

venv:  ## Create .venv and install dev dependencies
	./scripts/bootstrap.sh

install: venv  ## Alias for venv

app:  ## Run the desktop app
	./scripts/run.sh

test: test-converter test-ui  ## Run every test

test-converter:  ## Conversion pipeline tests (no Qt needed)
	./scripts/run.sh -m unittest -v test_converter.py

test-ui:  ## Qt/worker tests (headless)
	QT_QPA_PLATFORM=offscreen HTML2MD_REQUIRE_QT=1 ./scripts/run.sh -m unittest -v test_ui.py

lint:  ## Lint and format check
	./scripts/run.sh -m ruff check --select F,E9,I,UP,B,ARG,SIM,C4,PIE,RET,RSE --ignore ARG002,ARG005 .
	./scripts/run.sh -m ruff format --check .

format:  ## Auto-format the code
	./scripts/run.sh -m ruff format .

build:  ## Build the standalone executable with PyInstaller
	./scripts/run.sh -m PyInstaller --windowed --onefile --name HTML2MD --noconfirm --clean main.py

clean:  ## Remove build artefacts and caches
	rm -rf build dist *.spec __pycache__ .ruff_cache .pytest_cache
