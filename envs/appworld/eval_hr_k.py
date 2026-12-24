#!/usr/bin/env python3
'Independent frozen AppWorld h_R / adapted h_R+K evaluation.'

import argparse
from datetime import datetime
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "src"))

from envs.appworld.teacher_compare import config_for, hashes, privacy_issues, verify
from fahr.hr_adaptation import adapted_teacher_suffix
from fahr.student_harness import hash_student_harness_bank, load_student_harness


def make_config(plan, tasks, job):
    config = config_for(plan, tasks, job)
    index = 2 if plan["mode"] == "hr-k" else 1
    agent = config["agents"][index]
    if plan["student_model"].startswith("gateway:"):
        agent["env"] = {"GATEWAY_API_KEY": "${GATEWAY_API_KEY}"}
    agent["kwargs"]["student_harness_dir"] = plan["student_bank"]
    if plan["mode"] == "hr-k":
        agent["kwargs"]["teacher_prompt_suffix"] = plan["teacher_suffix"]
    config["agents"] = [agent]
    return config


def prepare(args):
    if not args.student_model.startswith(("azure:", "gateway:")) or not args.student_model.split(":", 1)[1]:
        raise ValueError("Use an explicit azure: or gateway: AppWorld student model")
    if args.student_model.startswith("gateway:") and (
        args.student_model not in {"gateway:deepseek-v4-pro", "gateway:example-responses-model"}
        or args.student_reasoning != "high"
    ):
        raise ValueError("Gateway evaluation supports deepseek-v4-pro or example-responses-model with high reasoning")
    if args.mode == "hr-k" and args.teacher_provider == "gateway" and (
        args.teacher_model not in {"deepseek-v4-pro", "example-responses-model"}
        or args.teacher_reasoning != "high"
    ):
        raise ValueError("Gateway teacher supports deepseek-v4-pro or example-responses-model with high reasoning")
    if min(args.max_turns, args.concurrency, args.timeout_multiplier) <= 0 or args.max_replacements < 0:
        raise ValueError("Invalid budgets")
    if args.mode == "hr-k" and (not args.teacher_model or args.max_replacements == 0):
        raise ValueError("hr-k requires a teacher model and a positive replacement budget")
    bank_source = args.bank.resolve()
    if load_student_harness(bank_source).tool_factories:
        raise ValueError("This AppWorld entry preserves the current execute-only interface")
    test = (REPO / "data/appworld-harbor/split_test168.txt").read_text().split()
    tasks = args.tasks_file.read_text().split() if args.tasks_file else test[:1] if args.count == "one" else test
    if not tasks or len(tasks) != len(set(tasks)) or not set(tasks) <= set(test):
        raise ValueError("Tasks must be a distinct non-empty subset of the held-out test split")
    dataset = (REPO / "data/appworld-harbor/tasks").resolve()
    if any(not (dataset / task / "task.toml").is_file() for task in tasks):
        raise ValueError("Missing AppWorld task configuration")
    campaign = args.campaign.resolve()
    if campaign.exists():
        raise FileExistsError("Use a new campaign; baseline campaigns are never modified")
    if campaign == bank_source or campaign in bank_source.parents or bank_source in campaign.parents:
        raise ValueError("Campaign and original student bank must be separate, non-nested directories")
    images = {role: subprocess.check_output([
        "docker", "image", "inspect", "--format", "{{.Id}}", f"fahr-appworld-{role}:v2"
    ], text=True).strip() for role in ("client", "world", "verifier")}
    packages = {name: importlib.metadata.version(name) for name in (
        "harbor", "langchain", "langgraph", "langchain-openai", "openai"
    )}
    campaign.mkdir(parents=True)
    source = campaign / "source"
    for relative in ("src/fahr", "src/deepagents_harbor", "envs/appworld", "harness_bank/appworld", "harness_bank/empty"):
        shutil.copytree(REPO / relative, source / relative, ignore=shutil.ignore_patterns("__pycache__"))
    (source / "harness_bank/__init__.py").write_text("")
    bank = campaign / "student_bank"
    original_hash = hash_student_harness_bank(bank_source)
    shutil.copytree(bank_source, bank, ignore=shutil.ignore_patterns("__pycache__"))
    if hash_student_harness_bank(bank) != original_hash:
        raise RuntimeError("Frozen student bank differs from supplied h_R")
    suffix = None
    if args.mode == "hr-k":
        suffix = source / "src/fahr/prompts/appworld_hr_composed_suffix.md"
        suffix.write_text(adapted_teacher_suffix("appworld"), encoding="utf-8")
    plan = {
        "mode": args.mode, "tasks": tasks, "dataset": str(dataset),
        "student_model": args.student_model, "student_reasoning": args.student_reasoning,
        "teacher_provider": args.teacher_provider, "teacher_model": args.teacher_model or "none",
        "teacher_reasoning": args.teacher_reasoning, "max_turns": args.max_turns,
        "max_replacements": args.max_replacements, "concurrency": args.concurrency,
        "timeout_multiplier": args.timeout_multiplier, "attempts": 1,
        "source": str(source), "student_bank": str(bank),
        "original_student_bank": str(bank_source), "student_bank_sha256": original_hash,
        "teacher_components": str(source / "harness_bank/appworld"),
        "teacher_suffix": str(suffix) if suffix else None,
        "images": images, "packages": packages,
        "task_hashes": {task: hashes(dataset / task) for task in tasks}, "source_hashes": hashes(source),
    }
    job = f"appworld-{args.mode}-adapted-{campaign.name}-{datetime.now():%Y%m%d-%H%M%S}"
    config = make_config(plan, tasks, job)
    (campaign / "inputs.json").write_text(json.dumps(plan, indent=2) + "\n")
    (campaign / "config.json").write_text(json.dumps(config, indent=2) + "\n")
    (campaign / "tasks.txt").write_text("\n".join(tasks) + "\n")
    verify(campaign)
    print(f"Prepared {args.mode}: {len(tasks)} test tasks; student bank SHA256 {original_hash}")


