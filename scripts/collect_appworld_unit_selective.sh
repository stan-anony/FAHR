#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

usage() {
    cat <<'USAGE'
Usage:
  bash scripts/collect_appworld_unit_selective.sh smoke [N]
  bash scripts/collect_appworld_unit_selective.sh all
  bash scripts/collect_appworld_unit_selective.sh retry out/<job>/failed_tasks.txt
  bash scripts/collect_appworld_unit_selective.sh process runs/<job>

default: 147 training tasks, DeepSeek teacher high, Qwen3.5-9B high + think, 
40 turns, replacement limit 5, timeout x2, concurrency 4; smoke default 1 tasks; concurrency 1.
automatically after sampling build + finalize, does not train model weights, does not evaluate the test split.
Optional environment variables:
  TEACHER_MODEL / TEACHER_REASONING_EFFORT     default deepseek-v4-pro / high
  STUDENT_MODEL / STUDENT_BASE_URL            default Qwen3.5-9B / http://127.0.0.1:30000/v1
  CONCURRENCY / AGENT_TIMEOUT_MULTIPLIER      default 4 / 2
  MAX_TURNS / MAX_REPLACEMENTS / MAX_RETRIES   default 40 / 5 / 2
  REWARD_THRESHOLD / MIN_INTERNALIZE_TRIALS   default 0 / 1
  STUDENT_HARNESS_BANK / CAPABILITY_CATALOG    optional source bank / prevalidated capability catalog
  STUDENT_MAX_COMPLETION_TOKENS               unset by default
  SKIP_DOMAIN_PROMPT                         default 0
  SKIP_PROCESS                               default 0; 1 sampling only
  FINALIZE                                   default 1; 0 only generates raw pruning
  FINALIZER_MODEL / FINALIZER_REASONING_EFFORT defaults to the sampling teacher
  FINALIZER_MAX_ROUNDS                        default 3
  FINALIZER_MAX_ADDED_UNITS                   default 5
  FINALIZER_MAX_ADDED_TEXT_CHARS              default 2048
  JOB_NAME / PY / BUILD_DIR                   new job name / project Python / new build directory

process does not require Docker, can resume with the same parameters finalize; refuse reuse if existing artifact sources or build parameters differ.
USAGE
}

MODE="${1:-smoke}"
case "$MODE" in
    --help|-h) usage; exit 0 ;;
    smoke|all|retry|process) ;;
    *) usage >&2; exit 2 ;;
esac
PY="${PY:-$(command -v python)}"
[[ -x "$PY" ]] || { echo "Unavailable project Python: $PY" >&2; exit 1; }
export PATH="$ROOT/.venv/bin:$PATH"
export PYTHONPATH="$ROOT:$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
for flag in FINALIZE SKIP_PROCESS SKIP_DOMAIN_PROMPT; do
    value="${!flag:-}"
    [[ -z "$value" || "$value" == 0 || "$value" == 1 ]] || { echo "$flag must be 0/1" >&2; exit 2; }
done

load_env() {
    [[ -f "$ROOT/.env" ]] || { echo "missing project .env" >&2; return 1; }
    set -a
    source "$ROOT/.env"
    set +a
    : "${GATEWAY_API_KEY:?Missing GATEWAY_API_KEY}"
}

process() {
    local job_dir="$1" job output catalog finalizer_model finalizer_reasoning
    job_dir="$(cd "$job_dir" && pwd)"
    job="$(basename "$job_dir")"
    output="${BUILD_DIR:-$ROOT/out/$job}"
    catalog="$("$PY" - "$job_dir" "$ROOT/data/appworld-harbor/split_train147.txt" <<'PY'
import json, sys
from pathlib import Path
root, split = map(Path, sys.argv[1:])
result = json.loads((root / 'result.json').read_text())
if not result.get('finished_at'):
    sys.exit('sampling has not finished, cannot postprocess')
config = json.loads((root / 'config.json').read_text())
agents = config.get('agents', [])
if len(agents) != 1 or agents[0]['name'] != 'envs.appworld.online_capability_agent:OnlineCapabilityAppWorldAgent':
    sys.exit('only supports AppWorld online fine-grained sampling; use the original script for coarse-grained sampling')
tasks = [t for ds in config['datasets'] for t in ds['task_names']]
if not tasks or len(tasks) != len(set(tasks)) or not set(tasks) <= set(split.read_text().split()):
    sys.exit('is not AppWorld training split sampling')
print(agents[0]['kwargs']['student_capability_catalog'])
PY
)"
    if [[ ! -e "$output" ]]; then
        "$PY" -u "$ROOT/scripts/run_online_selective.py" build \
            --catalog "$catalog" --trials "$job_dir" --output "$output" \
            --reward-threshold "${REWARD_THRESHOLD:-0}" \
            --min-internalize-trials "${MIN_INTERNALIZE_TRIALS:-1}"
    fi
    "$PY" - "$job_dir" "$output" "$catalog" "${REWARD_THRESHOLD:-0}" "${MIN_INTERNALIZE_TRIALS:-1}" <<'PY'
