#!/bin/sh
# The batched '+' form propagates a child failure to find's exit status.
# The per-file ';' form would only change that predicate's truth value.
set -eu
find "${1:-backend/app/hope/static}" -type f -name '*.js' -exec sh -c '
    for path do
        node --check "$path" || exit 1
    done
' sh {} +
