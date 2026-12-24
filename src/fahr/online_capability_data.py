from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from fahr.capability_bank import dependency_closure, deploy_catalog, digest, validate_catalog, write_json_new
from fahr.posthoc_retention import validate_labels
from fahr.capability_trajectories import load_capability_events

ONLINE_VERSION = "online-capabilities-v3-five-point"
BINARY_V2 = "online-capabilities-v2-binary"
LEGACY_ONLINE_VERSION = "online-capabilities-v1"
READABLE_VERSIONS = frozenset((LEGACY_ONLINE_VERSION, BINARY_V2, ONLINE_VERSION))
EXHAUSTED_REASON = "replacement budget exhausted; candidate passed without review"


def confidence_strength(score, version: str) -> float:
    if version == ONLINE_VERSION:
        if type(score) is not int or not 1 <= score <= 5:
            raise ValueError("Expected an integer confidence rating from 1 to 5")
        return (score - 1) / 4
    if version in (BINARY_V2, LEGACY_ONLINE_VERSION) and type(score) in (int, float) and 0 <= score <= 1:
        return float(score)
    raise ValueError("Unknown confidence scale or invalid legacy confidence")


def validate_online_labels(labels, units, events, version):
    normalized = [{**label, "confidence": confidence_strength(label["confidence"], version)} for label in labels]
    validate_labels(normalized, units, events)


def event_labels(events: list[dict[str, Any]], payload: dict[str, Any], catalog: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, int]]:

    units = {u["unit_id"]: u for u in catalog["units"]}
    labels = []
    counts = {"reviewed_turns": 0, "reviewed_pass_turns": 0, "reviewed_replace_turns": 0, "budget_bypassed_turns": 0, "labeled_turns": 0}
    for index, (event, evidence) in enumerate(zip(events, payload["events"], strict=True)):
        review = event["review"]
        version = review.get("capability_version")
        if version not in READABLE_VERSIONS:
            if (review.get("decision") == "PASS" and review.get("reason") == EXHAUSTED_REASON
                    and "capability_labels" not in review):
                counts["budget_bypassed_turns"] += 1
                continue
            raise ValueError("Trajectory lacks online capability labels; coarse/posthoc data cannot be relabeled without teacher calls")
        if review.get("capability_catalog_sha256") != digest(catalog):
            raise ValueError("Online review catalog hash mismatch")
        raw = review.get("capability_labels")
        if not isinstance(raw, list):
            raise ValueError("Online capability_labels must be explicitly supplied")
        subset = {label["unit_id"]: units.get(label["unit_id"]) for label in raw}
        if any(unit is None for unit in subset.values()):
            raise ValueError("Unknown online unit ID")
        if any(e["event_index"] != 0 for label in raw for e in label["evidence"] + label["masked_spans"]):
            raise ValueError("Stored online labels must refer to their current event")
        validate_online_labels(raw, subset, [evidence], version)
        allowed = {"INTERNALIZE", "RETAIN", "UNCERTAIN"} if version == LEGACY_ONLINE_VERSION else {"INTERNALIZE", "RETAIN"}
        if any(label["placement"] not in allowed for label in raw):
            raise ValueError("Online binary reviews must use only INTERNALIZE or RETAIN")
        counts["reviewed_turns"] += 1
        counts["reviewed_pass_turns" if review["decision"] == "PASS" else "reviewed_replace_turns"] += 1
        if raw:
            counts["labeled_turns"] += 1
        for label in raw:
            if label["placement"] == "UNCERTAIN":
                label = {**label, "placement": "RETAIN", "masked_spans": []}
            labels.append({**label, "evidence": [{**e, "event_index": index} for e in label["evidence"]],
                           "masked_spans": [{**s, "event_index": index} for s in label["masked_spans"]]})
    return labels, counts


