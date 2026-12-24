#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_RUN="spreadsheetbench-training"
export DATA_ROOT="${DATA_ROOT:-$ROOT/out/$DATA_RUN}"
export REVIEWS_DIR="${REVIEWS_DIR:-$ROOT/runs/$DATA_RUN}"
export LOCAL_SFT_BENCHMARK=spreadsheetbench
export LOCAL_SFT_SCRIPT_NAME=run_spreadsheetbench_local_sft.sh
export LOCAL_SFT_RUN_PREFIX="${LOCAL_SFT_RUN_PREFIX:-spreadsheetbench-sft}"

exec bash "$ROOT/scripts/run_uspto_local_sft.sh" "$@"
