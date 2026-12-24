# Benchmark Data

This directory includes Harbor task definitions, inputs, reference answers, grading code, and the AppWorld public build context. These are benchmark resources, not outputs from training or evaluation runs. The task layout is `task.toml`, `instruction.md`, `environment/`, `tests/`, and `solution/`.

## Included Sets

| Directory | Contents |
| --- | --- |
| `uspto/` | 600 single-step retrosynthesis tasks: 500 train and 100 test; provenance and sampling details in `SPLIT.md` |
| `spreadsheetbench-verified/` | 400 tasks, input and reference workbooks, `splits.json` with 300 train and 100 test tasks, and `base-image.Dockerfile` |
| `appworld-harbor/` | 732 converted tasks and task lists: 147 train, 168 normal test, and 417 challenge tasks |
| `appworld-build/public_data/` | API documentation, base databases, version information, and public input data for the 315 train/normal-test tasks |
| `appworld-build/runtime/`, `appworld-build/Dockerfile` | Build resources matching the FAHR AppWorld environment |

The standard AppWorld evaluator uses the 168-task normal test split. Challenge tasks are included as additional task definitions, but their public input databases are not included in the image context; they require additional upstream preparation and are not supported by the standard evaluator's fixed split.

Ground-truth files and reference workbooks are required by verifiers. Do not mount verifier data into a student environment. AppWorld image preparation rejects ground-truth and solution code in the public world context. Account-like records in AppWorld are benchmark simulation inputs, not credentials for external services.

## Image Preparation

Run from the repository root with Docker available:

```bash
docker build -t uspto-env:1.0 data/uspto/uspto-train-000/environment
docker build -t ssb-lo-base:1 -f data/spreadsheetbench-verified/base-image.Dockerfile .
python envs/appworld/build.py --prepare-only
python envs/appworld/build.py --image-tag v2
```

The AppWorld builder uses the included `appworld-build/public_data/` rather than external symlinks. Image builds may access package repositories. Images, model weights, model services, generated trajectories, and training/evaluation outputs are not included.

## Data Integrity

Workbooks and databases are preserved byte-for-byte. Task IDs, split membership, reference answers, and grading logic are retained. Text changes are limited to project/container naming and removal of nonessential code comments and docstrings. Original non-English sheet names, font names, and other task values remain unchanged because modifying them can invalidate evaluation. The no-Chinese-comments rule applies to source code, not to benchmark values.

Five source symlinks pointed to an external legacy data installation and are intentionally omitted. The included public context replaces those dependencies for standard AppWorld image builds.

## Sources and Redistribution

- USPTO: Schneider USPTO-50k, via [`pingzhili/uspto-50k`](https://huggingface.co/datasets/pingzhili/uspto-50k). The source grader identifies a [public upstream implementation](https://github.com/metaevo-ai/mce-artifact), `env/uspto`, and states MIT licensing. This reference is public third-party provenance, not an internal service.
- AppWorld: [StonyBrookNLP/appworld](https://github.com/StonyBrookNLP/appworld), using `appworld==0.1.3.post1` for the converted environment.
- SpreadsheetBench: [RUCKBReasoning/SpreadsheetBench](https://github.com/RUCKBReasoning/SpreadsheetBench) and [`RUCKBReasoning/spreadsheetbench-verified`](https://huggingface.co/datasets/RUCKBReasoning/spreadsheetbench-verified).

The project's Apache-2.0 license does not grant rights to upstream datasets or original workbooks. Dataset license files were not present in the source data directory, and online license retrieval was unavailable during packaging. Before public redistribution, verify the applicable upstream data licenses and add any required license, copyright, and citation notices, including those for the USPTO grader. This local export is not a claim that redistribution rights have been verified.
