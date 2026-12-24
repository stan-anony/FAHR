from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from deepagents_harbor.message_content import assistant_text
from fahr.dataset_utils import (
    assert_student_only,
    conversation_messages,
    prompt_messages,
    reasoning_leaks_review,
    trial_result,
)
from fahr.span_mask import response_fields, validate_spans
from fahr.retention import (
    Policy,
    SELECTIVE_DECISIONS,
    selective_review_decision,
    classify_review,
    retention_components_from_events,
    review_placements,
    trial_decision_summary,
    trial_passes_policy,
)


def _assistant_signature(message: dict[str, Any]) -> tuple[Any, ...]:
    calls = tuple(
        (
            call["function"]["name"],
            json.dumps(json.loads(call["function"]["arguments"]), sort_keys=True),
        )
        for call in message.get("tool_calls") or []
    )
    return (*assistant_text(message), calls)


def _event_assistant_indices(
    events: list[dict[str, Any]], messages: list[dict[str, Any]]
) -> list[int]:

    assistants = [message for message in messages if message["role"] == "assistant"]
    indices: list[int] = []
    for event in events:
        index = sum(message["role"] == "assistant" for message in prompt_messages(event))
        if index >= len(assistants) or (indices and index <= indices[-1]):
            raise ValueError("review events do not align with the SFT assistant history")
        accepted = conversation_messages(event)[-1]
        if _assistant_signature(accepted) != _assistant_signature(assistants[index]):
            raise ValueError("accepted review response differs from the SFT assistant history")
        indices.append(index)
    if not indices or indices[-1] != len(assistants) - 1:
        raise ValueError("last review event does not match the final SFT assistant")
    return indices


