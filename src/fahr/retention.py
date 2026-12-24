from __future__ import annotations

from typing import Any, Iterable, Literal

Decision = Literal["INTERNALIZE", "RETAIN", "BOTH"]


Policy = Literal["baseline", "internalize_only", "retain_only", "typed", "selective_fine"]

PLACEMENTS: frozenset[str] = frozenset({"INTERNALIZE", "RETAIN", "BOTH"})


EXECUTABLE_KINDS: frozenset[str] = frozenset({"tool", "middleware"})


KNOWLEDGE_KINDS: frozenset[str] = frozenset({"skill", "memory"})

KNOWN_KINDS: frozenset[str] = EXECUTABLE_KINDS | KNOWLEDGE_KINDS


def component_kind(component_id: str) -> str | None:

    if not isinstance(component_id, str):
        return None
    kind, separator, _ = component_id.partition(":")
    if not separator:
        return None
    return kind.strip() or None


def classify_components(components_used: Iterable[str]) -> Decision:

    ids = [c for c in components_used if isinstance(c, str) and c.strip()]
    if not ids:
        return "INTERNALIZE"
    kinds = {component_kind(cid) for cid in ids}
    if None in kinds or not kinds.issubset(KNOWN_KINDS):
        return "BOTH"
    if kinds.issubset(EXECUTABLE_KINDS):
        return "BOTH"
    if kinds.issubset(KNOWLEDGE_KINDS):
        return "RETAIN"
    return "BOTH"


def review_placements(review: dict[str, Any]) -> list[tuple[str, str]]:

    pairs: list[tuple[str, str]] = []
    for item in review.get("placements") or []:
        if (
            isinstance(item, dict)
            and isinstance(item.get("component_id"), str)
            and item.get("placement") in PLACEMENTS
        ):
            pairs.append((item["component_id"], item["placement"]))
    return pairs


SelectiveDecision = Literal["INTERNALIZE", "RETAIN", "MIXED", "LEGACY_BOTH", "UNLABELLED"]
SELECTIVE_DECISIONS = ("INTERNALIZE", "RETAIN", "MIXED", "LEGACY_BOTH", "UNLABELLED", "PASS")


def selective_review_decision(review: dict[str, Any]) -> SelectiveDecision:
    raw = review.get("placements") or []
    components = set(review.get("components_used") or [])
    if not raw:
        return "UNLABELLED" if components else "INTERNALIZE"
    pairs = review_placements(review)
    if len(pairs) != len(raw) or {cid for cid, _ in pairs} != components:
        raise ValueError("invalid or incomplete selective placements")
    labels = {label for _, label in pairs}
    if "BOTH" in labels:
        return "LEGACY_BOTH"
    if labels == {"INTERNALIZE"}:
        return "INTERNALIZE"
    if labels == {"RETAIN"}:
        return "RETAIN"
    return "MIXED"


def classify_review(review: dict[str, Any], *, explicit: bool = False) -> Decision:

    if explicit:
        labels = {label for _, label in review_placements(review)}
        if labels == {"INTERNALIZE"}:
            return "INTERNALIZE"
        if labels == {"RETAIN"}:
            return "RETAIN"
        if labels:
            return "BOTH"
    return classify_components(review.get("components_used") or [])


def retention_components_from_events(
    events: Iterable[dict[str, Any]], *, explicit: bool = False
) -> set[str]:

    retained: set[str] = set()
    for event in events:
        review = event.get("review") or {}
        if review.get("decision") != "REPLACE":
            continue
        if explicit:
            state = selective_review_decision(review)
            if state == "UNLABELLED":
                retained.update(review.get("components_used") or [])
            else:
                retained.update(cid for cid, label in review_placements(review) if label != "INTERNALIZE")
            continue
        components_used = review.get("components_used") or []
        decision = classify_components(components_used)
        if decision == "INTERNALIZE":
            continue
        for cid in components_used:
            if isinstance(cid, str) and cid.strip():
                retained.add(cid)
    return retained


def trial_decision_summary(
    events: Iterable[dict[str, Any]], *, explicit: bool = False
) -> dict[str, int]:

    counts = dict.fromkeys(SELECTIVE_DECISIONS, 0) if explicit else {
        "INTERNALIZE": 0, "RETAIN": 0, "BOTH": 0, "PASS": 0,
    }
    for event in events:
        review = event.get("review") or {}
        decision = review.get("decision")
        if decision == "PASS":
            counts["PASS"] += 1
            continue
        if decision != "REPLACE":
            continue
        state = selective_review_decision(review) if explicit else classify_review(review)
        counts[state] += 1
    return counts


def trial_passes_policy(events: list[dict[str, Any]], policy: Policy) -> bool:

    counts = trial_decision_summary(events, explicit=policy == "selective_fine")
    if policy in ("baseline", "selective_fine"):
        return True
    if policy == "internalize_only":
        return counts["RETAIN"] == 0 and counts["BOTH"] == 0
    if policy == "retain_only":
        return counts["INTERNALIZE"] == 0 and counts["BOTH"] == 0
    if policy == "typed":
        return counts["PASS"] + counts["INTERNALIZE"] + counts["BOTH"] > 0
    raise ValueError(f"unknown retention policy: {policy}")


__all__ = [
    "Decision",
    "Policy",
    "EXECUTABLE_KINDS",
    "KNOWLEDGE_KINDS",
    "KNOWN_KINDS",
    "PLACEMENTS",
    "component_kind",
    "classify_components",
    "classify_review",
    "review_placements",
    "SELECTIVE_DECISIONS",
    "selective_review_decision",
    "retention_components_from_events",
    "trial_decision_summary",
    "trial_passes_policy",
]
