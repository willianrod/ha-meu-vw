# Meu VW addon — local development helpers (not part of the repo-level automation).
#
#   make test          run the addon pytest suite in $(VENV)
#   make mock          print fixture state + MQTT payloads without connecting
#   make docker-build  build the standalone/addon image from this directory
#
# Override the venv location with VENV=/path/to/venv.

SHELL := /usr/bin/env bash
VENV ?= .venv
PYTHON ?= $(VENV)/bin/python
PIP ?= $(VENV)/bin/pip
IMAGE ?= ha-meu-vw-addon:dev

.PHONY: help venv test mock docker-build clean

help:
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  %-14s %s\n", $$1, $$2}'

venv: $(PYTHON) ## Create the local venv and install dev requirements

$(PYTHON): requirements.txt requirements-dev.txt
	python3 -m venv $(VENV)
	$(PIP) install -q -r requirements-dev.txt
	@touch $(PYTHON)

test: venv ## Run the addon pytest suite from the repository root
	cd .. && PYTHONPATH=addon/app $(abspath $(PYTHON)) -m pytest tests/addon

mock: venv ## Print mock vehicle state and MQTT discovery payloads (no connection)
	PYTHONPATH=app $(PYTHON) -m ha_meu_vw_addon --mock --once

docker-build: ## Build the addon/standalone Docker image
	docker build -t $(IMAGE) .

clean: ## Remove the local venv and pytest cache
	rm -rf $(VENV) .pytest_cache
