#!/usr/bin/env python3
'Build length-matched frequency/random pruning controls and the FAHR harness.'
from __future__ import annotations

import argparse
import itertools
import json
import math
import random
from collections import defaultdict
import sys
from functools import lru_cache
from pathlib import Path

from tokenizers import Tokenizer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fahr.capability_bank import (
    bank_digest, dependency_closure, deploy_catalog, digest, render_markdown, validate_catalog, write_json_new,
)
from fahr.harness_finalize import _validate_runtime, repair_runtime_dependencies
from fahr.online_capability_data import EXHAUSTED_REASON, ONLINE_VERSION

PRESETS = {
    "spreadsheetbench": (
        ROOT / "out/spreadsheetbench-training",
        ROOT / "runs/train/spreadsheetbench-training/merged_hf/tokenizer.json",
    ),
    "uspto": (
        ROOT / "out/uspto-training",
        ROOT / "runs/train/uspto-training/merged_hf/tokenizer.json",
    ),
    "appworld": (
        ROOT / "out/appworld-training",
        ROOT / "runs/train/appworld-unit-deepseek-selective-lora-35k-4gpu-seed42/merged_hf/tokenizer.json",
    ),
}
APPWORLD_FIXED_DOCS = frozenset({"memory.md", "skills/appworld-workflow/files.md"})
SEEDS = (42, 43, 44)


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def source_run_root(report: dict) -> Path:

    root = Path(report["source_run"])
    if root.is_dir():
        return root
    fallback = ROOT / "runs" / root.name
    if fallback.is_dir():
        return fallback
    raise FileNotFoundError(f"Archived trial tree not found for source_run={root!s} (also tried {fallback!s})")


def trial_retention_ratings(reviews, known_units, catalog_hash):

    max_confidence = {}
    cited = set()
    for review in reviews:
        if "capability_labels" not in review and review.get("decision") == "PASS" and review.get("reason") == EXHAUSTED_REASON:
            continue
        if review.get("capability_catalog_sha256") != catalog_hash:
            raise ValueError("Teacher vote catalog mismatch")
        version = review.get("capability_version")
        if version != ONLINE_VERSION:
            raise ValueError("Maximum-confidence teacher retention requires five-point confidence ratings "
                             f"({ONLINE_VERSION}), got capability_version={version!r}")
        seen = set()
        for label in review["capability_labels"]:
            uid, placement = label["unit_id"], label["placement"]
            if uid not in known_units or uid in seen or placement not in ("RETAIN", "INTERNALIZE"):
                raise ValueError("Invalid unit or placement in teacher capability label")
            seen.add(uid)
            cited.add(uid)
            if placement == "RETAIN":
                rating = label["confidence"]
                if type(rating) is not int or not 1 <= rating <= 5:
                    raise ValueError("Expected an integer confidence rating from 1 to 5")
                max_confidence[uid] = max(max_confidence.get(uid, 0), rating)
    return max_confidence, cited


def archived_retention_confidence(report: dict, known_units: set[str]) -> tuple[dict[str, int], dict[str, int]]:

    root = source_run_root(report)
    confidence = defaultdict(int)
    trial_counts = defaultdict(int)
    seen = set()
    n_trials = 0
    for record in report["trajectory_provenance"]:
        store = root / record["store"]
        if store in seen:
            raise ValueError(f"Repeated trial: {store}")
        seen.add(store)
        result = read_json(store.parent.parent / "result.json")
        reward = (result.get("verifier_result") or {}).get("rewards", {}).get("reward")
        if (result.get("exception_info") or reward is None or not math.isfinite(float(reward))
                or float(reward) < report["reward_threshold"]):
            continue
        raw = (store / "trial/trajectory.jsonl").read_bytes()
        if digest(raw) != record["trajectory_sha256"]:
            raise ValueError(f"Trajectory checksum mismatch: {store}")
        reviews = (json.loads(line)["review"] for line in raw.splitlines() if line.strip())
        trial_max, cited = trial_retention_ratings(reviews, known_units, report["catalog_sha256"])
        for uid in cited:
            trial_counts[uid] += 1
        for uid, rating in trial_max.items():
            confidence[uid] = max(confidence[uid], rating)
        n_trials += 1
    if n_trials != report["training_sessions"]:
        raise ValueError("Replayed eligible trial count disagrees with the original selection report")
    return dict(confidence), dict(trial_counts)


