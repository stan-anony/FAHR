from __future__ import annotations

from contextvars import ContextVar
import json
from pathlib import Path
from typing import Any, Literal

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field

from fahr.capability_bank import digest, validate_catalog, write_json_new
from fahr.harness import FAHRMinisweAgent
from fahr.online_capability_data import ONLINE_VERSION, validate_online_labels
from fahr.review import ReviewCandidate, ReviewSubmission
from fahr.teacher import DeepAgentReviewer, ReviewToolInput, _record_submission
from fahr.teacher_models import build_teacher_model

UNIT_PROMPT = Path(__file__).with_name("prompts") / "harness_teacher_unit_placement.md"
_current_candidate: ContextVar[ReviewCandidate | None] = ContextVar("fahr_unit_review_candidate", default=None)


class UnitEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["accepted", "context", "original"]
    quote: str = Field(min_length=1)


class UnitMask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: Literal["reasoning", "content", "command"]
    text: str = Field(min_length=1)


class UnitLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unit_id: str
    placement: Literal["INTERNALIZE", "RETAIN"]
    confidence: int = Field(strict=True, ge=1, le=5, description="Integer placement confidence: 1 inconclusive, 2 weak, 3 moderate, 4 strong, 5 decisive; same scale for RETAIN and INTERNALIZE.")
    reason: str = Field(min_length=1, max_length=500)
    evidence: list[UnitEvidence] = Field(min_length=1, max_length=4)
    masked_spans: list[UnitMask] = Field(max_length=8)


class UnitReviewToolInput(ReviewToolInput):
    capability_labels: list[UnitLabel] = Field(max_length=16)


class UnitReviewSubmission(ReviewSubmission):
    capability_labels: list[dict[str, Any]]
    capability_catalog_sha256: str
    capability_version: Literal["online-capabilities-v2-binary"] = ONLINE_VERSION