import json, sys
from pathlib import Path
from fahr.capability_bank import digest
root, output, catalog = map(Path, sys.argv[1:4])
report = json.loads((output / 'selection_report.json').read_text())
if Path(report['source_run']).resolve() != root or report['catalog_sha256'] != digest(json.loads(catalog.read_text())):
    sys.exit('existing output sources do not match, refusing to overwrite; Set a new BUILD_DIR')
if report['reward_threshold'] != float(sys.argv[4]) or report['min_internalize_trials'] != int(sys.argv[5]):
    sys.exit('existing build parameters do not match; Set a new BUILD_DIR')
for name in ('baseline.jsonl', 'selective.jsonl', 'deploy_bank/manifest.json'):
    if not (output / name).is_file():
        sys.exit(f'existing build is incomplete: {name}; preserve existing files and set a new BUILD_DIR')
print(f"training sessions: {report['training_sessions']}; internalization candidates: {len(report['internalized_candidate_unit_ids'])}; retain: {len(report['retained_unit_ids'])}")
print(f"training data: {output / 'selective.jsonl'}; raw h_R: {output / 'deploy_bank'}")
config = json.loads((root / 'config.json').read_text())
expected = {task for dataset in config['datasets'] for task in dataset['task_names']}
valid = set()
for path in root.glob('*/result.json'):
    try:
        result = json.loads(path.read_text())
    except (OSError, ValueError):
        continue
    task = str(result.get('task_name') or path.parent.name.split('__')[0]).split('/')[-1]
    rewards = (result.get('verifier_result') or {}).get('rewards') or {}
    if not result.get('exception_info') and rewards.get('reward') is not None:
        valid.add(task)
failed_path = output / 'failed_tasks.txt'
failed_path.write_text(''.join(task + '\n' for task in sorted(expected - valid)))
print(f"Failed or missing tasks: {len(expected - valid)}; retry list: {failed_path}")
PY
    if [[ "${FINALIZE:-1}" == 1 ]]; then
        load_env
        finalizer_model="${FINALIZER_MODEL:-$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["agents"][0]["kwargs"]["teacher_model"])' "$job_dir/config.json")}"
        finalizer_reasoning="${FINALIZER_REASONING_EFFORT:-$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["agents"][0]["kwargs"]["teacher_reasoning_effort"])' "$job_dir/config.json")}"
        "$PY" -u "$ROOT/scripts/run_online_selective.py" finalize \
            --catalog "$catalog" --report "$output/selection_report.json" \
            --output "$output/finalized-minimal" --teacher-provider gateway \
            --teacher-model "$finalizer_model" --teacher-reasoning-effort "$finalizer_reasoning" \
            --max-rounds "${FINALIZER_MAX_ROUNDS:-3}" \
            --max-added-units "${FINALIZER_MAX_ADDED_UNITS:-5}" \
            --max-added-text-chars "${FINALIZER_MAX_ADDED_TEXT_CHARS:-2048}" --resume
        echo "final h_R: $output/finalized-minimal/deploy_bank"
    fi
}

