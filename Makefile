.PHONY: test test-smoke lint readme check setup-check gates

# uv is preferred when present (deps fetched ephemerally); otherwise the
# commands are assumed to be installed on PATH / in the active venv.
UV := $(shell command -v uv 2>/dev/null)
ifdef UV
PYTEST = uv run --no-project --with "pytest==9.2.0" scripts/run_tests.sh
RUFF   = uv run --no-project --with "ruff==0.17.6" ruff
else
PYTEST = scripts/run_tests.sh
RUFF   = ruff
endif

LINT_PATHS = mcs/ tests/ hermes_plugin/ adapters/ lineworks_adapter/ mcs_standalone/ integration/ ci/ scripts/ deployment/ conftest.py

test:           ## run the full test suite
	$(PYTEST)

test-smoke:     ## quick checks for an isolated clone
	$(PYTEST) tests/core/test_numeric_predicate_boundaries.py tests/core/test_ledger_durability_order.py \
		tests/core/test_bounded_http_late_result.py tests/core/test_maintenance_root.py \
		tests/core/test_shared_text_contract.py -q -p no:cacheprovider

lint:           ## ruff lint (same rule set as CI, via pyproject.toml)
	$(RUFF) check $(LINT_PATHS)

readme:         ## regenerate README's generated block (DEVELOPMENT.md: main-sync on main)
	python3 scripts/development/update_readme.py

check:          ## lint + readme drift check (PR-gate equivalent)
	$(RUFF) check $(LINT_PATHS) && python3 scripts/development/update_readme.py --check && python3 scripts/development/readme_release.py --check && python3 scripts/development/check_drug_master_bundle.py

gates:          ## incident-derived static gates + dev-record coverage
	@tmp=$$(mktemp -d); trap 'rm -rf "$$tmp"' EXIT INT TERM; \
	python3 ci/gates.py >"$$tmp/1" 2>&1 & p1=$$!; \
	python3 ci/mine_gates.py --check >"$$tmp/2" 2>&1 & p2=$$!; \
	python3 ci/local_chat_script_manifest.py >"$$tmp/3" 2>&1 & p3=$$!; \
	python3 ci/import_graph.py --check-cycles >/dev/null 2>"$$tmp/4" & p4=$$!; \
	rc=0; \
	wait $$p1 || rc=$$?; cat "$$tmp/1"; \
	wait $$p2 || rc=$$?; cat "$$tmp/2"; \
	wait $$p3 || rc=$$?; cat "$$tmp/3"; \
	wait $$p4 || rc=$$?; cat "$$tmp/4" >&2; \
	exit $$rc

setup-check:    ## verify the live machine's required conditions
	python3 mcs/ops/mcs_setup.py check