def build(output: Path, tokenizer_path: Path, *, domain: str = "spreadsheetbench",
          confidence_threshold: int | None = None, reference: Path | None = None) -> dict:
    if confidence_threshold is not None and (type(confidence_threshold) is not int or not 1 <= confidence_threshold <= 5):
        raise ValueError("confidence_threshold must be an integer in [1, 5] (five-point teacher confidence)")
    reference = reference or PRESETS[domain][0]
    catalog = read_json(reference / "catalog.json")
    units = validate_catalog(catalog)
    if catalog["domain"] != domain:
        raise ValueError(f"Unexpected catalog domain for {domain}")
    docs = tuple(sorted(catalog["files"]))
    selection = read_json(reference / "selection_report.json")
    final = read_json(reference / "finalized-minimal/finalization_report.json")
    evidence = reference / "finalized-minimal/deploy_bank"
    evidence_ids = set(final["final_retained_unit_ids"])
    if (selection["catalog_sha256"] != digest(catalog)
            or final["original_catalog_sha256"] != digest(catalog)
            or final["final_bank_sha256"] != bank_digest(evidence)):
        raise ValueError("The evidence bank, selection report and catalog no longer match")
    appworld = domain == "appworld"
    edges = final["semantic_dependency_edges"]
    if appworld:
        for edge in edges:
            origin, prerequisite = edge["from_unit"], edge["required_unit"]
            if not {origin, prerequisite} <= evidence_ids:
                raise ValueError("Final semantic dependencies must link two deployed units")
            units[origin]["depends_on"] = sorted(set(units[origin]["depends_on"]) | {prerequisite})
    elif (edges or final["completion_added_unit_ids"]
          or any(doc["changed"] for doc in final["document_provenance"].values())):
        raise ValueError("This control requires an evidence bank without semantic edits or added dependencies")

    source = Path(catalog["source_bank"]).resolve()
    output = output.resolve()
    if any(output.is_relative_to(path) or path.is_relative_to(output) for path in (source, reference.resolve())):
        raise ValueError("Choose a fresh output directory outside the source and evidence trees")
    if output.exists():
        raise FileExistsError(output)

    tokenizer = Tokenizer.from_file(str(tokenizer_path))

    def count(text: str) -> int:
        return len(tokenizer.encode(text, add_special_tokens=False).ids)

    pools = {path: tuple(sorted(uid for uid, u in units.items() if u.get("path") == path)) for path in docs}
    text_ids = {uid for uid, u in units.items() if u["kind"] in ("memory_entry", "skill_rule")}
    if not docs or any(not ids for ids in pools.values()) or set().union(*pools.values()) != text_ids:
        raise ValueError(f"Unexpected document inventory for {domain}")
    protected = set(units) - text_ids
    if appworld:
        if not APPWORLD_FIXED_DOCS <= pools.keys():
            raise ValueError("AppWorld bootstrap documents are missing")
        protected.update(uid for path in APPWORLD_FIXED_DOCS for uid in pools[path])
        protected.update(edge[key] for edge in edges for key in ("from_unit", "required_unit"))
        if not protected <= evidence_ids:
            raise ValueError("The evidence bank must retain all protected AppWorld units")
    eligible = text_ids - protected
    repaired, _, _ = repair_runtime_dependencies(catalog, protected)
    units = {u["unit_id"]: u for u in repaired["units"]}

    @lru_cache(maxsize=None)
    def render(path: str, ids: tuple[str, ...]) -> str:
        if len(ids) == len(pools[path]):
            return (source / path).read_text(encoding="utf-8")
        return render_markdown(repaired["files"][path]["prefix"], [units[uid] for uid in ids])

    @lru_cache(maxsize=None)
    def rendered_tokens(path: str, ids: tuple[str, ...]) -> int:
        return count(render(path, ids))

    def document_ids(ids: set[str], path: str) -> tuple[str, ...]:
        return tuple(uid for uid in pools[path] if uid in ids)

    target = {}
    for path in docs:
        rendered = render(path, document_ids(evidence_ids, path))
        deployed = (evidence / path).read_text(encoding="utf-8")
        if rendered != deployed:
            strip_blank = lambda text: [line for line in text.splitlines() if line.strip()]
            if not appworld or strip_blank(rendered) != strip_blank(deployed) or count(rendered) != count(deployed):
                raise ValueError(f"Evidence document does not match the shared renderer: {path}")
        target[path] = count(deployed)
    target_total = sum(target.values())
    decisions = selection["unit_decisions"]
    frequency = {
        uid: sum(decisions[uid]["counts"].get(label, 0) for label in ("RETAIN", "INTERNALIZE"))
        for uid in eligible
    }
    plans = {}
    for seed in ((None,) if confidence_threshold is not None else (None, *SEEDS)):
        name = "frequency" if seed is None else f"random-seed{seed}"
        order = sorted(eligible)
        if seed is None:
            order.sort(key=lambda uid: (-frequency[uid], uid))
        else:
            random.Random(seed).shuffle(order)
        ranked = [[uid for uid in order if units[uid]["path"] == path] for path in docs]
        prefixes = [range(0 if protected.intersection(pools[path]) else 1, len(ranking) + 1)
                    for path, ranking in zip(docs, ranked)]
        best = None
        for lengths in itertools.product(*prefixes):
            selected = protected | {uid for ranking, k in zip(ranked, lengths) for uid in ranking[:k]}
            chosen = dependency_closure(units, selected)
            tokens = {path: rendered_tokens(path, document_ids(chosen, path)) for path in docs}
            delta = abs(sum(tokens.values()) - target_total)
            if delta * 50 > target_total:
                continue
            key = (sum(abs(tokens[path] - target[path]) for path in docs), delta, lengths)
            if best is None or key < best[0]:
                best = (key, selected, chosen, tokens)
        if best is None:
            raise ValueError(f"{name} has no ranked prefixes within 2% of {target_total} tokens")
        _, selected, chosen, tokens = best
        plans[name] = (seed, selected, chosen, tokens)

    supplementary = []
    unit_confidence = {}
    if confidence_threshold is not None:
        confidence, replayed_counts = archived_retention_confidence(selection, set(units))
        observed = {uid: replayed_counts.get(uid, 0) for uid in eligible}
        if observed != frequency:
            raise ValueError("Replayed eligible trial citation counts disagree with the original selection report")
        _, frequency_selected, _, _ = plans["frequency"]
        remaining = eligible - frequency_selected
        unit_confidence = {uid: confidence.get(uid, 0) for uid in sorted(eligible)}
        supplementary = sorted(uid for uid in remaining if unit_confidence[uid] >= confidence_threshold)
        selected_r = frequency_selected | set(supplementary)
        chosen_r = dependency_closure(units, selected_r)
        tokens_r = {path: rendered_tokens(path, document_ids(chosen_r, path)) for path in docs}
        plans["frequency-high-confidence"] = (None, selected_r, chosen_r, tokens_r)

    summary = {
        "source_bank": str(source), "source_bank_sha256": catalog["source_bank_sha256"],
        "selection_report": str(reference / "selection_report.json"),
        "evidence_bank": str(evidence), "evidence_bank_sha256": final["final_bank_sha256"],
        "tokenizer": str(tokenizer_path), "tokenizer_sha256": digest(tokenizer_path.read_bytes()),
        "target_document_tokens": target, "target_total_tokens": target_total, "tolerance_percent": 2,
        "ranked_prefix_objective": "minimize summed per-document token deviations, then total deviation, then prefix lengths",
        "frequency_metric": "distinct eligible training trials citing the unit (RETAIN + INTERNALIZE), ties by ascending unit ID",
        "full_document_tokens": {path: count((source / path).read_text(encoding="utf-8")) for path in docs},
        "variants": {},
    }
    if confidence_threshold is not None:
        summary.update(
            confidence_threshold=confidence_threshold,
            retention_confidence=unit_confidence,
            supplementary_retained_unit_ids=supplementary,
            frequency_set_definition="per-document frequency-ranked prefixes, length matched to the reference bank",
            high_confidence_definition="eligible units outside the frequency-selected set whose maximum RETAIN confidence "
                                        "across eligible trials is >= confidence_threshold; not length matched",
        )
    if appworld:
        summary["fixed_bootstrap_documents"] = sorted(APPWORLD_FIXED_DOCS)
        summary["protected_text_unit_ids"] = sorted(protected & text_ids)
    manifest = read_json(evidence / "manifest.json")
    output.mkdir(parents=True, exist_ok=False)
    for name, (seed, selected, chosen, expected) in plans.items():
        checked, closure, audit = repair_runtime_dependencies(catalog, selected)
        if closure != chosen or audit["unresolved_runtime_documents"]:
            raise ValueError(f"Unresolved runtime dependency in {name}")
        dest = output / name
        result = deploy_catalog(checked, selected, dest, audit={"control": name, "seed": seed})
        runtime = _validate_runtime(checked, chosen, dest, audit["runtime_inventory"])
        tokens = {path: count((dest / path).read_text(encoding="utf-8")) for path in docs}
        if result["manifest"] != manifest or set(result["deployed_unit_ids"]) != chosen or tokens != expected:
            raise ValueError(f"Unexpected deployed manifest, unit IDs or document lengths in {name}")
        total = sum(tokens.values())
        info = {
            "bank": str(dest), "bank_sha256": bank_digest(dest), "seed": seed,
            "document_tokens": tokens, "total_tokens": total, "delta_tokens": total - target_total,
            "units": len(chosen), "dependency_added_unit_ids": sorted(chosen - selected),
            "runtime_validation": runtime["status"],
        }
        if name == "frequency-high-confidence":
            info["supplementary_retained_unit_ids"] = supplementary
            info["length_matched"] = False
        else:
            info["length_matched"] = True
        summary["variants"][name] = info
    write_json_new(output / "summary.json", summary)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--domain", choices=sorted(PRESETS), default="spreadsheetbench")
    parser.add_argument("--output", type=Path, help="Fresh output directory")
    parser.add_argument("--tokenizer", type=Path, help="Local Qwen tokenizer.json")
    parser.add_argument("--confidence-threshold", type=int, nargs="?", const=5, default=None,
                        help="Build the FAHR harness (h_f plus maximum-confidence supplementary retention, default gamma=5). "
                             "Requires five-point (online-capabilities-v3-five-point) teacher confidence labels. "
                             "Omit for the length-matched frequency/random controls.")
    parser.add_argument("--reference", type=Path, help="Collection build directory with catalog, selection report and finalized-minimal reference")
    args = parser.parse_args()
    suffix = ("frequency-high-confidence" if args.confidence_threshold is not None
              else "exp4-matched-length")
    output = args.output or ROOT / "out" / f"{args.domain}-{suffix}"
    tokenizer = args.tokenizer or PRESETS[args.domain][1]
    summary = build(output, tokenizer.resolve(), domain=args.domain,
                    confidence_threshold=args.confidence_threshold, reference=args.reference)
    for name, info in summary["variants"].items():
        print(f"{name}: {info['total_tokens']} tokens ({info['delta_tokens']:+d}), {info['units']} units → {info['bank']}")


if __name__ == "__main__":
    main()
