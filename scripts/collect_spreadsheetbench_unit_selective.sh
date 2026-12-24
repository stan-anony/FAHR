#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

usage() {
    cat <<'USAGE'
Usage:
  bash scripts/collect_spreadsheetbench_unit_selective.sh smoke [N]
  bash scripts/collect_spreadsheetbench_unit_selective.sh all
  bash scripts/collect_spreadsheetbench_unit_selective.sh retry out/<job>/failed_tasks.txt
  bash scripts/collect_spreadsheetbench_unit_selective.sh process runs/<job>

default: DeepSeek teacher high, student high + think, agent timeout x2, 
full run 300 training tasks; concurrency 12, smoke default 3 tasks; concurrency 2.
Optional environment variables:
  TEACHER_MODEL / TEACHER_REASONING_EFFORT   default deepseek-v4-pro / high
  STUDENT_MODEL / STUDENT_BASE_URL          default Qwen3.5-9B / http://127.0.0.1:30000/v1
  CONCURRENCY                              full run/retry default 12
  AGENT_TIMEOUT_MULTIPLIER                  default 2
  MAX_TURNS / MAX_REPLACEMENTS / MAX_RETRIES default 40 / 5 / 2
  REWARD_THRESHOLD / MIN_INTERNALIZE_TRIALS default 0 / 1
  STUDENT_HARNESS_BANK / CAPABILITY_CATALOG  optional source bank / prevalidated capability catalog
  STUDENT_MAX_COMPLETION_TOKENS             unset by default
  JOB_NAME / PY                            new task name / project Python
  FINALIZE                                 default 1; 0 only generates the raw pruned control
  SKIP_PROCESS                             default 0; 1 sampling only, do not build after completion or finalize
  FINALIZER_MODEL / FINALIZER_REASONING_EFFORT defaults to the sampling teacher settings
  FINALIZER_MAX_ROUNDS                      default 3
  FINALIZER_MAX_ADDED_UNITS                  default 3
  FINALIZER_MAX_ADDED_TEXT_CHARS             default 1024
  SKIP_DOMAIN_PROMPT                        default 0

automatically build after sampling baseline.jsonl, selective.jsonl, selection_report.json, 
deploy_bank, failed_tasks.txt, and finalized-minimal/deploy_bank.
does not train model weights, existing runs are not overwritten; process postprocessing can be resumed.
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
[[ "${FINALIZE:-1}" == 0 || "${FINALIZE:-1}" == 1 ]] || { echo "FINALIZE must be 0/1" >&2; exit 2; }
[[ "${SKIP_PROCESS:-0}" == 0 || "${SKIP_PROCESS:-0}" == 1 ]] || { echo "SKIP_PROCESS must be 0/1" >&2; exit 2; }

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
    output="$ROOT/out/$job"
    catalog="$("$PY" - "$job_dir" "$ROOT/data/spreadsheetbench-verified/splits.json" <<'PY'
import json, sys
from pathlib import Path
root, split = map(Path, sys.argv[1:])
result = json.loads((root / 'result.json').read_text())
if not result.get('finished_at'):
    sys.exit('sampling has not finished, cannot postprocess')
config = json.loads((root / 'config.json').read_text())
agent = config['agents'][0]
if agent['name'] != 'fahr.online_capability:OnlineCapabilityAgent':
    sys.exit('only online fine-grained sampling is supported; use the original script for coarse-grained sampling')
tasks = [t for ds in config['datasets'] for t in ds['task_names']]
if not tasks or not set(tasks) <= set(json.loads(split.read_text())['train']):
    sys.exit('is not SpreadsheetBench training split sampling')
print(agent['kwargs']['student_capability_catalog'])
PY
)"
    if [[ ! -e "$output" ]]; then
        "$PY" -u "$ROOT/scripts/run_online_selective.py" build \
            --catalog "$catalog" --trials "$job_dir" --output "$output" \
            --reward-threshold "${REWARD_THRESHOLD:-0}" \
            --min-internalize-trials "${MIN_INTERNALIZE_TRIALS:-1}"
    fi
    "$PY" - "$job_dir" "$output" "$catalog" <<'PY'