if [[ "$MODE" == process ]]; then
    [[ $# == 2 && -d "$2" ]] || { usage >&2; exit 2; }
    process "$2"
    exit 0
fi
if [[ "$MODE" == all && $# != 1 ]] || [[ "$MODE" == smoke && $# -gt 2 ]] || [[ "$MODE" == retry && $# != 2 ]]; then
    usage >&2
    exit 2
fi

load_env
command -v docker >/dev/null || { echo "Missing Docker" >&2; exit 1; }
[[ -x "$ROOT/.venv/bin/harbor" ]] || { echo "Missing .venv/bin/harbor" >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo "Cannot connect to Docker daemon" >&2; exit 1; }
docker buildx version >/dev/null 2>&1 || { echo "Missing Docker Buildx" >&2; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "Missing Docker Compose v2" >&2; exit 1; }
for role in client world verifier; do
    docker image inspect "fahr-appworld-$role:v2" >/dev/null 2>&1 || {
        echo "Missing image fahr-appworld-$role:v2; build first AppWorld image" >&2; exit 1;
    }
done

mkdir -p "$ROOT/out"
TASKS_FILE="$(mktemp "$ROOT/out/appworld-unit-tasks.XXXXXX")"
trap 'rm -f -- "$TASKS_FILE"' EXIT
"$PY" - "$ROOT/data/appworld-harbor/split_train147.txt" "$MODE" "${2:-1}" "$TASKS_FILE" <<'PY'
import sys
from pathlib import Path
split, mode, count, output = sys.argv[1:]
tasks = Path(split).read_text().split()
if len(tasks) != len(set(tasks)) or len(tasks) != 147:
    sys.exit('training split must contain 147 distinct tasks')
if mode == 'smoke':
    if not count.isdigit() or not 1 <= int(count) <= 147:
        sys.exit('smoke N must be in 1..147')
    tasks = tasks[:int(count)]
elif mode == 'retry':
    requested = Path(count).read_text().split()
    if not requested or len(requested) != len(set(requested)) or not set(requested) <= set(tasks):
        sys.exit('Retry tasks must be a nonempty, unique subset of the training split')
    tasks = requested
Path(output).write_text(''.join(t + '\n' for t in tasks))
print(f'sample training tasks: {len(tasks)}')
PY

teacher="${TEACHER_MODEL:-deepseek-v4-pro}"
reasoning="${TEACHER_REASONING_EFFORT:-high}"
model_tag="${teacher//[^[:alnum:]._-]/-}"
job="${JOB_NAME:-appworld-unit-${model_tag}-${reasoning}-${MODE}-$(date +%Y%m%d-%H%M%S)}"
[[ "$(basename "$job")" == "$job" && "$job" != . && "$job" != .. ]] || { echo "JOB_NAME must be a directory name" >&2; exit 2; }
[[ ! -e "$ROOT/runs/$job" && ! -e "$ROOT/out/$job" && ! -e "$ROOT/out/$job-inputs" ]] || {
    echo "task directory already exists, use a new JOB_NAME" >&2; exit 1;
}
concurrency="${CONCURRENCY:-4}"
if [[ "$MODE" == smoke ]]; then concurrency="${CONCURRENCY:-1}"; fi
optional=()
if [[ -n "${CAPABILITY_CATALOG:-}" ]]; then optional+=(--catalog "$CAPABILITY_CATALOG"); fi
if [[ -n "${STUDENT_MAX_COMPLETION_TOKENS:-}" ]]; then optional+=(--student-max-completion-tokens "$STUDENT_MAX_COMPLETION_TOKENS"); fi
if [[ "${SKIP_DOMAIN_PROMPT:-0}" == 1 ]]; then optional+=(--skip-domain-prompt); fi

echo "JOB=$job; concurrency=$concurrency; results=$ROOT/runs/$job"
status=0
"$PY" -u "$ROOT/scripts/run_online_selective.py" collect appworld \
    --bank "${STUDENT_HARNESS_BANK:-$ROOT/harness_bank/appworld_student}" \
    --tasks-file "$TASKS_FILE" --count all --concurrency "$concurrency" \
    --student-model "openai:${STUDENT_MODEL:-Qwen3.5-9B}" \
    --student-base-url "${STUDENT_BASE_URL:-http://127.0.0.1:30000/v1}" \
    --student-reasoning-effort high --student-reasoning-prefill think \
    --teacher-provider gateway --teacher-model "$teacher" --teacher-reasoning-effort "$reasoning" \
    --student-max-turns "${MAX_TURNS:-40}" --max-replacements-per-trial "${MAX_REPLACEMENTS:-5}" \
    --max-retries "${MAX_RETRIES:-2}" --agent-timeout-multiplier "${AGENT_TIMEOUT_MULTIPLIER:-2}" \
    --job-name "$job" "${optional[@]}" || status=$?
if [[ "${SKIP_PROCESS:-0}" == 1 ]]; then
    echo "sampling finished only, not built or finalize.exit code=$status; results=$ROOT/runs/$job"
    exit "$status"
fi
[[ -f "$ROOT/runs/$job/result.json" ]] || { echo "sampling exit code $status, no results yet, please check logs" >&2; exit 1; }
if [[ "$status" != 0 ]]; then echo "sampling exit code $status, check completed results and attempt postprocessing" >&2; fi
process "$ROOT/runs/$job"
