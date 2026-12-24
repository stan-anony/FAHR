from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path

from fahr.capability_bank import VERSION, create_catalog, digest, validate_catalog, write_json_new

ROOT = Path(__file__).resolve().parents[2]


def read_catalog(path: Path) -> dict:
    catalog = json.loads(path.read_text())
    validate_catalog(catalog)
    return catalog


def task_split(domain: str, split: str, repo_root: Path = ROOT) -> tuple[Path, list[str]]:
    if domain == "appworld":
        dataset = repo_root / "data/appworld-harbor/tasks"
        filename = "split_train147.txt" if split == "train" else "split_test168.txt"
        tasks = (dataset.parent / filename).read_text().split()
        expected = 147 if split == "train" else 168
    elif domain == "spreadsheetbench":
        dataset = repo_root / "data/spreadsheetbench-verified"
        tasks = json.loads((dataset / "splits.json").read_text())[split]
        expected = 300 if split == "train" else 100
    else:
        dataset = repo_root / "data/uspto"
        expected = 500 if split == "train" else 100
        tasks = [f"uspto-{split}-{index:03d}" for index in range(expected)]
    if len(tasks) != expected or len(set(tasks)) != expected:
        raise ValueError("Invalid benchmark split")
    return dataset, tasks


def rollout_options(parser: argparse.ArgumentParser, repo_root: Path = ROOT) -> None:
    parser.add_argument("domain", choices=("uspto", "appworld", "spreadsheetbench"))
    parser.add_argument("--student-model", required=True, help="Provider-prefixed model ID, e.g. openai:Qwen3.5-9B")
    parser.add_argument("--student-base-url")
    parser.add_argument("--student-reasoning-effort", default="high")
    parser.add_argument("--student-reasoning-prefill", choices=("none", "think"), default="think")
    parser.add_argument("--student-max-completion-tokens", type=int)
    parser.add_argument("--student-max-turns", type=int, default=40)
    parser.add_argument("--agent-timeout-multiplier", type=float, default=2)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--max-retries", type=int, default=2)
    parser.add_argument("--tasks-file", type=Path, help="Optional subset, strictly checked against the selected split")
    parser.add_argument("--count", choices=("one", "all"), default="all")
    parser.add_argument("--job-name")
    parser.add_argument("--output-dir", type=Path, default=repo_root / "runs")
    parser.add_argument("--inputs-root", type=Path, default=repo_root / "out")
    parser.add_argument("--dry-run", action="store_true")


