#!/usr/bin/env bash
# Rejects files and commit messages that match a pattern in the private companion repository. The
# list stays out of this repository because publishing it would reveal the terms it protects.
set -euo pipefail

terms="${PRIVATE_TERMS_FILE:-$HOME/code/home-ops-private/blocked-terms.txt}"

if [[ ! -s "$terms" ]]; then
    if [[ -n "${CI:-}" ]]; then
        echo "Private term list is not available in CI; skipping."
        exit 0
    fi
    echo "ERROR: $terms is missing or empty. Clone home-ops-private to ~/code."
    exit 1
fi

# A blank pattern would match every line.
patterns=$(grep -vE '^[[:space:]]*(#|$)' "$terms")

status=0
matches=$(grep -HniE -f <(printf '%s\n' "$patterns") -- "$@") || status=$?

case "$status" in
    0)
        echo "$matches"
        echo "ERROR: Private term detected. See Public Content in AGENTS.md."
        exit 1
        ;;
    1) exit 0 ;;
    *) exit "$status" ;;
esac
