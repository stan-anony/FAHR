#!/usr/bin/env python3
'Render reviewed execute-tool sessions once for local LoRA and Slime SFT.'
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from transformers import AutoTokenizer

from deepagents_harbor.message_content import assistant_text
from fahr.capability_trajectories import canonical_task_id
from fahr.chatfmt import lc_to_openai
from slime.utils.mask_utils import MultiTurnLossMaskGenerator


EXECUTE_TOOL = {
    "type": "function",
    "function": {
        "name": "execute",
        "description": "Execute one bash command in the task sandbox. Each call uses a fresh shell. Use the `agent \"<task>\"` command for optional subagent delegation.",
        "parameters": {
            "type": "object",
            "properties": {"command": {"type": "string", "minLength": 1}},
            "required": ["command"],
        },
    },
}


def _render_messages(source: list[dict]) -> tuple[list[dict], list[dict[str, str]]]:
    messages = []
    fields = []
    for message in source:
        role = message["role"]
        if role == "assistant":
            reasoning, content = assistant_text(message)
            if "<think>" in content.lower() or "</think>" in content.lower():
                raise ValueError("unparsed think tag in assistant content")
            text = f"<think>\n{reasoning}\n</think>\n\n{content}" if reasoning else content
            converted = {"role": role, "content": text}
            if "step_loss_mask" in message:
                converted["step_loss_mask"] = message["step_loss_mask"]
            calls = message.get("tool_calls") or []
            converted_calls = []
            for call in calls:
                function = call["function"]
                arguments = function["arguments"]
                if isinstance(arguments, str):
                    arguments = json.loads(arguments)
                if not isinstance(arguments, dict):
                    raise ValueError("tool call arguments must be a JSON object")
                converted_calls.append({**call, "function": {**function, "arguments": arguments}})
            if converted_calls:
                converted["tool_calls"] = converted_calls
            command = ""
            if len(converted_calls) == 1 and converted_calls[0]["function"]["name"] == "execute":
                command = converted_calls[0]["function"]["arguments"]["command"]
            fields.append({"reasoning": reasoning, "content": content, "command": command})
        elif role in {"system", "user", "tool"}:
            content = message.get("content")
            if not isinstance(content, str):
                raise ValueError(f"unsupported {role} content; local SFT supports text-only sessions")
            converted = {"role": role, "content": content}
            if role == "tool":
                converted["tool_call_id"] = message["tool_call_id"]
                if message.get("name"):
                    converted["name"] = message["name"]
        else:
            raise ValueError(f"unsupported role: {role}")
        messages.append(converted)
    return messages, fields


def _normalize_appworld_row(row: dict) -> dict:

    messages = row["messages"]
    boundaries = [
        index for index, message in enumerate(messages)
        if message["role"] == "user" and isinstance(message.get("content"), str)
        and message["content"].startswith("[APPWORLD_CURRENT_TASK]")
    ]
    if len(boundaries) != 1:
        raise ValueError("AppWorld session requires exactly one current-task boundary")
    offset = sum(message["role"] == "assistant" for message in messages[:boundaries[0]])
    turns = sum(message["role"] == "assistant" for message in messages[boundaries[0]:])
    if row.get("turns", turns) != turns:
        raise ValueError("AppWorld review turn count differs from the task assistant history")
    reasoning = list(row.get("masked_reasoning_turns") or [])
    if "masked_assistant_turns" not in row and "masked_spans" not in row:
        if any(type(index) is not int or not 0 <= index < turns for index in reasoning):
            raise ValueError("invalid legacy AppWorld reasoning event index")
        reasoning = [offset + index for index in reasoning]
    return {
        **row,
        "masked_assistant_turns": list(range(offset)) + list(row.get("masked_assistant_turns") or []),
        "masked_reasoning_turns": reasoning,
    }


def _assistant_signature(message: dict) -> tuple:
    converted = lc_to_openai(message)
    calls = []
    for call in converted.get("tool_calls") or []:
        function = call["function"]
        arguments = function["arguments"]
        if isinstance(arguments, str):
            arguments = json.loads(arguments)
        calls.append((function["name"], json.dumps(arguments, sort_keys=True)))
    return (*assistant_text(converted), tuple(calls))


