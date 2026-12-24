#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

usage() {
    cat <<'USAGE'
Usage:
  bash scripts/collect_uspto_unit_selective.sh smoke [N]
  bash scripts/collect_uspto_unit_selective.sh all
  bash scripts/collect_uspto_unit_selective.sh retry out/<job>/failed_tasks.txt
  bash scripts/collect_uspto_unit_selective.sh process runs/<job>

Required (sampling mode):
  TEACHER_MODEL                   Gateway teacher model
Optional:
  STUDENT_BASE_URL                default http://127.0.0.1:30000/v1
  STUDENT_MODEL                   query when unset /v1/models the unique ID
  TEACHER_REASONING_EFFORT        GPT default high, otherwise defaults to none, as in the original script
  CONCURRENCY                    smoke default 2, full run/retry default 8
  MAX_REPLACEMENTS               default 5
  MAX_TURNS                      default 40
  MAX_RETRIES                    default 2
  AGENT_TIMEOUT_MULTIPLIER        default 1, same budget as the original script without a multiplier
  STUDENT_MAX_COMPLETION_TOKENS   unset by default
  STUDENT_HARNESS_BANK            default harness_bank/uspto_student
  CAPABILITY_CATALOG             optional prevalidated rule/unit catalog
  JOB_NAME                       defaults to including teacher, mode and timestamp
  REWARD_THRESHOLD                build default 0, invalid trajectories remain excluded
  CONFIDENCE                     legacy-compatible parameter, recorded only, do not modify teacher labels or mask
  MIN_INTERNALIZE_TRIALS          default 1; increase only for evidence-count ablations
  SKIP_DOMAIN_PROMPT              default 0
  PY                             default .venv/bin/python
  FINALIZE                       default 1, document-level semantic finalization; 0 only generates the raw pruned control
  FINALIZER_MODEL                 defaults to the sampling teacher model
  FINALIZER_REASONING_EFFORT      defaults to the sampling teacher reasoning settings
  FINALIZER_MAX_ROUNDS            default 3, semantic dependency closure limit
  FINALIZER_MAX_ADDED_UNITS       default 3, maximum total text units to restore
  FINALIZER_MAX_ADDED_TEXT_CHARS  default 1024, maximum total restored text characters

automatically generate after sampling out/<job>/baseline.jsonl, selective.jsonl, 
selection_report.json, deploy_bank/, failed_tasks.txt, does not train model weights.
also generates by default finalized-minimal/deploy_bank/ and minimal semantic finalization, tool completeness validation report.
raw deploy_bank retained as a control; process can resume semantic finalization of an existing build, existing data is not overwritten.
USAGE
}

MODE="${1:-smoke}"
if [[ "$MODE" == "--help" || "$MODE" == "-h" ]]; then
    usage
    exit 0
fi
if [[ "$MODE" != "smoke" && "$MODE" != "all" && "$MODE" != "retry" && "$MODE" != "process" ]]; then
    usage >&2
    exit 2
fi

PY="${PY:-$(command -v python)}"
[[ -x "$PY" ]] || { echo "Unavailable project Python: $PY; fix the environment first" >&2; exit 1; }
export PATH="$ROOT/.venv/bin:$PATH"
export PYTHONPATH="$ROOT:$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

process() {
    local job_dir="$1" job output catalog
    [[ -f "$job_dir/config.json" && -f "$job_dir/result.json" ]] || {
        echo "missing sampling config.json/result.json: $job_dir" >&2; return 1;
    }
    job_dir="$(cd "$job_dir" && pwd)"
    job="$(basename "$job_dir")"
    output="$ROOT/out/$job"
    catalog="$("$PY" - "$job_dir" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
result = json.loads((root / 'result.json').read_text())
if not result.get('finished_at'):
    sys.exit('sampling has not finished, cannot postprocess')
config = json.loads((root / 'config.json').read_text())
agent = config['agents'][0]
if agent['name'] != 'fahr.online_capability:OnlineCapabilityAgent':
    sys.exit('this run is not an online fine-grained USPTO sampling; use the original script for coarse-grained sampling')
print(agent['kwargs']['student_capability_catalog'])
PY
)"
    if [[ ! -e "$output" ]]; then
        echo "== build binary fine-grained data and raw pruning harness =="
        "$PY" "$ROOT/scripts/run_online_selective.py" build \
            --catalog "$catalog" --trials "$job_dir" --output "$output" \
            --reward-threshold "${REWARD_THRESHOLD:-0}" \
            --confidence "${CONFIDENCE:-0.7}" \
            --min-internalize-trials "${MIN_INTERNALIZE_TRIALS:-1}"
    else
        "$PY" - "$job_dir" "$output" "$catalog" <<'PY'
