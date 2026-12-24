from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from fahr.chatfmt import lc_to_openai
from fahr.review import AssistantResponse
from deepagents_harbor.message_content import assistant_text, thinking_content


PRIVATE_MARKERS: tuple = (


    re.compile(r"(?<![\w/])/components/"),
    "/trial/candidate.json",
    "components_used",
    "submit_review",
    "fahr-review",
)

REVIEW_REASONING_PATTERNS = (
    re.compile(r"\b(?:proposal|proposed)\b", re.IGNORECASE),
    re.compile(r"\b(?:the|this|that|its) draft\b", re.IGNORECASE),
    re.compile(
        r"\b(?:student(?:'s)?|candidate) "
        r"(?:response|proposal|answer|reasoning|command|action|message)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:pass|replace|rewrite) (?:this|the) "
        r"(?:response|proposal|candidate|student message)\b",
        re.IGNORECASE,
    ),
)


def trial_result(trial_dir: Path) -> tuple[float | None, Any]:


    harbor = trial_dir.parent.parent / "result.json"
    if harbor.is_file():
        data = json.loads(harbor.read_text(encoding="utf-8"))
        if data.get("exception_info"):
            return None, data["exception_info"]
        try:
            return float(data["verifier_result"]["rewards"]["reward"]), None
        except (KeyError, TypeError, ValueError):
            return None, "invalid verifier result"


    local = trial_dir / "trial" / "result.json"
    if local.is_file():
        data = json.loads(local.read_text(encoding="utf-8"))
        return float(data["reward"]), data.get("exception_info")
    return None, "missing result.json"


def response_to_message(response: AssistantResponse, *, id_prefix: str, candidate_id: str) -> dict[str, Any]:
    reasoning, text = assistant_text(response.model_dump())
    message: dict[str, Any] = {"role": "assistant", "content": thinking_content(reasoning, text)}
    if response.tool_call is not None:
        call = response.tool_call
        message["tool_calls"] = [
            {
                "id": f"{id_prefix}_{candidate_id}",
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": json.dumps(
                        {"command": call.command} if hasattr(call, "command") else call.args,
                        ensure_ascii=False,
                    ),
                },
            }
        ]
    return message


def prompt_messages(event: dict[str, Any]) -> list[dict[str, Any]]:
    raw = []
    if event.get("system_message"):
        raw.append(event["system_message"])
    raw.extend(event.get("context") or [])
    return [m for m in (lc_to_openai(message) for message in raw) if m is not None]


def assert_student_only(messages: list[dict[str, Any]]) -> None:
    text = json.dumps(messages, ensure_ascii=False)
    leaked = [
        marker
        for marker in PRIVATE_MARKERS
        if (marker.search(text) if hasattr(marker, "search") else marker in text)
    ]
    if leaked:
        raise ValueError(f"teacher-private data leaked into training messages: {leaked}")


def reasoning_leaks_review(response: dict[str, Any]) -> bool:
    reasoning, _ = assistant_text(response)
    return any(pattern.search(reasoning) for pattern in REVIEW_REASONING_PATTERNS)


def conversation_messages(event: dict[str, Any]) -> list[dict[str, Any]]:
    raw = event.get("accepted_raw")
    accepted_message = lc_to_openai(raw) if raw is not None else response_to_message(
        AssistantResponse.model_validate(event["accepted"]),
        id_prefix="sft",
        candidate_id=event["candidate_id"],
    )
    return [*prompt_messages(event), accepted_message]