def _replaced_reasoning_turns(row: dict, trajectory: Path, *, benchmark: str = "uspto") -> list[int]:

    if not trajectory.is_file():
        raise ValueError(f"missing review trajectory: {trajectory}")
    task_id = canonical_task_id(row["task_id"], benchmark)
    with trajectory.open(encoding="utf-8") as source:
        events = [json.loads(line) for line in source if line.strip()]
    assistants = [message for message in row["messages"] if message["role"] == "assistant"]
    offset = len(assistants) - len(events)
    if not events or offset < 0:
        raise ValueError(f"review event/assistant count mismatch: {trajectory}")
    indices = []
    for index, event in enumerate(events, offset):
        message = assistants[index]
        if "context" in event:
            context_count = sum(
                (item.get("type") or item.get("role")) in {"ai", "assistant"}
                for item in event["context"]
            )
            if context_count != index:
                raise ValueError(f"review event/assistant context mismatch at index {index}: {trajectory}")
        if canonical_task_id(event.get("task_id"), benchmark) != task_id:
            raise ValueError(f"review event/task ID mismatch at index {index}: {trajectory}")
        if not event.get("accepted_raw"):
            raise ValueError(f"review event missing accepted response at index {index}: {trajectory}")
        if _assistant_signature(event["accepted_raw"]) != _assistant_signature(message):
            raise ValueError(f"review event/assistant content mismatch at index {index}: {trajectory}")
        if event["review"]["decision"] == "REPLACE" and assistant_text(message)[0].strip():
            indices.append(index)
    return indices


def _review_trajectories(root: Path) -> dict[str, Path]:
    if not root.is_dir():
        raise ValueError(f"review run directory not found: {root}")
    trajectories = {}
    for path in root.glob("*/agent/teacher/trial/trajectory.jsonl"):
        task_id = path.parents[3].name.partition("__")[0]
        if task_id in trajectories:
            raise ValueError(f"multiple review trajectories for {task_id}: {root}")
        trajectories[task_id] = path
    if not trajectories:
        raise ValueError(f"no review trajectories found: {root}")
    return trajectories


def _assistant_bodies(rendered: str, count: int) -> list[tuple[int, int]]:
    bodies = []
    cursor = 0
    for _ in range(count):
        start = rendered.find("<|im_start|>assistant\n", cursor)
        if start < 0:
            raise ValueError("Qwen3.5 template did not render the expected assistant header")
        start += len("<|im_start|>assistant\n")
        end = rendered.find("<|im_end|>", start)
        if end < 0:
            raise ValueError("Qwen3.5 template did not close an assistant message")
        bodies.append((start, end))
        cursor = end + len("<|im_end|>")
    if rendered.find("<|im_start|>assistant\n", cursor) >= 0:
        raise ValueError("assistant count differs from rendered Qwen3.5 messages")
    return bodies


def _preserve_reasoning_history(tokenizer, tools: list[dict]) -> None:
    if not hasattr(tokenizer, "get_chat_template"):
        return
    template = tokenizer.get_chat_template(tools=tools)
    condition = "loop.index0 > ns.last_query_index"
    if template.count(condition) > 1:
        raise ValueError("ambiguous Qwen3.5 history reasoning condition")
    if condition in template:
        tokenizer.chat_template = template.replace(condition, "true")


def _field_range(rendered: str, body: tuple[int, int], source: str, text: str, field: str) -> tuple[int, int]:
    if not isinstance(source, str) or not isinstance(text, str) or not text.strip() or source.count(text) != 1:
        raise ValueError(f"{field} span absent or ambiguous in its original field")
    if field == "reasoning":
        start, end = body
        prefix = "<think>\n"
        full = source.strip()
        start += len(prefix)
        if rendered[body[0]:start] != prefix or rendered[start:start + len(full)] != full:
            raise ValueError("complete reasoning is missing from the rendered assistant message")
        if start + len(full) > end or rendered[start + len(full):start + len(full) + len("\n</think>")] != "\n</think>":
            raise ValueError("rendered reasoning boundary differs from its original field")
        offset = full.find(text)
        if offset < 0 or full.count(text) != 1:
            raise ValueError("reasoning span absent or ambiguous after template whitespace trimming")
        return start + offset, start + offset + len(text)
    candidates = [(source, text)]
    if field == "command":
        for ascii_only in (False, True):
            full, part = source, text
            for _ in range(3):
                full = json.dumps(full, ensure_ascii=ascii_only)[1:-1]
                part = json.dumps(part, ensure_ascii=ascii_only)[1:-1]
                candidates.append((full, part))
    start, end = body
    matches = []
    for rendered_source, rendered_text in candidates:
        if not rendered_source:
            continue
        locations = []
        cursor = start
        while (at := rendered.find(rendered_source, cursor, end)) >= 0:
            locations.append(at)
            cursor = at + 1
        if len(locations) == 1:
            location = locations[0]
            offset = rendered_source.find(rendered_text)
            if offset >= 0 and rendered_source.count(rendered_text) == 1:
                matches.append((location + offset, location + offset + len(rendered_text)))
    unique = set(matches)
    if len(unique) != 1:
        raise ValueError(f"{field} span cannot be aligned uniquely in rendered assistant message: {text[:80]!r}")
    return unique.pop()


