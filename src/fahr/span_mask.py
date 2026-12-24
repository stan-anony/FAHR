from __future__ import annotations

import json
from typing import Any

from deepagents_harbor.message_content import assistant_text


def response_fields(message: dict[str, Any]) -> dict[str, str]:
    reasoning, content = assistant_text(message)
    calls = message.get("tool_calls") or []
    command = ""
    if len(calls) == 1:
        call = calls[0]
        if not isinstance(call, dict):
            function = call.function
            args = json.loads(function.arguments or "{}")
        elif "function" in call:
            args = json.loads(call["function"].get("arguments") or "{}")
        else:
            args = call.get("args") or {}
        command = args.get("command", "")
    return {"reasoning": reasoning, "content": content, "command": command}


def validate_spans(fields: dict[str, str], spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    checked = []
    ranges: dict[str, list[tuple[int, int]]] = {}
    for span in spans:
        field, text = span["field"], span["text"]
        source = fields.get(field, "")
        if not text.strip() or source.count(text) != 1:
            raise ValueError(f"mask span must occur exactly once in {field}")
        start = source.index(text)
        end = start + len(text)
        if any(start < b and end > a for a, b in ranges.get(field, [])):
            raise ValueError(f"overlapping mask spans in {field}")
        ranges.setdefault(field, []).append((start, end))
        checked.append({"field": field, "text": text})
    return checked


def token_span(tokenizer: Any, targets: list[int], scope: list[float], source: str, text: str) -> tuple[int, int]:

    if source.count(text) != 1:
        raise ValueError("span text is absent or ambiguous")
    encode = lambda s: tokenizer.encode(s, add_special_tokens=False)
    full = encode(source)
    starts = [i for i in range(len(targets) - len(full) + 1)
              if full and targets[i:i + len(full)] == full
              and all(w > 0 for w in scope[i:i + len(full)])]
    if len(starts) != 1:
        raise ValueError("field is absent or ambiguous in rendered assistant target")
    a = source.index(text)
    b = a + len(text)
    prefix = encode(source[:a])
    suffix = encode(source[b:])
    left = 0
    while left < min(len(prefix), len(full)) and prefix[left] == full[left]:
        left += 1
    right = 0
    while right < min(len(suffix), len(full) - left) and suffix[-1-right] == full[-1-right]:
        right += 1
    if left >= len(full) - right:
        raise ValueError("empty token span after alignment")
    return starts[0] + left, starts[0] + len(full) - right
