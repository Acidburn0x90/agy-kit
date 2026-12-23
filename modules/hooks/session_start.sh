#!/usr/bin/env bash
# SessionStart hook: inject living project task digest and health warnings.
set -euo pipefail

export PYTHONDONTWRITEBYTECODE=1

INPUT=""
if [ ! -t 0 ]; then
  INPUT="$(cat || true)"
fi

WORKSPACE_DIR=""
if [ -n "$INPUT" ] && command -v jq >/dev/null 2>&1; then
  WORKSPACE_DIR="$(printf '%s' "$INPUT" | jq -r '.workspacePaths[0] // empty' 2>/dev/null || true)"
fi
if [ -z "$WORKSPACE_DIR" ]; then
  WORKSPACE_DIR="$PWD"
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TASK_SCRIPT="${SCRIPT_DIR}/task_state_sync.py"
MEM_SCRIPT="${SCRIPT_DIR}/update_memory.py"
DRIFT_SCRIPT="${SCRIPT_DIR}/directives_check.py"

TMPDIR_SESSION="$(mktemp -d)"
chmod 0700 "$TMPDIR_SESSION"
trap 'rm -rf "$TMPDIR_SESSION"' EXIT

run_check() {
  local idx="$1"
  shift
  timeout 3 "$@" > "$TMPDIR_SESSION/$idx" 2>/dev/null || true
}

PIDS=()
if [ -f "$TASK_SCRIPT" ]; then
  run_check 01 python3 -B "$TASK_SCRIPT" digest "$WORKSPACE_DIR" &
  PIDS+=($!)
fi
if [ -f "$MEM_SCRIPT" ]; then
  run_check 02 python3 -B "$MEM_SCRIPT" --quiet-check &
  PIDS+=($!)
fi
if [ -f "$DRIFT_SCRIPT" ]; then
  run_check 03 python3 -B "$DRIFT_SCRIPT" --quiet-check &
  PIDS+=($!)
fi

if [ "${#PIDS[@]}" -gt 0 ]; then
  for pid in "${PIDS[@]}"; do
    wait "$pid" || true
  done
fi

LINES=()
for f in "$TMPDIR_SESSION"/*; do
  [ -f "$f" ] || continue
  content="$(cat "$f")"
  if [ -n "$content" ]; then
    LINES+=("$content")
  fi
done

if [ "${#LINES[@]}" -gt 0 ] && command -v jq >/dev/null 2>&1; then
  combined="$(printf '%s\n' "${LINES[@]}")"
  jq -n --arg msg "$combined" '{
    injectSteps: [
      {
        systemMessage: {
          systemMessage: $msg
        }
      }
    ]
  }'
else
  printf '{}\n'
fi