def trial_votes(labels: list[dict[str, Any]], units: dict[str, dict[str, Any]], *, confidence: float) -> dict[str, Any]:

    grouped = {uid: [] for uid in units}
    for label in labels:
        if label["unit_id"] not in units or label["placement"] not in ("INTERNALIZE", "RETAIN"):
            raise ValueError("Trial votes require known binary capability labels")
        grouped[label["unit_id"]].append(label)
    votes = []
    for uid, observed in grouped.items():
        if not observed:
            continue
        retained = [l for l in observed if l["placement"] == "RETAIN"]
        if retained:
            chosen = retained[0]
        else:
            chosen = observed[0]
        votes.append(chosen)
    return {"labels": votes}


def select_binary_units(catalog: dict[str, Any], votes: list[dict[str, Any]], *, confidence: float,
                        min_internalize_trials: int = 1) -> dict[str, Any]:
    from collections import Counter
    units = {u["unit_id"]: u for u in catalog["units"]}
    counts = {uid: Counter() for uid in units}
    for trial in votes:
        seen = set()
        for label in trial["labels"]:
            uid, placement = label["unit_id"], label["placement"]
            if uid not in units or uid in seen or placement not in ("INTERNALIZE", "RETAIN"):
                raise ValueError("Invalid binary trial vote")
            counts[uid][placement] += 1
            seen.add(uid)
    selected, decisions = set(), {}
    for uid, count in counts.items():
        if count["RETAIN"]:
            reason = "teacher_retain_conflict" if count["INTERNALIZE"] else "teacher_retain"
        elif count["INTERNALIZE"] >= min_internalize_trials:
            reason = "internalization_candidate"
        else:
            reason = "unobserved_or_insufficient_evidence_keep"
        placement = "INTERNALIZE" if reason == "internalization_candidate" else "RETAIN"
        if placement == "RETAIN":
            selected.add(uid)
        decisions[uid] = {"placement": placement, "reason": reason, "counts": dict(count),
                          "conflict": bool(count["INTERNALIZE"] and count["RETAIN"])}
    closure = dependency_closure(units, selected)
    for uid in closure - selected:
        decisions[uid].update(placement="RETAIN", reason="dependency_required_keep")
    return {"version": ONLINE_VERSION, "catalog_sha256": digest(catalog), "annotation_count": len(votes),
            "selection_policy": "teacher-binary-no-confidence-veto-v1",
            "confidence_threshold": None, "confidence_option_legacy": confidence,
            "confidence_affects_selection": False, "min_internalize_trials": min_internalize_trials,
            "selected_unit_ids": sorted(selected), "deployed_unit_ids": sorted(closure),
            "retained_unit_ids": sorted(closure), "internalized_candidate_unit_ids": sorted(set(units) - closure),
            "dependency_added_unit_ids": sorted(closure - selected), "unit_decisions": decisions,
            "interpretation": "Teacher placements preserved independently of confidence; real RETAIN conflicts and unobserved units stay retained. Dependency additions are explicit."}


def online_payload(events, reward, exception):
    from fahr.dataset_utils import prompt_messages
    from fahr.posthoc_retention import _message_text, trajectory_payload
    payload = trajectory_payload(events, reward=reward, exception=exception)
    for index, event in enumerate(events):
        payload["events"][index]["context_text"] = "\n".join(
            f"[{m['role']}]\n{_message_text(m)}" for m in prompt_messages(event))
    return payload


