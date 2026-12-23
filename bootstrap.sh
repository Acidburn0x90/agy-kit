#!/usr/bin/env bash
# bootstrap.sh — POSIX/bash entrypoint for agy-kit bare-Linux installer.
# Strict stream separation: structured output on stdout, logs on stderr.
set -euo pipefail

export PYTHONDONTWRITEBYTECODE=1

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if ! command -v python3 >/dev/null 2>&1; then
  printf '[agy-kit] error: python3 (>= 3.11) is required but was not found on PATH.\n' >&2
  exit 2
fi

export PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -B -S -m agy_kit --repo-root "$REPO_ROOT" "$@"