import json, sys
from pathlib import Path
from fahr.capability_bank import digest
root, output, catalog = map(Path, sys.argv[1:])
report = json.loads((output / 'selection_report.json').read_text())
if Path(report['source_run']).resolve() != root.resolve() or report['catalog_sha256'] != digest(json.loads(catalog.read_text())):
    sys.exit('existing output sampling sources or capability catalog do not match, refusing to continue')
for name in ('baseline.jsonl', 'selective.jsonl', 'deploy_bank/manifest.json'):
    if not (output / name).is_file():
        sys.exit(f'existing build is incomplete: {name}; preserve existing files and select a new build output')
PY
        echo "raw build already exists, remain unchanged, only resumes semantic finalization"
    fi
    "$PY" - "$job_dir" "$output" <<'PY'
import json, sys
from pathlib import Path
root, output = map(Path, sys.argv[1:])
config = json.loads((root / 'config.json').read_text())
expected = {t for ds in config['datasets'] for t in ds['task_names']}
seen, failed = set(), set()
for path in root.glob('*/result.json'):
    result = json.loads(path.read_text())
    task = (result.get('task_name') or path.parent.name.split('__')[0]).split('/')[-1]
    if task not in expected:
        continue
    seen.add(task)
    rewards = (result.get('verifier_result') or {}).get('rewards') or {}
    if result.get('exception_info') or rewards.get('reward') is None:
        failed.add(task)
failed.update(expected - seen)
failed_path = output / 'failed_tasks.txt'
failed_text = ''.join(t + '\n' for t in sorted(failed))
if failed_path.exists():
    if failed_path.read_text() != failed_text:
        sys.exit('failed task list does not match existing results; refusing to overwrite')
else:
    with failed_path.open('x') as handle:
        handle.write(failed_text)
report = json.loads((output / 'selection_report.json').read_text())
print(f"training session: {report['training_sessions']}; mask spans: {report['masked_spans']}")
print(f"retained capabilities: {len(report['retained_unit_ids'])}; internalization candidates: {len(report['internalized_candidate_unit_ids'])}")
print(f"failed/missing tasks: {len(failed)}; retry list: {output / 'failed_tasks.txt'}")
print(f"raw pruned control h_R: {output / 'deploy_bank'}")
print(f"selective training data: {output / 'selective.jsonl'}")
print(f"same trajectories baseline: {output / 'baseline.jsonl'}")
PY
    case "${FINALIZE:-1}" in
        0) echo "FINALIZE=0: only generates the raw pruned control, semantic validation is not claimed" ;;
        1)
            [[ -f "$ROOT/.env" ]] || { echo "semantic finalization requires project .env" >&2; return 1; }
            set -a
            source "$ROOT/.env"
            set +a
            local finalizer_model finalizer_reasoning
            finalizer_model="${FINALIZER_MODEL:-$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["agents"][0]["kwargs"]["teacher_model"])' "$job_dir/config.json")}"
            finalizer_reasoning="${FINALIZER_REASONING_EFFORT:-$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["agents"][0]["kwargs"]["teacher_reasoning_effort"])' "$job_dir/config.json")}"
            echo "== final document-level semantic finalization and tool dependency validation (trajectories are not relabeled) =="
            "$PY" -u "$ROOT/scripts/run_online_selective.py" finalize \
                --catalog "$catalog" --report "$output/selection_report.json" \
                --output "$output/finalized-minimal" --teacher-provider gateway \
                --teacher-model "$finalizer_model" --teacher-reasoning-effort "$finalizer_reasoning" \
                --max-rounds "${FINALIZER_MAX_ROUNDS:-3}" \
                --max-added-units "${FINALIZER_MAX_ADDED_UNITS:-3}" \
                --max-added-text-chars "${FINALIZER_MAX_ADDED_TEXT_CHARS:-1024}" --resume
            echo "final h_R: $output/finalized-minimal/deploy_bank"
            ;;
        *) echo "FINALIZE must be 0/1" >&2; return 2 ;;
    esac
}

