#!/bin/sh
# Fast checks for an isolated clone. Keep versions, gate coverage and paths in the Makefile.
set -eu
repo_root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
cd "$repo_root"
exec make --keep-going check gates test-smoke
