#!/usr/bin/env bash
set -euo pipefail

ROOT="${1:-.}"

PATTERN='("?(birthDate|weight|height|latitude|longitude|userName|userData|userSleep|vo2MaxRunning|vo2MaxCycling|lactateThreshold(Speed|HeartRate)?|activityId)"?[[:space:]]*[:=])'

if command -v rg >/dev/null 2>&1; then
  matches="$(
    rg --line-number --ignore-case --glob '*.md' --glob '*.txt' --glob '*.json' \
      --glob '*.jsonl' --glob '*.http' --glob '*.sh' --glob '*.toml' \
      --glob '!scripts/check-private-output.sh' --glob '!**/tests/**' \
      --glob '!.git/**' --glob '!.venv/**' --glob '!**/__pycache__/**' \
      --glob '!*.egg-info/**' --glob '!.pytest_cache/**' --glob '!.ruff_cache/**' \
      "$PATTERN" "$ROOT" || true
  )"
elif command -v python3 >/dev/null 2>&1; then
  matches="$(
    python3 - "$ROOT" "$PATTERN" <<'PY'
import pathlib
import re
import sys

root = pathlib.Path(sys.argv[1])
pattern = re.compile(sys.argv[2].replace("[[:space:]]", r"\s"), re.IGNORECASE)
exts = {".md", ".txt", ".json", ".jsonl", ".http", ".sh", ".toml"}
skip_dirs = {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", "tests"}

for path in sorted(root.rglob("*")):
    if not path.is_file() or path.suffix not in exts:
        continue
    rel = path.relative_to(root)
    if rel == pathlib.Path("scripts/check-private-output.sh"):
        continue
    if any(part in skip_dirs or part.endswith(".egg-info") for part in rel.parts[:-1]):
        continue
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        continue
    for lineno, line in enumerate(lines, start=1):
        if pattern.search(line):
            print(f"{path}:{lineno}:{line}")
PY
  )"
else
  echo "error: rg or python3 is required for private Garmin data scanning" >&2
  exit 2
fi

if [[ -n "$matches" ]]; then
  cat >&2 <<'EOF'
Potential private Garmin data found in durable output surfaces.

Do not keep raw Garmin profile, health, activity, or account payloads in docs,
scripts, examples, or other durable text. Replace the payload with a safe
summary, synthetic fixture, or a connection-only result such as {"ok": true}.

Matches:
EOF
  echo "$matches" >&2
  exit 1
fi

echo "No private Garmin output patterns found."
