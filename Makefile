# Developer shortcuts. `make` (or `make help`) lists the targets.
#
# Overrides (on the command line or in the environment):
#   G19_CORE=<path>/IE421-G19-ADSB/core   decoder sources, if the submodule is not checked out
#   PYTHON=python3.12                     interpreter for tests
#   BUILD_DIR=converter/build             CMake build directory
#   ARCHIVE=<capture.tar.gz|.dat>         input for `make pipeline`

PYTHON      ?= python3
BUILD_DIR   ?= converter/build
BUILD_TYPE  ?= Release
JOBS        ?= $(shell nproc 2>/dev/null || echo 2)
CLANG_FORMAT ?= clang-format
CXX_SOURCES := $(wildcard converter/src/*.cpp converter/src/*.hpp converter/tests/*.cpp)

# Only pass -DG19_CORE when it is set, so CMake's own default (the
# external/IE421-G19-ADSB submodule, else a sibling clone) applies otherwise.
CMAKE_ARGS := -DCMAKE_BUILD_TYPE=$(BUILD_TYPE)
ifneq ($(strip $(G19_CORE)),)
CMAKE_ARGS += -DG19_CORE=$(G19_CORE)
endif

.DEFAULT_GOAL := help
.PHONY: help build test lint fmt-check clean pipeline

help: ## list targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-z-]+:.*## / {printf "  %-10s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

build: ## configure and build the converter (beast2parquet, make_encounter)
	cmake -S converter -B $(BUILD_DIR) $(CMAKE_ARGS)
	cmake --build $(BUILD_DIR) -j$(JOBS)

test: build ## build, then run the pytest suite
	$(PYTHON) -m pytest -q

lint: ## ruff check on all Python code
	ruff check .

fmt-check: ## report clang-format differences in converter/ (advisory, changes nothing)
	$(CLANG_FORMAT) --dry-run $(CXX_SOURCES)

clean: ## remove the CMake build directory and Python caches
	rm -rf $(BUILD_DIR) .pytest_cache .ruff_cache
	find . -path ./external -prune -o -name __pycache__ -type d -prune -exec rm -rf {} +

pipeline: ## convert + load + rank a capture: make pipeline ARCHIVE=<file> [OUT=<dir>] [NO_DB=1]
	@test -n "$(ARCHIVE)" || { echo "usage: make pipeline ARCHIVE=<capture.tar.gz|.dat> [OUT=<dir>] [NO_DB=1]"; exit 2; }
	G19_CORE="$(G19_CORE)" tools/run_pipeline.sh "$(ARCHIVE)" $(OUT) $(if $(NO_DB),--no-db)
