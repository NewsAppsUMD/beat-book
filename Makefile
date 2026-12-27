.PHONY: install run dev demo test lint clean help

PYTHON     := python3
VENV       := .venv
VENV_PY    := $(VENV)/bin/python
PIP        := $(VENV)/bin/pip
UVICORN    := $(VENV)/bin/uvicorn
HOST       ?= 127.0.0.1
PORT       := 8000

help:
	@echo "Usage: make <target>"
	@echo ""
	@echo "  install   Create venv and install dependencies"
	@echo "  run       Start the server (production-style, single worker)"
	@echo "  dev       Start the server with auto-reload (development)"
	@echo "  demo      Try the hosted demo on this computer (invite code: test)"
	@echo "  test      Run the test suite (no API calls)"
	@echo "  lint      Run pyflakes on the code, the tests and the evals"
	@echo "  clean     Remove venv, __pycache__, and .cache"

# ── Setup ─────────────────────────────────────────────────────────────────────

install: $(VENV)/bin/activate

# Uses uv when it's installed (several times faster), else pip.
$(VENV)/bin/activate: requirements.txt
	@if command -v uv > /dev/null 2>&1; then \
	  echo "Installing with uv"; \
	  uv venv --seed --allow-existing --python $(PYTHON) $(VENV) && \
	  uv pip install --python $(VENV_PY) --only-binary=:all: --no-binary=langdetect -r requirements.txt; \
	else \
	  $(PYTHON) -m venv $(VENV) && \
	  $(PIP) install --upgrade pip && \
	  $(PIP) install --only-binary=:all: --no-binary=langdetect -r requirements.txt; \
	fi
	@touch $(VENV)/bin/activate
	@echo "✓ Environment ready. Run: make run"

# ── Server ────────────────────────────────────────────────────────────────────

run: $(VENV)/bin/activate
	$(UVICORN) app:app --host $(HOST) --port $(PORT)

dev: $(VENV)/bin/activate
	$(UVICORN) app:app --host $(HOST) --port $(PORT) --reload --reload-exclude output

# The hosted demo as visitors would see it (docs/hosting.md), with its own data
# and the embeddings it uses when hosted. OPENAI_API_KEY comes from .env;
# without one, `make demo DEMO_EMBED=ollama` uses local embeddings.
DEMO_DATA  ?= /tmp/beatbook-demo
DEMO_EMBED ?= openai

demo: $(VENV)/bin/activate
	@echo "Open http://$(HOST):$(PORT) and enter the invite code: test"
	DEMO_MODE=1 INVITE_CODES=test DATA_DIR=$(DEMO_DATA) EMBED_PROVIDER=$(DEMO_EMBED) \
	  $(UVICORN) app:app --host $(HOST) --port $(PORT)

# ── Quality ───────────────────────────────────────────────────────────────────

# pytest and pyflakes are not app dependencies; installed on first use.
$(VENV)/.dev-tools: requirements-dev.txt $(VENV)/bin/activate
	@if command -v uv > /dev/null 2>&1; then \
	  uv pip install --python $(VENV_PY) -r requirements-dev.txt; \
	else \
	  $(PIP) install -r requirements-dev.txt; \
	fi
	@touch $(VENV)/.dev-tools

test: $(VENV)/.dev-tools
	$(VENV_PY) -m pytest tests -q

lint: $(VENV)/.dev-tools
	$(VENV_PY) -m pyflakes *.py beatbook/*.py beatbook/*/*.py tests/*.py evals/*.py

# ── Cleanup ───────────────────────────────────────────────────────────────────

clean:
	rm -rf $(VENV) __pycache__ .cache
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
