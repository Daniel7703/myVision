#!/usr/bin/env bash
# Validate every active OpenSpec change and main spec.
# Usage: scripts/check-openspec.sh [--strict-archive]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OPENSPEC_BIN="${OPENSPEC_BIN:-openspec}"
STRICT_ARCHIVE=0
if [ "${1:-}" = "--strict-archive" ]; then
  STRICT_ARCHIVE=1
fi

cd "$ROOT"

if ! command -v "$OPENSPEC_BIN" >/dev/null 2>&1; then
  if [ -x /home/peng/.nvm/versions/node/v22.22.3/bin/openspec ]; then
    OPENSPEC_BIN=/home/peng/.nvm/versions/node/v22.22.3/bin/openspec
  else
    echo "openspec CLI not found" >&2
    exit 1
  fi
fi

validate() {
  local kind="$1"
  local name="$2"
  if ! "$OPENSPEC_BIN" validate "$name" --type "$kind" --strict --json >/dev/null; then
    echo "Invalid $kind: $name" >&2
    "$OPENSPEC_BIN" validate "$name" --type "$kind" --strict --json >&2 || true
    return 1
  fi
  echo "OK $kind: $name"
}

mapfile -t changes < <(
  "$OPENSPEC_BIN" list --json |
    python3 -c 'import json,sys; print("\n".join(c["name"] for c in json.load(sys.stdin).get("changes", [])))'
)
mapfile -t specs < <(
  "$OPENSPEC_BIN" list --specs --json |
    python3 -c 'import json,sys; print("\n".join(s["id"] for s in json.load(sys.stdin).get("specs", [])))'
)

failed=0
for change in "${changes[@]}"; do
  [ -n "$change" ] || continue
  validate change "$change" || failed=1
done
for spec in "${specs[@]}"; do
  [ -n "$spec" ] || continue
  validate spec "$spec" || failed=1
done

# Report completed but unarchived changes so maintainers can archive before merge.
python3 - "$STRICT_ARCHIVE" <<'PY' <<< "$("$OPENSPEC_BIN" list --json)"
import json
import sys

strict = sys.argv[1] == "1"
data = json.load(sys.stdin)
pending = [
    change["name"]
    for change in data.get("changes", [])
    if change.get("status") == "complete"
    and change.get("totalTasks", 0) > 0
    and change.get("completedTasks") == change.get("totalTasks")
]
if pending:
    print("Completed changes still active (archive before merge or document the block):")
    for name in pending:
        print(f"  - {name}")
    if strict:
        sys.exit(1)
PY

exit "$failed"