import json, sys
from pathlib import Path
from fahr.capability_bank import digest
from fahr.capability_trajectories import canonical_task_id
root, output, catalog = map(Path, sys.argv[1:])
report = json.loads((output / 'selection_report.json').read_text())
if Path(report['source_run']).resolve() != root or report['catalog_sha256'] != digest(json.loads(catalog.read_text())):
    sys.exit('existing output sources do not match, refusing to overwrite')
for name in ('baseline.jsonl', 'selective.jsonl', 'deploy_bank/manifest.json'):
    if not (output / name).is_file():
        sys.exit(f'existing build is incomplete: {name}; preserve existing files and use a new build directory')
config = json.loads((root / 'config.json').read_text())
expected = {t for ds in config['datasets'] for t in ds['task_names']}
seen, failed = set(), set()
for path in root.glob('*/result.json'):
    data = json.loads(path.read_text())
    task = canonical_task_id((data.get('task_name') or path.parent.name.split('__')[0]).split('/')[-1], 'spreadsheetbench')
    if task not in expected:
        continue
    seen.add(task)
    reward = ((data.get('verifier_result') or {}).get('rewards') or {}).get('reward')
    if data.get('exception_info') or reward is None:
        failed.add(task)
failed.update(expected - seen)
text = ''.join(t + '\n' for t in sorted(failed))
path = output / 'failed_tasks.txt'
if path.exists():
    if path.read_text() != text:
        sys.exit('failed task list has changed, refusing to overwrite')
else:
    with path.open('x') as handle:
        handle.write(text)
print(f"training sessions: {report['training_sessions']}; internalization candidates: {len(report['internalized_candidate_unit_ids'])}; retain: {len(report['retained_unit_ids'])}")
print(f"failed tasks: {len(failed)}; list: {path}")
print(f"training data: {output / 'selective.jsonl'}; raw pruning: {output / 'deploy_bank'}")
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
            --max-added-units "${FINALIZER_MAX_ADDED_UNITS:-3}" \
            --max-added-text-chars "${FINALIZER_MAX_ADDED_TEXT_CHARS:-1024}" --resume
        echo "final h_R: $output/finalized-minimal/deploy_bank"
    fi
}

if [[ "$MODE" == process ]]; then
    [[ -d "${2:-}" ]] || { usage >&2; exit 2; }
    process "$2"
    exit 0
fi

load_env
for program in docker; do
    command -v "$program" >/dev/null || { echo "Missing command: $program" >&2; exit 1; }
done
[[ -x "$ROOT/.venv/bin/harbor" ]] || { echo "Missing .venv/bin/harbor" >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo "Cannot connect to Docker" >&2; exit 1; }
docker buildx version >/dev/null 2>&1 || { echo "Missing Docker Buildx" >&2; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "Missing Docker Compose v2" >&2; exit 1; }
docker image inspect ssb-lo-base:1 >/dev/null 2>&1 || { echo "Missing ssb-lo-base:1 image" >&2; exit 1; }

mkdir -p "$ROOT/out"
TASKS_FILE="$(mktemp "$ROOT/out/ssb-unit-tasks.XXXXXX")"
trap 'rm -f -- "$TASKS_FILE"' EXIT
"$PY" - "$ROOT/data/spreadsheetbench-verified/splits.json" "$MODE" "${2:-3}" "$TASKS_FILE" <<'PY'
import json, sys
from pathlib import Path
split, mode, argument, output = sys.argv[1:]
train = json.loads(Path(split).read_text())['train']
if len(train) != 300 or len(set(train)) != 300:
    sys.exit('training split must contain 300 distinct tasks')
