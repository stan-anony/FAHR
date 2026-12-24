#!/usr/bin/env python3
'Separate action-review sampling, posthoc unit annotation, training and deployment.'
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from fahr.capability_bank import (
    VERSION, ablation_selection, create_catalog, deploy_catalog, digest, write_json_new,
)
from fahr.evaluation import launch_rollout, read_catalog
from fahr.evaluation import rollout_options as shared_rollout_options
from fahr.evaluation import task_split as shared_task_split


def task_split(domain: str, split: str) -> tuple[Path, list[str]]:
    return shared_task_split(domain, split, ROOT)


def rollout_options(parser: argparse.ArgumentParser) -> None:
    shared_rollout_options(parser, ROOT)


def parser() -> argparse.ArgumentParser:
    main = argparse.ArgumentParser(description=__doc__)
    sub = main.add_subparsers(dest="command", required=True)
    catalog = sub.add_parser("catalog", help="Create stable skill-rule/memory-entry IDs without teacher calls")
    catalog.add_argument("domain", choices=("uspto", "appworld", "spreadsheetbench"))
    catalog.add_argument("--bank", type=Path)
    catalog.add_argument("--output", type=Path, required=True)

    collect = sub.add_parser("collect", help="Training split only; unchanged PASS/REPLACE review, no online placements")
    rollout_options(collect)
    collect.add_argument("--bank", type=Path)
    collect.add_argument("--catalog", type=Path, help="Optional reviewed/edited dependency catalog")
    collect.add_argument("--teacher-provider", choices=("gateway", "openai", "azure", "azure_openai", "openrouter", "passthrough"), default="gateway")
    collect.add_argument("--teacher-model", required=True)
    collect.add_argument("--teacher-reasoning-effort", default="high")
    collect.add_argument("--max-replacements-per-trial", type=int, default=5)
    collect.add_argument("--skip-domain-prompt", action="store_true")

    annotate = sub.add_parser("annotate", help="Independent completed-trajectory annotation, including PASS turns")
    annotate.add_argument("--catalog", type=Path, required=True)
    annotate.add_argument("--trials", type=Path, required=True)
    annotate.add_argument("--output", type=Path, required=True)
    annotate.add_argument("--teacher-provider", choices=("gateway", "openai", "azure", "azure_openai", "openrouter"), default="gateway")
    annotate.add_argument("--teacher-model", required=True)
    annotate.add_argument("--teacher-reasoning-effort", default="high")
    annotate.add_argument("--units-per-call", type=int, default=16)
    annotate.add_argument("--max-input-chars", type=int, default=180000)
    annotate.add_argument("--max-retries", type=int, default=2)
    annotate.add_argument("--successful-only", action="store_true", help="By default failures also inform retention, but never enter successful-only SFT")
    annotate.add_argument("--resume", action="store_true")

    build = sub.add_parser("build", help="Create matched baseline/selective SFT plus a physically pruned bank")
    build.add_argument("--catalog", type=Path, required=True)
    build.add_argument("--trials", type=Path, required=True)
    build.add_argument("--annotations", type=Path, required=True)
    build.add_argument("--output", type=Path, required=True)
    build.add_argument("--reward-threshold", type=float, default=1)
    build.add_argument("--confidence", type=float, default=0.7)
    build.add_argument("--min-internalize-trials", type=int, default=2)
    build.add_argument("--drop-unobserved", action="store_true", help="Unsafe experimental ablation; default keeps unseen units")

    ablate = sub.add_parser("ablate", help="Generate new removal/full/minimal banks, without executing trials")
    ablate.add_argument("--catalog", type=Path, required=True)
    ablate.add_argument("--report", type=Path)
    ablate.add_argument("--mode", choices=("remove", "full", "minimal"), default="remove")
    ablate.add_argument("--remove-unit", action="append", default=[])
    ablate.add_argument("--output", type=Path, required=True)

    evaluate = sub.add_parser("evaluate", help="Test split only, no teacher; supports all three dedicated environments")
    rollout_options(evaluate)
    evaluate.add_argument("--bank", type=Path, help="Omit for the minimal harness")
    return main


def launch(args) -> int:
    return launch_rollout(args, ROOT)


def main() -> int:
    args = parser().parse_args()
    if args.command == "catalog":
        bank = args.bank or ROOT / f"harness_bank/{args.domain}_student"
        catalog = create_catalog(bank, args.domain, ROOT)
        write_json_new(args.output, catalog)
        print(json.dumps({"version": VERSION, "catalog": str(args.output), "units": len(catalog["units"])}))
    elif args.command in ("collect", "evaluate"):
        return launch(args)
    elif args.command == "annotate":
        from fahr.posthoc_retention import annotate_job
        annotate_job(read_catalog(args.catalog), args.trials.resolve(), args.output.resolve(), ROOT,
                     provider=args.teacher_provider, model=args.teacher_model, reasoning=args.teacher_reasoning_effort,
                     units_per_call=args.units_per_call, max_input_chars=args.max_input_chars,
                     max_retries=args.max_retries, include_failed=not args.successful_only, resume=args.resume)
    elif args.command == "build":
        from fahr.posthoc_retention import build_posthoc
        report = build_posthoc(read_catalog(args.catalog), args.trials.resolve(), args.annotations.resolve(),
                               args.output.resolve(), ROOT, reward_threshold=args.reward_threshold,
                               confidence=args.confidence, min_internalize_trials=args.min_internalize_trials,
                               drop_unobserved=args.drop_unobserved)
        print(json.dumps({k: v for k, v in report.items() if k != "unit_decisions"}, ensure_ascii=False, indent=2))
    else:
        catalog = read_catalog(args.catalog)
        units = {u["unit_id"]: u for u in catalog["units"]}
        if args.mode == "full":
            selected = set(units)
        elif args.mode == "minimal":
            selected = set()
        else:
            if not args.report or not args.remove_unit:
                raise ValueError("remove mode requires --report and one or more --remove-unit")
            report = json.loads(args.report.read_text())
            if report["catalog_sha256"] != digest(catalog):
                raise ValueError("Selection report/catalog mismatch")
            selected = ablation_selection(units, set(report["deployed_unit_ids"]), set(args.remove_unit))
        result = deploy_catalog(catalog, selected, args.output, audit={"mode": args.mode, "removed_units": args.remove_unit})
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
