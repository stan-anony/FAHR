# Frequency-Aware Agent Harness Refinement (FAHR)

FAHR refines agent harnesses using capability frequency and selective distillation. This repository includes the implementation, optimized harnesses, benchmark tasks, and training and evaluation code for USPTO, AppWorld, and SpreadsheetBench.

## Layout

| Directory | Contents |
| --- | --- |
| `src/fahr/` | Agents, teacher reviews, capability selection, and SFT |
| `harness_bank/` | Domain harnesses and runtime resources |
| `data/` | Benchmark tasks, reference answers, splits, and image build context |
| `envs/appworld/` | Dedicated AppWorld agent and environment |
| `scripts/` | Collection, preprocessing, training, and evaluation |
| `tests/` | Unit and isolated script tests |
| `vendor/slime/` | Minimal modules for local SFT preprocessing |

## Installation

Requires Linux, Python 3.12 or 3.13, and `uv`. Evaluation requires Docker and a running model endpoint; local training requires compatible CUDA GPUs.

Run commands from the repository root:

```bash
uv sync --locked --group dev
cp .env.example .env
```

Models and services are not included. Configure credentials in `.env` only when needed; never commit them. See `data/README.md` for dataset sources and image requirements.

## Optimized Harnesses

| Domain | Harness | Version | Train / test tasks |
| --- | --- | --- | --- |
| USPTO | `harness_bank/uspto_optimized/` | Frequency-based, length-matched | 500 / 100 |
| AppWorld | `harness_bank/appworld_optimized/` | Minimally finalized deployment | 147 / 168 |
| SpreadsheetBench | `harness_bank/spreadsheetbench_optimized/` | Minimally finalized deployment | 300 / 100 |

Each bank's `manifest.json` selects its active tools, middleware, skills, and memory. Keep the associated runtime files with the bank. AppWorld challenge tasks are outside the standard evaluation split.

## HR Evaluation

HR evaluation runs the student with the published optimized harness, without teacher intervention. Build the required images first:

```bash
docker build -t uspto-env:1.0 data/uspto/uspto-train-000/environment
docker build -t ssb-lo-base:1 -f data/spreadsheetbench-verified/base-image.Dockerfile .
uv run python envs/appworld/build.py --image-tag v2
```

AppWorld also requires Docker Buildx and Compose v2. Keep verifier answers isolated from the student.

Start an OpenAI-compatible model service and replace `your-model` with its served model ID. Run HR evaluation directly through the CLI:

```bash
uv run fahr evaluate uspto \
  --student-model openai:your-model \
  --student-base-url http://127.0.0.1:30001/v1 \
  --count all --concurrency 4

uv run fahr evaluate appworld \
  --student-model openai:your-model \
  --student-base-url http://127.0.0.1:30001/v1 \
  --count all --concurrency 4

uv run fahr evaluate spreadsheetbench \
  --student-model openai:your-model \
  --student-base-url http://127.0.0.1:30001/v1 \
  --count all --concurrency 4
```

Each command automatically loads `harness_bank/<domain>_optimized/` and the correct agent/environment. Use `--bank PATH` to override the harness, `--count one` for a single-task check, or `--dry-run` to validate inputs without launching evaluation. Reasoning prefill defaults to `think`; set `--student-reasoning-prefill none` when the model requires it. Results go to `runs/`, and input audit records to `out/`. Local HR evaluation does not call a teacher or require teacher credentials.

## Data Preparation and Training

Build selective SFT data from supported reviewed trial records:

```bash
uv run fahr build-sft-typed \
  --trials /path/to/reviewed-trials \
  --output /path/to/selective.jsonl \
  --policy selective_fine --reward-threshold 1.0
```

For local LoRA training, install the HF dependencies, preprocess the data, and launch the trainer:

```bash
uv sync --locked --group local-hf
source .venv/bin/activate

PYTHONPATH="$PWD/src:$PWD/vendor/slime" \
python scripts/prepare_uspto_local_sft.py \
  --benchmark uspto --data /path/to/selective.jsonl \
  --model /path/to/hf-model --output /path/to/tokenized.jsonl \
  --max-length 8192

CUDA_VISIBLE_DEVICES=0,1 torchrun --standalone --nproc_per_node=2 \
  scripts/train_uspto_lora_local.py \
  --mode lora --model /path/to/hf-model \
  --data /path/to/tokenized.jsonl --output "$PWD/runs/local-lora"
```

Replace input paths with your own files. Set `--benchmark` to the corresponding domain during preprocessing. Existing review masks are preserved; additional replacement-reasoning masking is optional and requires review records. Use each script's `--help` for training budgets and full-parameter options.

## Tests

```bash
uv run --group dev pytest tests
```

Some tests need optional dependencies or legacy wrapper files not currently present in this checkout. Passing isolated tests does not validate GPU training or end-to-end evaluation.

## License

Project code is licensed under Apache-2.0; see `LICENSE`. Bundled dependencies retain their own licenses and copyright notices. Dataset and grader redistribution rights must be verified separately before public release; see `data/README.md`.

Do not commit credentials, model weights, generated training data, trajectories, or artifacts under `runs/`, `out/`, or `logs/`.