if mode == 'smoke':
    if not argument.isdigit() or not 1 <= int(argument) <= 300:
        sys.exit('smoke N must be in 1..300')
    tasks = train[:int(argument)]
elif mode == 'retry':
    tasks = list(dict.fromkeys(t.strip() for t in Path(argument).read_text().splitlines() if t.strip()))
    if not tasks or not set(tasks) <= set(train):
        sys.exit('retry list contains non- SpreadsheetBench training tasks')
else:
    tasks = train
Path(output).write_text(''.join(t + '\n' for t in tasks))
print(f'sample training tasks: {len(tasks)}')
PY

teacher="${TEACHER_MODEL:-deepseek-v4-pro}"
reasoning="${TEACHER_REASONING_EFFORT:-high}"
model_tag="${teacher//[^[:alnum:]._-]/-}"
job="${JOB_NAME:-spreadsheetbench-unit-${model_tag}-${reasoning}-${MODE}-$(date +%Y%m%d-%H%M%S)}"
[[ "$(basename "$job")" == "$job" && "$job" != . && "$job" != .. ]] || { echo "JOB_NAME must be a directory name" >&2; exit 2; }
[[ ! -e "$ROOT/runs/$job" && ! -e "$ROOT/out/$job" && ! -e "$ROOT/out/$job-inputs" ]] || {
    echo "task directory already exists, use a new JOB_NAME" >&2; exit 1;
}
concurrency="${CONCURRENCY:-12}"
if [[ "$MODE" == smoke ]]; then concurrency="${CONCURRENCY:-2}"; fi
optional=()
if [[ -n "${CAPABILITY_CATALOG:-}" ]]; then optional+=(--catalog "$CAPABILITY_CATALOG"); fi
if [[ -n "${STUDENT_MAX_COMPLETION_TOKENS:-}" ]]; then optional+=(--student-max-completion-tokens "$STUDENT_MAX_COMPLETION_TOKENS"); fi
case "${SKIP_DOMAIN_PROMPT:-0}" in
    0) ;;
    1) optional+=(--skip-domain-prompt) ;;
    *) echo "SKIP_DOMAIN_PROMPT must be 0/1" >&2; exit 2 ;;
esac

echo "JOB=$job; concurrency=$concurrency; logs and results=$ROOT/runs/$job"
status=0
"$PY" -u "$ROOT/scripts/run_online_selective.py" collect spreadsheetbench \
    --bank "${STUDENT_HARNESS_BANK:-$ROOT/harness_bank/spreadsheetbench_student}" \
    --tasks-file "$TASKS_FILE" --count all --concurrency "$concurrency" \
    --student-model "openai:${STUDENT_MODEL:-Qwen3.5-9B}" \
    --student-base-url "${STUDENT_BASE_URL:-http://127.0.0.1:30000/v1}" \
    --student-reasoning-effort high --student-reasoning-prefill think \
    --teacher-provider gateway --teacher-model "$teacher" --teacher-reasoning-effort "$reasoning" \
    --student-max-turns "${MAX_TURNS:-40}" --max-replacements-per-trial "${MAX_REPLACEMENTS:-5}" \
    --max-retries "${MAX_RETRIES:-2}" --agent-timeout-multiplier "${AGENT_TIMEOUT_MULTIPLIER:-2}" \
    --job-name "$job" "${optional[@]}" || status=$?
[[ -f "$ROOT/runs/$job/result.json" ]] || {
    echo "sampling exit code $status, no results yet, please check logs" >&2; exit 1;
}
if [[ "${SKIP_PROCESS:-0}" == 1 ]]; then
    echo "sampling finished only, data was not built or finalize.exit code=$status; results=$ROOT/runs/$job"
    exit "$status"
fi
if [[ "$status" != 0 ]]; then echo "sampling exit code $status, check completed results and attempt postprocessing" >&2; fi
process "$ROOT/runs/$job"