def verified_config(campaign):
    plan = verify(campaign)
    config = json.loads((campaign / "config.json").read_text())
    if config != make_config(plan, plan["tasks"], config["job_name"]):
        raise ValueError("Frozen configuration changed")
    return plan, config


def run(campaign):
    plan, config = verified_config(campaign)
    if (REPO / "runs" / config["job_name"]).exists():
        raise FileExistsError("Refuse to rerun an existing job")
    source = Path(plan["source"])
    env = {**os.environ, "PYTHONPATH": str(source) + os.pathsep + str(source / "src"),
           "BUILDX_BUILDER": "default", "DOCKER_BUILDKIT": "0", "COMPOSE_BAKE": "false",
           "FAHR_TEACHER_MAX_CONCURRENCY": str(plan["concurrency"])}
    probe = "import fahr.harness,envs.appworld.agent,harness_bank.appworld.profile; from pathlib import Path; assert all(Path(m.__file__).is_relative_to(Path.cwd()) for m in [fahr.harness,envs.appworld.agent,harness_bank.appworld.profile])"
    subprocess.run([sys.executable, "-c", probe], cwd=source, env=env, check=True)
    harbor = REPO / ".venv/bin/harbor"
    executable = str(harbor) if harbor.is_file() else shutil.which("harbor")
    if executable is None:
        raise RuntimeError("Harbor executable is unavailable in the active environment")
    subprocess.run([executable, "run", "--config", str(campaign / "config.json"),
                    "--env-file", str(REPO / ".env"),
                    "--agent-timeout-multiplier", str(plan["timeout_multiplier"]),
                    "--yes"], cwd=source, env=env, check=True)
    collect(campaign)


