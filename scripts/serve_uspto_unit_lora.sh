#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if (( $# < 1 )); then
    echo "Usage: bash scripts/serve_uspto_unit_lora.sh /path/to/train/dir [SGLang parameters...]" >&2
    exit 2
fi
TRAIN_DIR="$1"
shift
[[ -d "$TRAIN_DIR" ]] || { echo "training directory does not exist: $TRAIN_DIR" >&2; exit 1; }
TRAIN_DIR="$(cd "$TRAIN_DIR" && pwd)"
export BASE_MODEL_PATH="${BASE_MODEL_PATH:-$ROOT/models/Qwen3.5-9B}"
export ADAPTER_PATH="${ADAPTER_PATH:-$TRAIN_DIR/checkpoints/final_adapter}"
export MERGED_MODEL_PATH="${MERGED_MODEL_PATH:-$TRAIN_DIR/merged_hf}"
export CUDA_VISIBLE_DEVICES="${CUDA_VISIBLE_DEVICES:-2,3}"
export TP_SIZE="${TP_SIZE:-2}"
export CONTEXT_LENGTH="${CONTEXT_LENGTH:-65536}"
export PORT="${PORT:-30001}"
export SERVED_MODEL_NAME="${SERVED_MODEL_NAME:-uspto-lora}"
exec bash "$ROOT/scripts/serve_uspto_lora.sh" "$@"