def build_typed_sft_file(
    trial_dirs: Iterable[Path],
    output_path: Path,
    *,
    policy: Policy,
    reward_threshold: float = 1.0,
    retention_report_path: Path | None = None,
) -> dict[str, Any]:


    fine = policy == "selective_fine"
    explicit = fine
    masks_retain = policy in ("typed", "selective_fine")
    explicit_placement_turns = 0
    heuristic_fallback_turns = 0
    rows: list[dict[str, Any]] = []
    successful_trials = 0
    skipped_trials = 0
    leaked_trials = 0
    masked_reasoning_turns = 0

    policy_skipped = 0
    retained_ids: set[str] = set()
    retained_source_trials = 0
    masked_assistant_turns = 0
    decision_totals = dict.fromkeys(SELECTIVE_DECISIONS, 0) if explicit else {
        "INTERNALIZE": 0, "RETAIN": 0, "BOTH": 0, "PASS": 0,
    }
    all_decision_totals = dict.fromkeys(SELECTIVE_DECISIONS, 0)
    total_assistant_turns = 0
    trainable_assistant_turns = 0

    for trial_dir in trial_dirs:
        events_path = trial_dir / "trial" / "trajectory.jsonl"
        reward, exception = trial_result(trial_dir)
        if reward is None or not events_path.is_file():
            skipped_trials += 1
            continue
        if reward < reward_threshold or exception is not None:
            skipped_trials += 1
            continue
        events = [
            json.loads(line)
            for line in events_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if not events:
            skipped_trials += 1
            continue


        retained_source_trials += 1
        retained_ids.update(retention_components_from_events(events, explicit=explicit))

        counts = trial_decision_summary(events, explicit=explicit)
        if explicit:
            for key, value in counts.items():
                all_decision_totals[key] += value
            for item in events:
                review = item.get("review") or {}
                if review.get("decision") != "REPLACE":
                    continue
                if review_placements(review):
                    explicit_placement_turns += 1
                elif review.get("components_used"):
                    heuristic_fallback_turns += 1
        if not trial_passes_policy(events, policy):
            policy_skipped += 1
            continue

        for key, value in counts.items():
            decision_totals[key] += value

        successful_trials += 1

        event = events[-1]
        messages = conversation_messages(event)
        assert_student_only(messages)
        assistant_indices = (
            _event_assistant_indices(events, messages) if masks_retain else None
        )
        masked_assistants = (
            [
                assistant_indices[index]
                for index, item in enumerate(events)
                if item.get("review", {}).get("decision") == "REPLACE"
                and classify_review(item["review"]) == "RETAIN"
            ]
            if policy == "typed" and assistant_indices is not None else []
        )
        masked_assistant_turns += len(masked_assistants)
        if explicit:
            assistant_count = sum(m["role"] == "assistant" for m in messages)
            total_assistant_turns += assistant_count
            trainable_assistant_turns += assistant_count - len(masked_assistants)
        masked_turns = [
            assistant_indices[index] if assistant_indices is not None else index
            for index, item in enumerate(events)
            if item.get("review", {}).get("decision") == "REPLACE"
            and reasoning_leaks_review(item.get("accepted") or {})
            and (assistant_indices is None or assistant_indices[index] not in masked_assistants)
        ]
        if masked_turns:
            leaked_trials += 1
            masked_reasoning_turns += len(masked_turns)
        row = {
            "task_id": event["task_id"],
            "trial": event["trial"],
            "turns": len(events),
            "masked_reasoning_turns": masked_turns,
            "replacements": sum(
                item["review"]["decision"] == "REPLACE" for item in events
            ),
            "kind": "session",
            "messages": messages,
        }
        if masks_retain:
            row["masked_assistant_turns"] = masked_assistants
        if fine:
            span_masks: list[dict[str, Any]] = []
            for event_index, item in enumerate(events):
                review = item.get("review") or {}
                if review.get("decision") != "REPLACE":
                    continue
                state = selective_review_decision(review)
                if state in ("LEGACY_BOTH", "UNLABELLED"):
                    raise ValueError(
                        f"trial {trial_dir} REPLACE {event_index} needs binary teacher placements; "
                        "recollect with --fine-placement"
                    )
                if "retained_spans" not in review or not isinstance(review["retained_spans"], list):
                    raise ValueError(
                        f"trial {trial_dir} REPLACE {event_index} missing retained_spans judgment; "
                        "recollect with --fine-placement (use [] when no mask is needed)"
                    )
                raw_spans = review["retained_spans"]
                if not raw_spans:
                    continue
                retained_ids_for_turn = {
                    cid for cid, placement in review_placements(review) if placement == "RETAIN"
                }
                if any(
                    not isinstance(span, dict) or span.get("component_id") not in retained_ids_for_turn
                    for span in raw_spans
                ):
                    raise ValueError(f"trial {trial_dir} REPLACE {event_index} has a non-RETAIN span")
                accepted = conversation_messages(item)[-1]
                fields = response_fields(accepted)
                for span in validate_spans(fields, raw_spans):
                    span_masks.append({"assistant_index": assistant_indices[event_index], **span})
            row["masked_spans"] = span_masks
        rows.append(row)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    stats: dict[str, Any] = {
        "policy": policy,
        "successful_trials": successful_trials,
        "skipped_trials": skipped_trials,
        "policy_skipped_trials": policy_skipped,
        "retention_source_trials": retained_source_trials,
        "leaked_trials": leaked_trials,
        "masked_reasoning_turns": masked_reasoning_turns,
        "masked_assistant_turns": masked_assistant_turns,
        "examples": len(rows),
        "decision_totals": decision_totals,
        "retained_component_ids": sorted(retained_ids),
    }
    report: dict[str, Any] = {
        "policy": policy,
        "retained_component_ids": sorted(retained_ids),
        "decision_totals": decision_totals,
        "successful_trials": successful_trials,
        "retention_source_trials": retained_source_trials,
        "policy_skipped_trials": policy_skipped,
    }
    if explicit:
        audit = {
            "selective_version": "baseline-plus-spans-v4",
            "explicit_placement_turns": explicit_placement_turns,
            "unlabelled_component_turns": heuristic_fallback_turns,
            "all_decision_totals": all_decision_totals,
            "total_assistant_turns": total_assistant_turns,
            "trainable_assistant_turns": trainable_assistant_turns,
            "masked_assistant_turns": masked_assistant_turns,
            "masked_assistant_ratio": (
                masked_assistant_turns / total_assistant_turns if total_assistant_turns else 0.0
            ),
        }
        if fine:
            audit["masked_spans"] = sum(len(row["masked_spans"]) for row in rows)
            audit["span_masked_assistant_turns"] = sum(
                len({span["assistant_index"] for span in row["masked_spans"]})
                for row in rows
            )
        stats.update(audit)
        report.update(audit)

    if retention_report_path is not None:
        retention_report_path.parent.mkdir(parents=True, exist_ok=True)
        retention_report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    return stats


__all__ = ["build_typed_sft_file"]
