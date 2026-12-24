#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if (( $# != 0 )); then
    echo "Usage: OUTPUT_DIR=/new/train/dir bash scripts/run_uspto_unit_lora.sh" >&2
    exit 2
fi
DATA_RUN=uspto-training
export SOURCE_DATA="${SOURCE_DATA:-$ROOT/out/$DATA_RUN/selective.jsonl}"
export REVIEWS_DIR="${REVIEWS_DIR:-$ROOT/runs/$DATA_RUN}"
export BASE_FOLDER="${BASE_FOLDER:-$ROOT/models}"
export HF_MODEL_DIR="${HF_MODEL_DIR:-$BASE_FOLDER/Qwen3.5-9B}"
export CUDA_VISIBLE_DEVICES="${CUDA_VISIBLE_DEVICES:-2,3}"
export SEED="${SEED:-42}"
export REVIEW_MASK_MODE="${REVIEW_MASK_MODE:-all_replacements}"
export SKIP_INVALID_SESSIONS="${SKIP_INVALID_SESSIONS:-1}"
export LOCAL_SFT_BENCHMARK=uspto
export LOCAL_SFT_SCRIPT_NAME=run_uspto_unit_lora.sh
export LOCAL_SFT_RUN_PREFIX=uspto-sft
export OUTPUT_DIR="${OUTPUT_DIR:-$ROOT/runs/train/uspto-sft-selective-lora-${REVIEW_MASK_MODE}-seed${SEED}-$(date +%Y%m%d-%H%M%S)}"

if [[ -z "${TOOLS_FROM_REQUEST:-}" ]]; then
    shopt -s nullglob
    requests=("$REVIEWS_DIR"/*/agent/student_model_requests.jsonl)
    (( ${#requests[@]} > 0 )) || { echo "missing sampling tool schema; Set TOOLS_FROM_REQUEST or check REVIEWS_DIR: $REVIEWS_DIR" >&2; exit 1; }
    export TOOLS_FROM_REQUEST="${requests[0]}"
fi
[[ -s "$TOOLS_FROM_REQUEST" ]] || { echo "tool-schema request log is missing or empty: $TOOLS_FROM_REQUEST" >&2; exit 1; }
echo "new unit data: $SOURCE_DATA; Tool schema: $TOOLS_FROM_REQUEST; output: $OUTPUT_DIR"
exec bash "$ROOT/scripts/run_uspto_local_sft.sh" lora selective
