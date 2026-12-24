from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from langchain_core.tools import BaseTool

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence


def _tool_name(tool: BaseTool | Callable | dict[str, Any]) -> str | None:

    if isinstance(tool, dict):
        name = tool.get("name")
        return name if isinstance(name, str) else None
    name = getattr(tool, "name", None)
    return name if isinstance(name, str) else None


def _apply_tool_description_overrides(
    tools: Sequence[BaseTool | Callable | dict[str, Any]] | None,
    overrides: Mapping[str, str],
) -> list[BaseTool | Callable | dict[str, Any]] | None:

    if tools is None:
        return None

    copied_tools: list[BaseTool | Callable | dict[str, Any]] = []
    for tool in tools:
        name = _tool_name(tool)
        override = overrides.get(name) if name is not None else None
        if override is None:
            copied_tools.append(tool)
            continue
        if isinstance(tool, dict):
            rewritten_tool = cast("dict[str, Any]", tool).copy()
            rewritten_tool["description"] = override
            copied_tools.append(rewritten_tool)
            continue
        if isinstance(tool, BaseTool):
            copied_tools.append(tool.model_copy(update={"description": override}))
            continue
        copied_tools.append(tool)
    return copied_tools
