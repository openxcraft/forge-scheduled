#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
STATUS=0
for test_file in "$ROOT"/tests/test_*.py; do
    echo "== $test_file"
    if ! FORGE_WORK=$(mktemp -d) python3 "$test_file"; then
        STATUS=1
    fi
done
exit "$STATUS"
