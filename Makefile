# One command each. Run them from this folder.
PY ?= python3
BIN = .venv/bin

.PHONY: setup run test mcp bench import-astro

setup:  ## make the .venv and install the two dependencies
	$(PY) -m venv .venv
	$(BIN)/pip install --quiet --disable-pip-version-check -r requirements.txt
	@echo "Done. Start the desk with: make run"

run:  ## start the web app (http://127.0.0.1:9090 by default)
	$(BIN)/python desk/server.py

test:  ## offline tests: no request goes to Apple
	$(BIN)/python tests/test_apple_ads.py
	$(BIN)/python tests/test_desk.py
	$(BIN)/python tests/test_import_astro.py
	$(BIN)/python tests/test_mcp.py

mcp:  ## start the MCP server on stdio (your agent normally starts it for you)
	$(BIN)/python mcp_server.py

bench:  ## query timings on synthetic data (100 apps, 3,000 keywords); no request goes to Apple
	$(BIN)/python tests/bench_scale.py

import-astro:  ## import an Astro database: make import-astro FILE=path (no FILE: the one found on this Mac)
	$(BIN)/python -m desk.import_astro $(if $(FILE),"$(FILE)")
