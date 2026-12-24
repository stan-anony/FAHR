from __future__ import annotations

import json
import re
import uuid
from typing import Any, Mapping

from langchain_core.messages import AIMessage
from langchain_core.tools import BaseTool
from pydantic import BaseModel, ValidationError
from deepagents_harbor.message_content import assistant_text


_EXECUTE_RE = re.compile(
    r"<tool_call>\s*<function=execute>\s*"
    r"<parameter=command>(?P<command>.*?)</parameter>\s*"
    r"</function>\s*</tool_call>",
    re.DOTALL | re.IGNORECASE,
)
_TOOL_CALL_RE = re.compile(
    r"<tool_call>\s*<function=(?P<name>[a-zA-Z_]\w*)>\s*"
    r"(?P<parameters>.*?)\s*</function>\s*</tool_call>",
    re.DOTALL | re.IGNORECASE,
)
_PARAMETER_RE = re.compile(
    r"\s*<parameter=(?P<name>[a-zA-Z_]\w*)>(?P<value>.*?)</parameter>",
    re.DOTALL | re.IGNORECASE,
)


def _parse_enabled_tool_call(
    match: re.Match[str], tools: Mapping[str, BaseTool]
) -> tuple[str, dict[str, Any]] | None:
    name = match.group("name")
    tool = tools.get(name)
    if tool is None or not isinstance(tool.args_schema, type) or not issubclass(tool.args_schema, BaseModel):
        return None
    raw = match.group("parameters")
    values: dict[str, Any] = {}
    cursor = 0
    while cursor < len(raw) and raw[cursor:].strip():
        parameter = _PARAMETER_RE.match(raw, cursor)
        if parameter is None:
            return None
        key = parameter.group("name")
        if key in values or key not in tool.args_schema.model_fields:
            return None
        text = parameter.group("value").strip()
        if not text:
            if tool.args_schema.model_fields[key].is_required():
                return None
            cursor = parameter.end()
            continue
        try:
            values[key] = json.loads(text)
        except json.JSONDecodeError:
            values[key] = text
        cursor = parameter.end()
    if raw[cursor:].strip():
        return None
    try:
        args = tool.args_schema.model_validate(values).model_dump(exclude_unset=True)
    except ValidationError:
        return None
    return name, args


def normalize_qwen_tool_call(
    message: AIMessage, *, allowed_tools: Mapping[str, BaseTool] | None = None
) -> AIMessage:

    if message.tool_calls:
        return message
    reasoning, visible = assistant_text(message.model_dump())
    if allowed_tools is None:
        matches = [
            (kind, source, match)
            for kind, source in (("text", visible), ("reasoning", reasoning))
            for match in _EXECUTE_RE.finditer(source)
        ]
    else:
        matches = [
            (kind, source, match)
            for kind, source in (("text", visible), ("reasoning", reasoning))
            for match in _TOOL_CALL_RE.finditer(source)
        ]
        if len(re.findall(r"<tool_call>", visible + reasoning, re.IGNORECASE)) != 1:
            return message
    if len(matches) != 1:
        return message
    kind, source, match = matches[0]
    if allowed_tools is None or match.group("name") == "execute":
        execute_match = _EXECUTE_RE.fullmatch(match.group(0)) if allowed_tools is not None else match
        if execute_match is None or not (command := execute_match.group("command").strip()):
            return message
        name, args = "execute", {"command": command}
    else:
        parsed = _parse_enabled_tool_call(match, allowed_tools)
        if parsed is None:
            return message
        name, args = parsed
    cleaned = source[: match.start()] + source[match.end() :]
    cleaned = cleaned.strip()
    kwargs: dict[str, Any] = dict(message.additional_kwargs)
    if kind == "reasoning":
        kwargs["reasoning_content"] = cleaned
        content = visible
    else:
        content = cleaned
        if reasoning:
            kwargs["reasoning_content"] = reasoning
    return AIMessage(
        content=content,
        additional_kwargs=kwargs,
        response_metadata=dict(message.response_metadata),
        tool_calls=[
            {
                "name": name,
                "args": args,
                "id": f"qwen_xml_{uuid.uuid4().hex}",
                "type": "tool_call",
            }
        ],
        invalid_tool_calls=list(message.invalid_tool_calls),
        usage_metadata=message.usage_metadata,
    )