def build_online(catalog: dict[str, Any], root: Path, output: Path, repo_root: Path, *, reward_threshold: float = 0,
                 confidence: float = 0.7, min_internalize_trials: int = 1) -> dict[str, Any]:
    from collections import Counter
    from fahr.dataset_utils import assert_student_only, conversation_messages, reasoning_leaks_review, trial_result
    from fahr.posthoc_retention import training_stores
    from fahr.sft_typed import _event_assistant_indices
    from fahr.span_mask import response_fields, validate_spans

    if not math.isfinite(reward_threshold) or not 0 <= reward_threshold <= 1 or not 0 <= confidence <= 1 or min_internalize_trials < 1:
        raise ValueError("Invalid build thresholds")
    units = validate_catalog(catalog)
    stores = training_stores(root, catalog, repo_root)
    config = json.loads((root / "config.json").read_text())
    agent = config["agents"][0]
    if agent["name"] not in ("fahr.online_capability:OnlineCapabilityAgent",
                             "envs.appworld.online_capability_agent:OnlineCapabilityAppWorldAgent"):
        raise ValueError("Build requires an online-capability sampling job, not the coarse or posthoc reviewer")
    votes, rows, baselines, provenance = [], [], [], []
    totals = Counter()
    unit_counts = {uid: Counter() for uid in units}
    for store in stores:
        raw = (store / "trial/trajectory.jsonl").read_bytes()
        events = load_capability_events(store, catalog["domain"])
        reward, exception = trial_result(store)
        if reward is None or exception is not None or reward < reward_threshold:
            totals["excluded_trials"] += 1
            continue
        payload = online_payload(events, reward, exception)
        labels, counts = event_labels(events, payload, catalog)
        totals.update(counts)
        provenance.append({"store": store.relative_to(root).as_posix(), "trajectory_sha256": digest(raw)})
        for label in labels:
            unit_counts[label["unit_id"]][label["placement"]] += 1
        votes.append(trial_votes(labels, units, confidence=confidence))
        messages = conversation_messages(events[-1])
        assert_student_only(messages)
        serialized = json.dumps(messages, ensure_ascii=False)
        if any(marker in serialized for marker in ("/student_capabilities/", "capability_labels", "capability_catalog_sha256")):
            raise ValueError("Online reviewer metadata leaked into student training messages")
        indices = _event_assistant_indices(events, messages)
        row = {"task_id": events[-1]["task_id"], "trial": events[-1]["trial"], "turns": len(events),
               "replacements": sum(e["review"]["decision"] == "REPLACE" for e in events), "kind": "session",
               "messages": messages, "masked_reasoning_turns": [indices[i] for i, e in enumerate(events)
                    if e["review"]["decision"] == "REPLACE" and reasoning_leaks_review(e["accepted"])],
               "masked_assistant_turns": [], "masked_spans": []}
        baselines.append({**row, "masked_spans": []})
        spans = {}
        for label in labels:
            if label["placement"] == "RETAIN":
                for span in label["masked_spans"]:
                    key = span["event_index"], span["field"], span["text"]
                    spans[key] = {"field": span["field"], "text": span["text"]}
        for i in range(len(events)):
            per_turn = [s for (event_index, field, text), s in spans.items() if event_index == i]
            checked = validate_spans(response_fields(conversation_messages(events[i])[-1]), per_turn)
            row["masked_spans"].extend({"assistant_index": indices[i], **s} for s in checked)
        rows.append(row)
    if not rows or not totals["reviewed_turns"]:
        raise ValueError("No eligible reviewed training sessions; no output created")
    report = select_binary_units(catalog, votes, confidence=confidence, min_internalize_trials=min_internalize_trials)
    report.update({"version": ONLINE_VERSION, "catalog_version": catalog["version"], "source_run": str(root.resolve()),
                   "reward_threshold": reward_threshold, "retention_population": "same nonexception eligible trials as SFT",
                   "training_sessions": len(rows), "masked_spans": sum(len(r["masked_spans"]) for r in rows),
                   "turn_counts": dict(totals), "unit_event_counts": {uid: dict(c) for uid, c in unit_counts.items()},
                   "trajectory_provenance": provenance, "extra_offline_teacher_calls": 0,
                   "budget_behavior": "Original replacement-budget bypass preserved; skipped turns are unobserved, never INTERNALIZE"})
    if output.exists():
        raise FileExistsError("Use a new build output; existing experiments are never overwritten")
    output.mkdir(parents=True)
    for filename, data in (("baseline.jsonl", baselines), ("selective.jsonl", rows)):
        with (output / filename).open("x", encoding="utf-8") as handle:
            for row in data:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    write_json_new(output / "catalog.json", catalog)
    write_json_new(output / "selection_report.json", report)
    deploy_catalog(catalog, set(report["selected_unit_ids"]), output / "deploy_bank",
                   audit={"selection_version": ONLINE_VERSION, "selection_report": str(output / "selection_report.json")})
    return report
