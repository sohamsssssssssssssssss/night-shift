#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
plan=${1:-night-plan.json}
id=$(date -u +%Y%m%d-%H%M%S)
dir="$PWD/runs/$id"
mkdir "$dir"
printf 'Run: %s\nResume: npm --prefix crew run night -- --resume runs/%s\n' "$id" "$id"
export NIGHTSHIFT_RUN_ID="$id"
unset NIGHTSHIFT_OUTPUT_ROOT
exec caffeinate -dimsu npm --prefix crew run night -- --plan "$plan" >>"$dir/stdout.log" 2>&1
