#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="${1:-one}"
STUDENT_BASE_URL="${STUDENT_BASE_URL:-http://127.0.0.1:30000/v1}"
STUDENT_REASONING_PREFILL="${STUDENT_REASONING_PREFILL:-think}"
STUDENT_MAX_COMPLETION_TOKENS="${STUDENT_MAX_COMPLETION_TOKENS:-}"
if [[ -n "$STUDENT_MAX_COMPLETION_TOKENS" ]] && { [[ ! "$STUDENT_MAX_COMPLETION_TOKENS" =~ ^[1-9][0-9]*$ ]] || (( STUDENT_MAX_COMPLETION_TOKENS > 65536 )); }; then
    echo "STUDENT_MAX_COMPLETION_TOKENS must be 1 to 65536 positive integer" >&2
    exit 2
fi
completion_args=()
if [[ -n "$STUDENT_MAX_COMPLETION_TOKENS" ]]; then
    completion_args=(--student-max-completion-tokens "$STUDENT_MAX_COMPLETION_TOKENS")
fi

if [[ "$STUDENT_REASONING_PREFILL" != "none" && "$STUDENT_REASONING_PREFILL" != "think" ]]; then
    echo "STUDENT_REASONING_PREFILL must be none or think" >&2
    exit 2
fi
if [[ $# -gt 2 || ( "$MODE" != "one" && "$MODE" != "all" ) ]]; then
    echo "Usage: bash scripts/eval_uspto_baseline.sh [one|all] [modelID]" >&2
    exit 2
fi
ROLLOUT_CMD=(uv run fahr)
RUNNER_PROGRAM=uv
if [[ -n "${EVAL_PYTHON:-}" ]]; then
    RUNNER_PROGRAM="$EVAL_PYTHON"
    ROLLOUT_CMD=("$EVAL_PYTHON" -m fahr.cli)
    export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
fi
for program in docker curl python3 "$RUNNER_PROGRAM"; do
    if ! command -v "$program" >/dev/null 2>&1; then
        echo "Missing command: $program" >&2
        exit 1
    fi
done
if ! docker info >/dev/null 2>&1; then
    echo "Cannot connect to Docker daemon; run where you can use Harbor run in an environment with." >&2
    exit 1
fi
if ! docker image inspect uspto-env:1.0 >/dev/null 2>&1; then
    echo "Missing image uspto-env:1.0; first use the current Docker daemon build the image." >&2
    exit 1
fi

models="$(curl --fail --silent --show-error --max-time 15 "${STUDENT_BASE_URL%/}/models")"
if [[ -n "${2:-}" ]]; then
    model_id="$2"
else
    model_id="$(printf '%s' "$models" | python3 -c '
import json
import sys
try:
    models = json.load(sys.stdin)["data"]
    ids = [item["id"] for item in models if isinstance(item, dict) and isinstance(item.get("id"), str)]
except (ValueError, KeyError, TypeError) as exc:
    sys.exit(f"Cannot parse /v1/models response: {exc}")
if len(ids) != 1:
    sys.exit(f"found {len(ids)} models, specify the model at the end of the command ID: {ids}")
print(ids[0])
')"
fi

cd "$ROOT"
student_harness_args=()
harness_name="baseline"
if [[ -n "${STUDENT_HARNESS_DIR:-}" ]]; then
    if [[ ! -f "$STUDENT_HARNESS_DIR/manifest.json" ]]; then
        echo "Cannot find student harness manifest: $STUDENT_HARNESS_DIR/manifest.json" >&2
        exit 1
    fi
    student_harness_args=(--student-harness-dir "$(cd "$STUDENT_HARNESS_DIR" && pwd)")
    harness_name="${STUDENT_HARNESS_LABEL:-hstar}"
    if [[ ! "$harness_name" =~ ^[a-zA-Z0-9_-]+$ ]]; then
        echo "STUDENT_HARNESS_LABEL may only contain letters, digits, underscores, or hyphens" >&2
        exit 2
    fi
fi
if [[ ! -f .env ]]; then
    : > .env
    echo "Created an empty .env (passthrough evaluation does not require teacher API Key)."
fi
TASKS_FILE="$(mktemp /tmp/uspto-baseline-tasks.XXXXXX)"
trap 'rm -f -- "$TASKS_FILE"' EXIT
if [[ "$MODE" == "one" ]]; then
    printf 'uspto-test-000\n' > "$TASKS_FILE"
    concurrency=1
else
    for i in $(seq 0 99); do
        printf 'uspto-test-%03d\n' "$i"
    done > "$TASKS_FILE"
    concurrency=4
fi
job_prefix="${EVAL_JOB_PREFIX:-uspto-${harness_name}}"
[[ "$job_prefix" =~ ^[a-zA-Z0-9_-]+$ ]] || { echo "EVAL_JOB_PREFIX may only contain letters, digits, underscores, or hyphens" >&2; exit 2; }
job="${job_prefix}-${MODE}-$(date +%Y%m%d-%H%M%S)"
echo "Student model: $model_id"
echo "Student endpoint: $STUDENT_BASE_URL"
echo "student harness: ${STUDENT_HARNESS_DIR:-minimal h}"
echo "Evaluation tasks: $MODE; Results directory: $ROOT/runs/$job"

"${ROLLOUT_CMD[@]}" run-rollout \
    --dataset "$ROOT/data/uspto" \
    --components "$ROOT/harness_bank/uspto" \
    --tasks-file "$TASKS_FILE" \
    --attempts 1 --concurrency "$concurrency" \
    --student-model "openai:${model_id}" \
    --student-base-url "$STUDENT_BASE_URL" \
    --student-reasoning-effort high \
    --student-reasoning-prefill "$STUDENT_REASONING_PREFILL" \
    "${completion_args[@]}" \
    "${student_harness_args[@]}" \
    --teacher-provider passthrough \
    --teacher-model none \
    --teacher-reasoning-effort none \
    --job-name "$job" \
    --output-dir "$ROOT/runs"