if [[ "$MODE" == "process" ]]; then
    [[ -d "${2:-}" ]] || { usage >&2; exit 2; }
    process "$2"
    exit 0
fi

: "${TEACHER_MODEL:?Set TEACHER_MODEL}"
[[ -f "$ROOT/.env" ]] || { echo "missing project .env" >&2; exit 1; }
set -a
source "$ROOT/.env"
set +a
: "${GATEWAY_API_KEY:?Missing GATEWAY_API_KEY}"
if [[ "${SELECTIVE:-1}" != "1" ]]; then
    echo "This script only runs binary fine-grained sampling; use fahr run-rollout for standard reviews." >&2
    exit 2
fi
for program in docker curl; do
    command -v "$program" >/dev/null || { echo "Missing command: $program" >&2; exit 1; }
done
[[ -x "$ROOT/.venv/bin/harbor" ]] || { echo "Missing .venv/bin/harbor; fix the environment first" >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo "Cannot connect to Docker daemon" >&2; exit 1; }
docker buildx version >/dev/null 2>&1 || { echo "Missing Docker Buildx" >&2; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "Missing Docker Compose v2" >&2; exit 1; }
docker image inspect uspto-env:1.0 >/dev/null 2>&1 || { echo "Missing uspto-env:1.0 image" >&2; exit 1; }

STUDENT_BASE_URL="${STUDENT_BASE_URL:-http://127.0.0.1:30000/v1}"
STUDENT_HARNESS_BANK="${STUDENT_HARNESS_BANK:-$ROOT/harness_bank/uspto_student}"
[[ -f "$STUDENT_HARNESS_BANK/manifest.json" ]] || { echo "missing complete student bank manifest" >&2; exit 1; }
if [[ -z "${STUDENT_MODEL:-}" ]]; then
    STUDENT_MODEL="$(curl --fail --silent --show-error --max-time 15 "${STUDENT_BASE_URL%/}/models" | "$PY" -c \
        'import json,sys; ids=[m["id"] for m in json.load(sys.stdin)["data"]]; sys.exit(f"specify explicitly STUDENT_MODEL: {ids}") if len(ids)!=1 else print(ids[0])')"
fi

mkdir -p "$ROOT/out"
TASKS_FILE="$(mktemp "$ROOT/out/uspto-unit-tasks.XXXXXX")"
trap 'rm -f -- "$TASKS_FILE"' EXIT
if [[ "$MODE" == "smoke" ]]; then
    n="${2:-3}"
    [[ "$n" =~ ^[0-9]+$ && "$n" -ge 1 && "$n" -le 500 ]] || { echo "N must be in 1..500" >&2; exit 2; }
    concurrency="${CONCURRENCY:-2}"
    "$PY" - "$n" > "$TASKS_FILE" <<'PY'
import sys
for i in range(int(sys.argv[1])):
    print(f'uspto-train-{i:03d}')
PY
elif [[ "$MODE" == "all" ]]; then
    n=500
    concurrency="${CONCURRENCY:-8}"
    printf 'uspto-train-%03d\n' {0..499} > "$TASKS_FILE"
else
    [[ -s "${2:-}" ]] || { echo "retry requires nonempty failed_tasks.txt" >&2; exit 2; }
    "$PY" - "$2" "$TASKS_FILE" <<'PY'