def current_payload(candidate: ReviewCandidate, payload: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from fahr.posthoc_retention import trajectory_payload
    event = {**candidate.to_json_dict(), "task_id": "current", "trial": "current",
             "review": {"decision": payload["decision"]},
             "accepted": payload["replacement"] if payload["decision"] == "REPLACE" else candidate.original.model_dump(mode="json")}
    if payload["decision"] == "PASS":
        event["accepted_raw"] = candidate.raw_original
    evidence = trajectory_payload([event], reward=None, exception=None)["events"][0]
    labels = []
    for label in payload["capability_labels"]:
        labels.append({**label,
                       "evidence": [{"event_index": 0, **e} for e in label["evidence"]],
                       "masked_spans": [{"event_index": 0, **s} for s in label["masked_spans"]]})
    return evidence, labels


def unit_submit_tool(catalog: dict[str, Any]) -> StructuredTool:
    units = {u["unit_id"]: u for u in catalog["units"]}

    async def submit_review(**payload):
        candidate = _current_candidate.get()
        if candidate is None:
            raise RuntimeError("Capability submission outside active candidate")
        try:
            parsed = UnitReviewToolInput.model_validate(payload).model_dump(mode="json")
            evidence, labels = current_payload(candidate, parsed)
            unknown = [label["unit_id"] for label in labels if label["unit_id"] not in units]
            if unknown:
                raise ValueError(f"Unknown student unit IDs: {unknown}. Copy IDs verbatim from /student_capabilities/index.json, not /components/index.json.")
            for label in labels:
                for item in label["evidence"]:
                    source = evidence[item["source"] + "_text"]
                    if item["quote"] not in source:
                        raise ValueError(
                            f"Evidence mismatch for {label['unit_id']}, source={item['source']}, quote={item['quote'][:240]!r}. "
                            "Copy an exact substring, including case and punctuation; do not paraphrase. "
                            "For REPLACE, accepted evidence must be verbatim in the replacement you submit. "
                            "For context/original, read /trial/capability_evidence.json."
                        )
            validate_online_labels(labels, {label["unit_id"]: units[label["unit_id"]] for label in labels}, [evidence], ONLINE_VERSION)
            return _record_submission(UnitReviewSubmission, {
                **parsed, "capability_labels": labels, "capability_catalog_sha256": digest(catalog),
                "capability_version": ONLINE_VERSION,
            })
        except (ValueError, KeyError, TypeError) as error:
            return "Review NOT accepted; no action was executed and no label recorded. " + str(error)[:1800] + (
                " Resubmit the complete PASS/REPLACE and corrected capability_labels for this SAME candidate. "
                "Do not change the review decision merely to fix labels or invent supporting evidence. "
                "If a particular unit has no grounded evidence, omit its label; do not fabricate a quote."
            )

    return StructuredTool.from_function(
        coroutine=submit_review, name="submit_review", args_schema=UnitReviewToolInput, return_direct=True,
        description=("Submit one PASS/REPLACE using the original review protocol, plus sparse capability_labels "
                     "for relevant student h* unit IDs. Always include capability_labels ([] if unobserved). "
                     "PASS may carry labels. REPLACE must be a complete execute-only response. "
                     "components_used remains teacher K provenance, never student unit IDs. "
                     "Each label needs exact current-trajectory evidence; RETAIN masks accepted text only."),
    )


class OnlineCapabilityReviewer(DeepAgentReviewer):
    def __init__(self, *, catalog: dict[str, Any], **kwargs):
        if kwargs.get("fine_placement"):
            raise ValueError("Online unit placement cannot also use coarse fine_placement")
        workspace = Path(kwargs["workspace"])
        validate_catalog(catalog)
        directory = workspace / "student_capabilities"
        directory.mkdir()
        index = []
        for unit in catalog["units"]:
            filename = "units/" + digest(unit["unit_id"])[:20] + ".json"
            write_json_new(directory / filename, unit)
            index.append({"unit_id": unit["unit_id"], "kind": unit["kind"], "component": unit["component"],
                          "summary": unit["text"].strip().replace("\n", " ")[:180], "file": filename})
        write_json_new(directory / "index.json", {"version": ONLINE_VERSION, "catalog_sha256": digest(catalog), "units": index})
        write_json_new(workspace / "capability_catalog.json", catalog)
        suffix = UNIT_PROMPT.read_text()
        old_suffix = kwargs.get("teacher_prompt_suffix")
        if old_suffix:
            suffix = Path(old_suffix).read_text() + "\n\n" + suffix
        prompt = workspace / "unit_placement_prompt.md"
        prompt.write_text(suffix)
        kwargs["teacher_prompt_suffix"] = str(prompt)
        kwargs["fine_placement"] = False
        kwargs["submit_tool"] = unit_submit_tool(catalog)
        super().__init__(**kwargs)

    async def review(self, candidate):
        token = _current_candidate.set(candidate)
        try:
            evidence, _ = current_payload(candidate, {"decision": "PASS", "replacement": None, "capability_labels": []})
            path = self._workspace / "trial" / "capability_evidence.json"
            path.write_text(json.dumps({"candidate_id": candidate.candidate_id, "original_text": evidence["original_text"],
                                        "context_text": evidence["context_text"],
                                        "pass_accepted_text": evidence["accepted_text"],
                                        "note": "For REPLACE, accepted_text is the replacement you submit, not this original response."},
                                       ensure_ascii=False, indent=2))
            return await super().review(candidate)
        finally:
            _current_candidate.reset(token)


class OnlineCapabilityAgent(FAHRMinisweAgent):
    def __init__(self, *, student_capability_catalog: str, **kwargs):
        if kwargs.get("fine_placement"):
            raise ValueError("Use either coarse --fine-placement or online capability units, not both")
        catalog = json.loads(Path(student_capability_catalog).read_text())
        validate_catalog(catalog)
        bank = kwargs.get("student_harness_dir")
        if not bank or Path(bank).resolve() != Path(catalog["source_bank"]).resolve():
            raise ValueError("Online catalog must describe the actual full student harness")
        if kwargs.get("teacher_oracle_answer_dir"):
            raise ValueError("Online capability attribution must not use ground-truth oracle answers")
        if kwargs.get("teacher_provider") == "passthrough":
            raise ValueError("Online capability placement requires an active teacher")
        self._capability_catalog = catalog
        super().__init__(**kwargs)

    def _build_reviewer(self, store):
        return OnlineCapabilityReviewer(
            catalog=self._capability_catalog,
            model=build_teacher_model(provider=self._teacher_provider, model=self._teacher_model,
                                      reasoning_effort=self._teacher_reasoning_effort),
            workspace=store.root, max_replacements_per_trial=self._max_replacements_per_trial,
            teacher_middlewares=self._build_teacher_middlewares(),
            teacher_prompt_suffix=self._teacher_prompt_suffix, teacher_prompt_path=self._teacher_prompt_path,
        )
