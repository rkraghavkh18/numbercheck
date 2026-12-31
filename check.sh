#!/bin/sh
# Everything that must pass before a commit, side by side.
cd "$(dirname "$0")" || exit 1
out=$(mktemp -d)
uv run -q ruff check . > "$out/lint" 2>&1 & lint=$!
uv run -q ruff format --check . > "$out/format" 2>&1 & format=$!
uv run -q mypy > "$out/types" 2>&1 & types=$!
uv run -q pytest -n "${WORKERS:-8}" --dist worksteal --durations=8 "$@" > "$out/tests" 2>&1 & tests=$!
failed=0
for step in lint:$lint format:$format types:$types tests:$tests; do
  if wait "${step#*:}"; then echo "ok      ${step%:*}"; else
    echo "FAILED  ${step%:*}"; failed=1; grep -E "^(E  |FAILED|ERROR)|error|Error|would reformat" "$out/${step%:*}" | cut -c1-220 | head -40
  fi
done
tail -1 "$out/tests"
rm -r "$out"
exit $failed
