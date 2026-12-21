#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $(uname -s) == Darwin && ${NIGHTSHIFT_ALLOW_BATTERY:-0} != 1 ]]; then
    if ! pmset -g batt | grep -q 'AC Power'; then
        echo 'Plug in the charger and keep the lid open' >&2
        exit 1
    fi
fi
plan=${1:-night-plan.json}
id=$(date -u +%Y%m%d-%H%M%S)
dir="$PWD/runs/$id"
mkdir "$dir"
printf 'Run: %s\nResume: npm --prefix crew run night -- --resume runs/%s\n' "$id" "$id"
export NIGHTSHIFT_RUN_ID="$id"
unset NIGHTSHIFT_OUTPUT_ROOT
exec caffeinate -dimsu npm --prefix crew run night -- --plan "$plan" >>"$dir/stdout.log" 2>&1
