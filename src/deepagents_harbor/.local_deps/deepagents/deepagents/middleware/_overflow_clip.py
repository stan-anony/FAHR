from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING, Any, cast

from langchain_core.messages import AIMessage, AnyMessage, ToolMessage

from deepagents.middleware._message_eviction import (
    _aoffload_tool_message_content,
    _extract_text_from_message,
    _offload_tool_message_content,
)

if TYPE_CHECKING:
    from langchain.agents.middleware.summarization import ContextSize, TokenCounter

    from deepagents.backends.protocol import BackendProtocol


def _derive_overflow_clip_threshold_tokens(keep: ContextSize, max_input_tokens: int | None) -> int:

    kind, value = keep
    if kind == "tokens":
        return int(value)
    if kind == "fraction":
        if max_input_tokens is None:
            return 5_000
        return int(max_input_tokens * value)
    return 5_000


def _find_tail_tool_message_batch(messages: list[AnyMessage]) -> tuple[int, list[ToolMessage]] | None:

    if not messages or not isinstance(messages[-1], ToolMessage):
        return None
    i = len(messages) - 1
    while i >= 0 and isinstance(messages[i], ToolMessage):
        i -= 1
    start = i + 1
    return start, [cast("ToolMessage", m) for m in messages[start:]]


def _build_tool_call_index(messages: list[AnyMessage]) -> dict[str, dict[str, Any]]:

    index: dict[str, dict[str, Any]] = {}
    for m in messages:
        if isinstance(m, AIMessage):
            for tc in m.tool_calls or []:
                tcid = tc.get("id")
                if tcid:
                    index[tcid] = cast("dict[str, Any]", tc)
    return index


def _slice_read_file_tm(msg: ToolMessage, original_path: str) -> ToolMessage:

    content = _extract_text_from_message(msg)
    notice = (
        f"\n\n[Output was truncated due to context window size limits. "
        f"The full content is at {original_path}. "
        f"Use read_file with offset and limit parameters to retrieve specific portions. "
        f"For example, to read the first 100 lines, call read_file with file_path='{original_path}', offset=0, limit=100.]"
    )
    return msg.model_copy(update={"content": content[:4_000] + notice})


def _read_file_original_path(msg: ToolMessage, tc_index: dict[str, dict[str, Any]]) -> str | None:

    tc = tc_index.get(msg.tool_call_id) if msg.tool_call_id else None
    if not tc or tc.get("name") != "read_file":
        return None
    path = tc.get("args", {}).get("file_path")
    return path if isinstance(path, str) and path else None


def _clip_one_tail_message(
    msg: ToolMessage,
    tc_index: dict[str, dict[str, Any]],
    backend: BackendProtocol,
    large_tool_results_prefix: str,
) -> ToolMessage | None:

    original_path = _read_file_original_path(msg, tc_index)
    if original_path is not None:
        return _slice_read_file_tm(msg, original_path)
    return _offload_tool_message_content(msg, _extract_text_from_message(msg), backend, large_tool_results_prefix)


async def _aclip_one_tail_message(
    msg: ToolMessage,
    tc_index: dict[str, dict[str, Any]],
    backend: BackendProtocol,
    large_tool_results_prefix: str,
) -> ToolMessage | None:

    original_path = _read_file_original_path(msg, tc_index)
    if original_path is not None:
        return _slice_read_file_tm(msg, original_path)
    return await _aoffload_tool_message_content(msg, _extract_text_from_message(msg), backend, large_tool_results_prefix)


def _clip_overflow_tail(
    preserved_messages: list[AnyMessage],
    backend: BackendProtocol,
    *,
    keep: ContextSize,
    max_input_tokens: int | None,
    token_counter: TokenCounter,
    large_tool_results_prefix: str,
) -> tuple[list[AnyMessage], list[AnyMessage]]:

    found = _find_tail_tool_message_batch(preserved_messages)
    if found is None:
        return preserved_messages, []
    start, tail = found
    if token_counter(tail) < _derive_overflow_clip_threshold_tokens(keep, max_input_tokens):
        return preserved_messages, []
    tc_index = _build_tool_call_index(preserved_messages)
    new_tail: list[AnyMessage] = []
    any_clipped = False
    for m in tail:
        r = _clip_one_tail_message(m, tc_index, backend, large_tool_results_prefix)
        if r is not None:
            if r.id is None:
                r = r.model_copy(update={"id": str(uuid.uuid4())})
            new_tail.append(r)
            any_clipped = True
        else:
            new_tail.append(m)
    if not any_clipped:
        return preserved_messages, []
    return [*preserved_messages[:start], *new_tail], new_tail


async def _aclip_overflow_tail(
    preserved_messages: list[AnyMessage],
    backend: BackendProtocol,
    *,
    keep: ContextSize,
    max_input_tokens: int | None,
    token_counter: TokenCounter,
    large_tool_results_prefix: str,
) -> tuple[list[AnyMessage], list[AnyMessage]]:

    found = _find_tail_tool_message_batch(preserved_messages)
    if found is None:
        return preserved_messages, []
    start, tail = found
    if token_counter(tail) < _derive_overflow_clip_threshold_tokens(keep, max_input_tokens):
        return preserved_messages, []
    tc_index = _build_tool_call_index(preserved_messages)
    results = await asyncio.gather(*(_aclip_one_tail_message(m, tc_index, backend, large_tool_results_prefix) for m in tail))
    new_tail: list[AnyMessage] = []
    any_clipped = False
    for r, m in zip(results, tail, strict=True):
        if r is not None:
            if r.id is None:
                r = r.model_copy(update={"id": str(uuid.uuid4())})  # noqa: PLW2901
            new_tail.append(r)
            any_clipped = True
        else:
            new_tail.append(m)
    if not any_clipped:
        return preserved_messages, []
    return [*preserved_messages[:start], *new_tail], new_tail
