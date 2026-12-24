#!/usr/bin/env python3
'One incremental teacher review: PASS/REPLACE plus sparse capability-unit labels.'
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from scripts.run_posthoc_selective import launch, read_catalog, rollout_options
from fahr.capability_bank import ablation_selection, create_catalog, deploy_catalog, digest, write_json_new


def parser():
    main = argparse.ArgumentParser(description=__doc__)
    sub = main.add_subparsers(dest="command", required=True)
    collect = sub.add_parser("collect", help="Joint action review and unit attribution; no posthoc teacher pass")
    rollout_options(collect)
    collect.add_argument("--bank", type=Path)
    collect.add_argument("--catalog", type=Path)
    collect.add_argument("--teacher-provider", choices=("gateway", "openai", "azure", "azure_openai", "openrouter"), default="gateway")
    collect.add_argument("--teacher-model", required=True)
    collect.add_argument("--teacher-reasoning-effort", default="high")
    collect.add_argument("--max-replacements-per-trial", type=int, default=5)
    collect.add_argument("--skip-domain-prompt", action="store_true")
    catalog = sub.add_parser("catalog", help="Optional reviewable capability catalog, before sampling")
    catalog.add_argument("domain", choices=("uspto", "appworld", "spreadsheetbench"))
    catalog.add_argument("--bank", type=Path)
    catalog.add_argument("--output", type=Path, required=True)
    build = sub.add_parser("build", help="No teacher calls: matched SFT datasets and fine-grained deployment")
    build.add_argument("--catalog", type=Path, required=True)
    build.add_argument("--trials", type=Path, required=True)
    build.add_argument("--output", type=Path, required=True)
    build.add_argument("--reward-threshold", type=float, default=0)
    build.add_argument("--confidence", type=float, default=0.7, help="Legacy compatibility only; does not change labels or masks")
    build.add_argument("--min-internalize-trials", type=int, default=1, help="Default 1; larger values are an explicit evidence-count ablation")
    finalize = sub.add_parser("finalize", help="Document-level semantic completion and static runtime acceptance; leaves raw build untouched")
    finalize.add_argument("--catalog", type=Path, required=True)
    finalize.add_argument("--report", type=Path, required=True)
    finalize.add_argument("--output", type=Path, required=True)
    finalize.add_argument("--teacher-provider", choices=("gateway", "openai", "azure", "azure_openai", "openrouter"), default="gateway")
    finalize.add_argument("--teacher-model", required=True)
    finalize.add_argument("--teacher-reasoning-effort", default="high")
    finalize.add_argument("--max-rounds", type=int, default=3)
    finalize.add_argument("--max-retries", type=int, default=2)
    finalize.add_argument("--max-input-chars", type=int, default=160000)
    finalize.add_argument("--max-added-units", type=int, default=3, help="Maximum cumulative restored document units; 0 disables restoration")
    finalize.add_argument("--max-added-text-chars", type=int, default=1024, help="Maximum restored rule/memory characters, excluding runtime code")
    finalize.add_argument("--resume", action="store_true")
    evaluate = sub.add_parser("evaluate", help="Test split, no teacher, minimal or deployed student bank")
    rollout_options(evaluate)
    evaluate.add_argument("--bank", type=Path)
    ablate = sub.add_parser("ablate", help="Create a dependency-aware unit-removal/full/minimal bank")
    ablate.add_argument("--catalog", type=Path, required=True)
    ablate.add_argument("--report", type=Path)
    ablate.add_argument("--mode", choices=("remove", "full", "minimal"), default="remove")
    ablate.add_argument("--remove-unit", action="append", default=[])
    ablate.add_argument("--output", type=Path, required=True)
    return main


def main():
    args = parser().parse_args()
    if args.command in ("collect", "evaluate"):
        args.online_units = args.command == "collect"
        args.job_name = args.job_name or f"{args.domain}-online-units-v2-binary-{args.command}-{datetime.now():%Y%m%d-%H%M%S}"
        return launch(args)
    if args.command == "catalog":
        catalog = create_catalog(args.bank or ROOT / f"harness_bank/{args.domain}_student", args.domain, ROOT)
        write_json_new(args.output, catalog)
        print(json.dumps({"catalog": str(args.output), "units": len(catalog["units"])}))
        return 0
    catalog = read_catalog(args.catalog)
    if args.command == "finalize":
        from fahr.harness_finalize import finalize_harness
        report = finalize_harness(catalog, json.loads(args.report.read_text()), args.output,
                                  provider=args.teacher_provider, model=args.teacher_model,
                                  reasoning=args.teacher_reasoning_effort, resume=args.resume,
                                  max_rounds=args.max_rounds, max_retries=args.max_retries,
                                  max_input_chars=args.max_input_chars, max_added_units=args.max_added_units,
                                  max_added_text_chars=args.max_added_text_chars)
        print(json.dumps({"status": report["status"], "final_bank": report["final_bank"],
                          "added_units": len(report["completion_added_unit_ids"]),
                          "teacher_calls_this_invocation": report["teacher_calls_this_invocation"]}, ensure_ascii=False, indent=2))
        return 0
    if args.command == "build":
        from fahr.online_capability_data import build_online
        report = build_online(catalog, args.trials.resolve(), args.output.resolve(), ROOT,
                              reward_threshold=args.reward_threshold, confidence=args.confidence,
                              min_internalize_trials=args.min_internalize_trials)
        print(json.dumps({k: v for k, v in report.items() if k not in ("unit_decisions", "unit_event_counts", "trajectory_provenance")}, ensure_ascii=False, indent=2))
    else:
        units = {u["unit_id"]: u for u in catalog["units"]}
        if args.mode == "full":
            selected = set(units)
        elif args.mode == "minimal":
            selected = set()
        else:
            if not args.report or not args.remove_unit:
                raise ValueError("remove mode requires --report and --remove-unit")
            report = json.loads(args.report.read_text())
            if report["catalog_sha256"] != digest(catalog):
                raise ValueError("Report/catalog mismatch")
            selected = ablation_selection(units, set(report["deployed_unit_ids"]), set(args.remove_unit))
        print(json.dumps(deploy_catalog(catalog, selected, args.output,
                         audit={"mode": args.mode, "removed_units": args.remove_unit}), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
