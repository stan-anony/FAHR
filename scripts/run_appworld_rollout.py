#!/usr/bin/env python3
'Launch an AppWorld reviewed rollout via Harbor.'
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fahr.rollout import build_rollout_command, load_task_ids, run_rollout  # noqa: E402

AGENT = "envs.appworld.agent:AppWorldMinisweAgent"
ENVIRONMENT = "envs.appworld.harbor_environment:AppWorldDockerEnvironment"
GENERIC_AGENT = "fahr.harness:FAHRMinisweAgent"
GENERIC_ENVIRONMENT = "docker"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--components", type=Path, required=True)
    parser.add_argument("--teacher-middleware-factory")
    parser.add_argument("--tasks-file", type=Path, required=True)
    parser.add_argument("--attempts", type=int, required=True)
    parser.add_argument("--concurrency", type=int, required=True)
    parser.add_argument("--student-model", required=True)
    parser.add_argument("--student-base-url")
    parser.add_argument("--student-reasoning-prefill", choices=("none", "think"), default="none")
    parser.add_argument("--student-reasoning-effort")
    parser.add_argument(
        "--student-reasoning-enabled",
        action=argparse.BooleanOptionalAction,
        default=None,
    )
    parser.add_argument(
        "--teacher-provider",
        choices=("openai", "openrouter", "azure", "azure_openai", "gateway", "passthrough"),
        required=True,
    )
    parser.add_argument("--teacher-model", required=True)
    parser.add_argument("--teacher-reasoning-effort", required=True)
    parser.add_argument("--job-name", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--max-replacements-per-trial", type=int, default=5)
    parser.add_argument("--student-max-turns", type=int, default=40)
    parser.add_argument("--max-retries", type=int, default=2)
    parser.add_argument("--student-harness-dir")
    parser.add_argument("--agent-timeout-multiplier", type=float)
    parser.add_argument("--teacher-prompt-suffix")
    parser.add_argument("--teacher-prompt-path")
    parser.add_argument(
        "--fine-placement",
        action="store_true",
        help="Same meaning as the fahr CLI flag: selective internalization labels.",
    )
    parser.add_argument("--skip-domain-prompt", action="store_true")
    return parser


def main() -> None:
    args = _parser().parse_args()
    tasks = load_task_ids(args.tasks_file)
    command = build_rollout_command(
        repo_root=REPO_ROOT,
        dataset=args.dataset,
        components_dir=args.components,
        teacher_middleware_factory=args.teacher_middleware_factory,
        tasks=tasks,
        attempts=args.attempts,
        concurrency=args.concurrency,
        student_model=args.student_model,
        student_base_url=args.student_base_url,
        student_reasoning_effort=args.student_reasoning_effort,
        student_reasoning_enabled=args.student_reasoning_enabled,
        teacher_provider=args.teacher_provider,
        teacher_model=args.teacher_model,
        teacher_reasoning_effort=args.teacher_reasoning_effort,
        job_name=args.job_name,
        output_dir=args.output_dir,
        max_replacements_per_trial=args.max_replacements_per_trial,
        student_max_turns=args.student_max_turns,
        max_retries=args.max_retries,
        student_harness_dir=args.student_harness_dir,
        agent_timeout_multiplier=args.agent_timeout_multiplier,
        teacher_prompt_suffix=args.teacher_prompt_suffix,
        teacher_prompt_path=args.teacher_prompt_path,
        student_reasoning_prefill=args.student_reasoning_prefill,
        fine_placement=args.fine_placement,
        skip_domain_prompt=args.skip_domain_prompt,
    )

    agent_idx = command.index("--agent")
    env_idx = command.index("--env")
    if command[agent_idx + 1] != GENERIC_AGENT or command[env_idx + 1] != GENERIC_ENVIRONMENT:
        raise RuntimeError(
            "fahr.rollout.build_rollout_command no longer emits the expected "
            "generic --agent/--env defaults; update this wrapper's substitution logic"
        )
    command[agent_idx + 1] = AGENT
    command[env_idx + 1] = ENVIRONMENT

    sys.exit(run_rollout(command))


if __name__ == "__main__":
    main()