import re, sys
from pathlib import Path
items = [t.strip() for t in Path(sys.argv[1]).read_text().splitlines() if t.strip()]
if not items or any(not re.fullmatch(r'uspto-train-\d{3}', t) or int(t[-3:]) >= 500 for t in items):
    sys.exit('retry list contains non- USPTO training tasks')
Path(sys.argv[2]).write_text(''.join(t + '\n' for t in dict.fromkeys(items)))
PY
    n="$(wc -l < "$TASKS_FILE")"
    concurrency="${CONCURRENCY:-8}"
fi

teacher_reasoning="${TEACHER_REASONING_EFFORT:-}"
if [[ -z "$teacher_reasoning" ]]; then
    teacher_reasoning=none
    [[ "$TEACHER_MODEL" == "example-responses-model" ]] && teacher_reasoning=high
fi
model_tag="${TEACHER_MODEL//[^[:alnum:]._-]/-}"
job="${JOB_NAME:-uspto-unit-selective-v2-binary-teacher-${model_tag}-${teacher_reasoning}-${MODE}-$(date +%Y%m%d-%H%M%S)}"
[[ "$(basename "$job")" == "$job" && "$job" != "." && "$job" != ".." ]] || { echo "JOB_NAME must be a directory name" >&2; exit 2; }
[[ ! -e "$ROOT/runs/$job" && ! -e "$ROOT/out/$job" && ! -e "$ROOT/out/$job-inputs" ]] || {
    echo "JOB_NAME corresponding directory already exists, use a new name" >&2; exit 1;
}
optional=()
if [[ -n "${CAPABILITY_CATALOG:-}" ]]; then optional+=(--catalog "$CAPABILITY_CATALOG"); fi
if [[ -n "${STUDENT_MAX_COMPLETION_TOKENS:-}" ]]; then optional+=(--student-max-completion-tokens "$STUDENT_MAX_COMPLETION_TOKENS"); fi
case "${SKIP_DOMAIN_PROMPT:-0}" in
    0) ;;
    1) optional+=(--skip-domain-prompt) ;;
    *) echo "SKIP_DOMAIN_PROMPT must be 0/1" >&2; exit 2 ;;
esac

echo "student: openai:$STUDENT_MODEL @ $STUDENT_BASE_URL; complete h*: $STUDENT_HARNESS_BANK"
echo "teacher: $TEACHER_MODEL ($teacher_reasoning); binary fine-grained; tasks: $n, concurrency: $concurrency"
echo "results: $ROOT/runs/$job; raw pruning: $ROOT/out/$job/deploy_bank"
if [[ "${FINALIZE:-1}" == "1" ]]; then
    echo "final after minimal semantic finalization harness: $ROOT/out/$job/finalized-minimal/deploy_bank"
fi
set +e
"$PY" -u "$ROOT/scripts/run_online_selective.py" collect uspto \
    --bank "$STUDENT_HARNESS_BANK" --tasks-file "$TASKS_FILE" \
    --student-model "openai:$STUDENT_MODEL" --student-base-url "$STUDENT_BASE_URL" \
    --student-reasoning-effort high --student-reasoning-prefill think \
    --teacher-provider gateway --teacher-model "$TEACHER_MODEL" \
    --teacher-reasoning-effort "$teacher_reasoning" \
    --max-replacements-per-trial "${MAX_REPLACEMENTS:-5}" \
    --student-max-turns "${MAX_TURNS:-40}" --max-retries "${MAX_RETRIES:-2}" \
    --agent-timeout-multiplier "${AGENT_TIMEOUT_MULTIPLIER:-1}" \
    --concurrency "$concurrency" --count all --job-name "$job" \
    "${optional[@]}"
status=$?
set -e
[[ -f "$ROOT/runs/$job/result.json" ]] || {
    echo "sampling exit code $status, no results yet; check logs before running process" >&2; exit 1;
}
if [[ "$status" -ne 0 ]]; then echo "sampling exit code $status, will attempt to postprocess completed results" >&2; fi
process "$ROOT/runs/$job"