def _mask_char_range(mask: list[int], offsets: list[tuple[int, int]], start: int, end: int) -> int:
    covered = []
    for i, (left, right) in enumerate(offsets):
        if right > left and left < end and right > start:
            covered.append(i)
    if not covered or offsets[covered[0]][0] > start or offsets[covered[-1]][1] < end:
        raise ValueError("span did not align with tokenizer offsets")
    removed = sum(mask[i] > 0 for i in covered)
    if not removed:
        raise ValueError("span does not overlap a trainable assistant target")
    for i in covered:
        mask[i] = 0
    return removed


def _load_request_tools(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as source:
        first = next((line for line in source if line.strip()), None)
    if first is None:
        raise ValueError(f"empty model request log: {path}")
    tools = json.loads(first).get("tools")
    if not isinstance(tools, list) or not tools:
        raise ValueError(f"model request has no tool definitions: {path}")
    names = set()
    for tool in tools:
        if not isinstance(tool, dict) or not isinstance(tool.get("function"), dict):
            raise ValueError(f"invalid tool definition: {path}")
        function = tool["function"]
        name = function.get("name")
        if tool.get("type") != "function" or not isinstance(name, str) or not name or name in names:
            raise ValueError(f"invalid or duplicate tool definition: {path}")
        if not isinstance(function.get("parameters"), dict):
            raise ValueError(f"tool {name} has no parameter schema: {path}")
        names.add(name)
    return tools


def prepare_row(
    row: dict, tokenizer, generator, *, extra_masked_reasoning_turns: list[int] | None = None,
    tools: list[dict] | None = None,
) -> tuple[dict, int]:
    tools = [EXECUTE_TOOL] if tools is None else tools
    _preserve_reasoning_history(tokenizer, tools)
    messages, fields = _render_messages(row["messages"])
    declared = {tool["function"]["name"] for tool in tools}
    for message in messages:
        for call in message.get("tool_calls") or []:
            if call["function"]["name"] not in declared:
                raise ValueError(f"tool call has no declared schema: {call['function']['name']}")
    rendered = tokenizer.apply_chat_template(messages, tools=tools, tokenize=False)
    token_ids, loss_mask = generator.get_loss_mask(messages, tools=tools)
    encoded = tokenizer(rendered, add_special_tokens=False, return_offsets_mapping=True)
    if list(encoded["input_ids"]) != list(token_ids) or len(token_ids) != len(loss_mask):
        raise ValueError("Qwen3.5 tokenizer and Slime loss mask disagree on rendered token IDs")
    offsets = encoded["offset_mapping"]
    if len(offsets) != len(token_ids):
        raise ValueError("Qwen3.5 tokenizer offsets do not match token IDs")
    bodies = _assistant_bodies(rendered, len(fields))
    removed = 0
    masked_assistants = list(row.get("masked_assistant_turns") or [])
    masked_assistants.extend(
        index for index, message in enumerate(m for m in messages if m["role"] == "assistant")
        if message.get("step_loss_mask", 1) != 1
    )
    for index in dict.fromkeys(masked_assistants):
        if type(index) is not int or not 0 <= index < len(fields):
            raise ValueError("invalid masked_assistant_turns index")
        start, end = bodies[index]
        end += len("<|im_end|>")
        if rendered[end:end + 1] == "\n":
            end += 1
        covered = [i for i, (a, b) in enumerate(offsets) if b > a and a < end and b > start]
        if any(loss_mask[i] for i in covered):
            removed += _mask_char_range(loss_mask, offsets, start, end)
    masked_reasoning = list(row.get("masked_reasoning_turns") or [])
    masked_reasoning.extend(extra_masked_reasoning_turns or [])
    for index in dict.fromkeys(masked_reasoning):
        if type(index) is not int or not 0 <= index < len(fields):
            raise ValueError("invalid masked_reasoning_turns index")
        if index in masked_assistants:
            continue
        text = fields[index]["reasoning"].strip()
        if not text:
            raise ValueError("masked reasoning turn has no reasoning")
        start, end = _field_range(rendered, bodies[index], fields[index]["reasoning"], text, "reasoning")
        removed += _mask_char_range(loss_mask, offsets, start, end)
    for span in row.get("masked_spans") or []:
        index = span["assistant_index"]
        field = span["field"]
        if type(index) is not int or not 0 <= index < len(fields) or field not in fields[index]:
            raise ValueError("invalid masked_spans entry")
        start, end = _field_range(rendered, bodies[index], fields[index][field], span["text"], field)

        covered = [i for i, (a, b) in enumerate(offsets) if b > a and a < end and b > start]
        if covered and all(loss_mask[i] == 0 for i in covered):
            continue
        removed += _mask_char_range(loss_mask, offsets, start, end)
    if not any(loss_mask):
        raise ValueError("no trainable assistant tokens after masking")
    if len(token_ids) < 2 or not any(loss_mask[1:]):
        raise ValueError("no next-token labels")
    return {
        "messages": messages,
        "metadata": {
            "task_id": row["task_id"],
            "input_ids": list(token_ids),
            "loss_mask": [int(x > 0) for x in loss_mask],
        },
    }, removed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", choices=("uspto", "appworld", "spreadsheetbench"), default="uspto")
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-length", type=int, required=True)
    parser.add_argument("--allow-skip-long", action="store_true")
    parser.add_argument("--skip-invalid-sessions", action="store_true",
                        help="drop entire sessions with invalid review alignment or message/span format; never truncate or ignore masks")
    parser.add_argument("--mask-replaced-reasoning", action="store_true",
                        help="diagnostic upper bound: mask all accepted REPLACE reasoning, not only reviewer-perspective reasoning")
    parser.add_argument("--reviews-dir", type=Path, help="original judge run directory; required by --mask-replaced-reasoning")
    parser.add_argument("--tools-from-request", type=Path, help="sampling student_model_requests.jsonl containing OpenAI tool schemas")
    args = parser.parse_args()
    if args.max_length < 2 or args.data.resolve() == args.output.resolve():
        parser.error("max-length must exceed 1 and output must differ from source")
    if args.mask_replaced_reasoning != (args.reviews_dir is not None):
        parser.error("--mask-replaced-reasoning requires --reviews-dir; use both or neither")
    trajectories = _review_trajectories(args.reviews_dir) if args.reviews_dir else {}
    tools = _load_request_tools(args.tools_from_request) if args.tools_from_request else [EXECUTE_TOOL]
    tokenizer = AutoTokenizer.from_pretrained(args.model, use_fast=True, trust_remote_code=True)
    if not tokenizer.is_fast:
        raise ValueError("Qwen3.5 tokenizer must be fast for exact span alignment")
    generator = MultiTurnLossMaskGenerator(tokenizer, tokenizer_type="qwen3_5")
    stats = Counter()
    skipped_invalid = []
    seen = set()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as output, args.data.open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            task_id = row["task_id"]
            if task_id in seen:
                raise ValueError(f"duplicate task_id {task_id}")
            seen.add(task_id)
            try:
                if args.benchmark == "appworld":
                    row = _normalize_appworld_row(row)
                extra_turns = []
                if trajectories:
                    review_task_id = canonical_task_id(task_id, args.benchmark)
                    extra_turns = _replaced_reasoning_turns(
                        row, trajectories[review_task_id], benchmark=args.benchmark,
                    )
                prepared, removed = prepare_row(
                    row, tokenizer, generator, extra_masked_reasoning_turns=extra_turns, tools=tools
                )
            except Exception as exc:
                if args.skip_invalid_sessions and isinstance(exc, (ValueError, KeyError)):
                    skipped_invalid.append({"task_id": task_id, "line": line_number, "error": str(exc)})
                    stats["skipped_invalid"] += 1
                    print(f"Skipping entire invalid session {task_id} (line {line_number}): {exc}", file=sys.stderr)
                    continue
                raise ValueError(f"{task_id} (line {line_number}): {exc}") from exc
            length = len(prepared["metadata"]["input_ids"])
            if length > args.max_length:
                stats["skipped_too_long"] += 1
                continue
            output.write(json.dumps(prepared, ensure_ascii=False) + "\n")
            stats["examples"] += 1
            stats["tokens"] += length
            stats["masked_tokens"] += removed
            if trajectories:
                stats["replaced_reasoning_turns"] += len(extra_turns)
                stats["additional_reasoning_turns"] += len(set(extra_turns) - set(row.get("masked_reasoning_turns") or []))
    print(json.dumps({"source_sessions": len(seen), **stats, "skipped_invalid_sessions": skipped_invalid}, ensure_ascii=False))
    if stats["examples"] == 0:
        raise ValueError("no complete trainable sessions remain after filtering")
    if stats["skipped_too_long"] and not args.allow_skip_long:
        raise ValueError(
            f"{stats['skipped_too_long']} sessions exceed max-length={args.max_length}; "
            "increase MAX_LENGTH or explicitly ALLOW_SKIP_LONG=1"
        )


if __name__ == "__main__":
    main()