def launch_rollout(args, repo_root: Path = ROOT) -> int:
    from fahr.rollout import build_rollout_command, load_task_ids, run_rollout
    from fahr.student_harness import hash_student_harness_bank, load_student_harness

    collecting = args.command == "collect"
    split = "train" if collecting else "test"
    dataset, expected = task_split(args.domain, split, repo_root)
    tasks = load_task_ids(args.tasks_file) if args.tasks_file else expected
    if not tasks or not set(tasks) <= set(expected):
        raise ValueError(f"Task subset must belong to the {split} split")
    if args.count == "one":
        tasks = tasks[:1]
    if any(not (dataset / task / "task.toml").is_file() for task in tasks):
        raise ValueError("Missing selected task configuration")
    if collecting:
        bank = (args.bank or repo_root / f"harness_bank/{args.domain}_student").resolve()
        catalog = read_catalog(args.catalog) if args.catalog else create_catalog(bank, args.domain, repo_root)
        if catalog["domain"] != args.domain or Path(catalog["source_bank"]).resolve() != bank:
            raise ValueError("Catalog must describe the selected source bank/domain")
    else:
        bank = args.bank.resolve() if args.bank else None
        catalog = None
    bank_hash = None
    if bank is not None:
        spec = load_student_harness(bank)
        if args.domain == "appworld" and spec.tool_factories:
            raise ValueError("AppWorld requires an execute-only student harness")
        bank_hash = hash_student_harness_bank(bank)
    teacher = collecting and args.teacher_provider != "passthrough"
    online_units = bool(getattr(args, "online_units", False))
    if online_units and not teacher:
        raise ValueError("Online unit placement requires teacher-reviewed collection")
    module = "profile" if args.domain == "appworld" else "middlewares"
    job = args.job_name or f"{args.domain}-posthoc-v1-{split}-{datetime.now():%Y%m%d-%H%M%S}"
    if Path(job).name != job or job in (".", ".."):
        raise ValueError("job-name must be a directory name")
    inputs = args.inputs_root / (job + "-inputs")
    if inputs.exists() or (args.output_dir / job).exists():
        raise FileExistsError("Use a new job name; previous experiments are never overwritten")
    command = build_rollout_command(
        repo_root=repo_root, dataset=dataset,
        components_dir=repo_root / "harness_bank" / (args.domain if teacher else "empty"),
        teacher_middleware_factory=f"harness_bank.{args.domain}.{module}:build_teacher_middlewares" if teacher else None,
        tasks=tasks, attempts=1, concurrency=1 if args.count == "one" else args.concurrency,
        student_model=args.student_model, student_base_url=args.student_base_url,
        student_reasoning_effort=args.student_reasoning_effort, student_reasoning_enabled=None,
        student_reasoning_prefill=args.student_reasoning_prefill,
        student_max_completion_tokens=args.student_max_completion_tokens,
        student_harness_dir=str(bank) if bank else None,
        teacher_provider=args.teacher_provider if teacher else "passthrough",
        teacher_model=args.teacher_model if teacher else "none",
        teacher_reasoning_effort=args.teacher_reasoning_effort if teacher else "none",
        max_replacements_per_trial=args.max_replacements_per_trial if teacher else 0,
        student_max_turns=args.student_max_turns, max_retries=args.max_retries,
        agent_timeout_multiplier=args.agent_timeout_multiplier, fine_placement=False,
        skip_domain_prompt=args.skip_domain_prompt if collecting else False,
        job_name=job, output_dir=args.output_dir,
    )
    if args.domain == "appworld":
        command[command.index("--agent") + 1] = "envs.appworld.agent:AppWorldMinisweAgent"
        command[command.index("--env") + 1] = "envs.appworld.harbor_environment:AppWorldDockerEnvironment"
    if online_units:
        command[command.index("--agent") + 1] = (
            "envs.appworld.online_capability_agent:OnlineCapabilityAppWorldAgent" if args.domain == "appworld"
            else "fahr.online_capability:OnlineCapabilityAgent")
        command.extend(["--agent-kwarg", "student_capability_catalog=" + json.dumps(str((inputs / "catalog.json").resolve()))])
    record = {"version": VERSION, "condition": "full-hstar-review-only" if collecting else "no-teacher-evaluation",
              "domain": args.domain, "split": split, "tasks": tasks, "bank": str(bank) if bank else None,
              "bank_sha256": bank_hash, "catalog_sha256": digest(catalog) if catalog else None,
              "command": command, "fine_placement": False}
    if online_units:
        from fahr.online_capability_data import ONLINE_VERSION
        unit_prompt = repo_root / "src/fahr/prompts/harness_teacher_unit_placement.md"
        record.update({"version": ONLINE_VERSION, "condition": "full-hstar-joint-unit-review",
                       "unit_prompt_sha256": digest(unit_prompt.read_bytes()),
                       "unit_prompt_path": str(unit_prompt), "extra_offline_teacher_calls": 0})
    if args.dry_run:
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 0
    if not (repo_root / ".env").is_file():
        raise ValueError("Project .env is missing")
    inputs.mkdir(parents=True)
    write_json_new(inputs / "inputs.json", record)
    if catalog:
        write_json_new(inputs / "catalog.json", catalog)
    try:
        return run_rollout(command)
    finally:
        if bank and hash_student_harness_bank(bank) != bank_hash:
            raise RuntimeError("Student bank changed during sampling/evaluation")