def collect(campaign):
    plan, config = verified_config(campaign)
    job = REPO / "runs" / config["job_name"]
    finished = bool(json.loads((job / "result.json").read_text()).get("finished_at"))
    expected = config["agents"][0]
    rows, issues, seen = [], [], set()
    teacher = plan["mode"] == "hr-k"
    for path in sorted(job.glob("*/result.json")):
        result = json.loads(path.read_text())
        task, agent = result["task_name"], result["config"]["agent"]
        if task in seen or task not in plan["tasks"]:
            raise ValueError("Unexpected or duplicate trial")
        seen.add(task)
        if agent["name"] != expected["name"] or agent["model_name"] != expected["model_name"] or agent["kwargs"] != expected["kwargs"]:
            raise ValueError("Trial configuration differs from frozen configuration")
        error = (result.get("exception_info") or {}).get("exception_type")
        reward = ((result.get("verifier_result") or {}).get("rewards") or {}).get("reward")
        directory = path.parent / "agent"
        bank_record = directory / "student_harness_bank.txt"
        if bank_record.exists():
            if bank_record.read_text().strip() != plan["student_bank_sha256"]:
                raise ValueError("Trial used a different student bank")
        elif not error:
            raise ValueError("Missing student bank audit")
        reviews_path = directory / "teacher/trial/trajectory.jsonl"
        reviews = [json.loads(line) for line in reviews_path.read_text().splitlines()] if reviews_path.exists() else []
        replacements = [row for row in reviews if row["review"]["decision"] == "REPLACE"]
        if len(replacements) > (plan["max_replacements"] if teacher else 0):
            raise ValueError("Replacement budget violation")
        for row in replacements:
            if row["accepted"] != row["review"]["replacement"]:
                raise ValueError("Accepted replacement mismatch")
            found = privacy_issues(row["accepted"])
            found = [pattern for pattern in found if pattern != r"\baw\."]
            if found:
                issues.append({"task": task, "patterns": found})
        calls_path = directory / "teacher/trial/teacher_llm_calls.jsonl"
        calls = [json.loads(line) for line in calls_path.read_text().splitlines()] if calls_path.exists() else []
        if not teacher and calls:
            raise ValueError("Pure h_R unexpectedly called a teacher")
        if teacher and not error and not calls:
            raise ValueError("Missing teacher call audit")
        rows.append({"task": task, "reward": reward, "exception": error,
                     "replacements": len(replacements), "teacher_calls": len(calls), "trial": str(path.parent)})
    if finished and seen != set(plan["tasks"]):
        raise ValueError("Finished job is missing tasks")
    report = {"job": str(job), "mode": plan["mode"], "finished": finished,
              "pass": sum(row["reward"] == 1 and not row["exception"] for row in rows),
              "errors": sum(bool(row["exception"]) for row in rows),
              "privacy_issues": issues, "trials": rows}
    (campaign / "results.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({key: value for key, value in report.items() if key != "trials"}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("prepare", "run", "collect"):
        item = sub.add_parser(action)
        item.add_argument("--campaign", type=Path, required=True)
        if action != "prepare":
            continue
        item.add_argument("--mode", choices=("hr", "hr-k"), required=True)
        item.add_argument("--bank", type=Path, required=True)
        item.add_argument("--count", choices=("one", "all"), default="one")
        item.add_argument("--tasks-file", type=Path)
        item.add_argument("--student-model", required=True)
        item.add_argument("--student-reasoning", choices=("low", "high", "max"), required=True)
        item.add_argument("--teacher-model")
        item.add_argument("--teacher-provider", choices=("azure_openai", "gateway"), default="azure_openai")
        item.add_argument("--teacher-reasoning", choices=("low", "high", "max"), default="high")
        item.add_argument("--max-turns", type=int, default=40)
        item.add_argument("--max-replacements", type=int, default=5)
        item.add_argument("--concurrency", type=int, default=4)
        item.add_argument("--timeout-multiplier", type=float, default=2)
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args)
    elif args.action == "run":
        run(args.campaign.resolve())
    else:
        collect(args.campaign.resolve())


if __name__ == "__main__":
    main()
