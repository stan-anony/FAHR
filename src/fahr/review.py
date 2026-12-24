from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Mapping, Protocol

from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.tools import BaseTool
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


from deepagents_harbor.message_content import assistant_text


class ExecuteCall(BaseModel):


    model_config = ConfigDict(extra="forbid")

    name: Literal["execute"] = "execute"
    command: str = Field(min_length=1)


class EnabledToolCall(BaseModel):


    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    args: dict[str, Any]


def _enabled_call(raw: dict[str, Any], tools: Mapping[str, BaseTool] | None) -> EnabledToolCall | None:
    tool = (tools or {}).get(raw.get("name"))
    if tool is None or not isinstance(raw.get("args"), dict):
        return None
    schema = tool.args_schema
    if not isinstance(schema, type) or not issubclass(schema, BaseModel):
        return None
    try:
        args = schema.model_validate(raw["args"]).model_dump(exclude_unset=True)
    except ValidationError:
        return None
    return EnabledToolCall(name=tool.name, args=args)


class AssistantResponse(BaseModel):


    model_config = ConfigDict(extra="forbid")

    reasoning: str = ""
    content: str = ""
    tool_call: ExecuteCall | EnabledToolCall | None = None

    @property
    def is_actionable(self) -> bool:
        return self.tool_call is not None or bool(self.content.strip())

    @classmethod
    def from_message(
        cls, message: AIMessage, *, allowed_tools: Mapping[str, BaseTool] | None = None
    ) -> AssistantResponse:
        tool_call = None
        if len(message.tool_calls) == 1:
            raw = message.tool_calls[0]
            command = (raw.get("args") or {}).get("command")
            if raw.get("name") == "execute" and isinstance(command, str) and command:
                tool_call = ExecuteCall(command=command)
            else:
                tool_call = _enabled_call(raw, allowed_tools)

        reasoning, content = assistant_text(message.model_dump())
        return cls(reasoning=reasoning, content=content, tool_call=tool_call)

    def to_message(self, *, candidate_id: str) -> AIMessage:
        tool_calls = []
        if self.tool_call is not None:
            call = self.tool_call
            tool_calls.append(
                {
                    "name": call.name,
                    "args": {"command": call.command} if isinstance(call, ExecuteCall) else call.args,
                    "id": f"review_{candidate_id}",
                    "type": "tool_call",
                }
            )
        return AIMessage(
            content=self.content,
            additional_kwargs={"reasoning_content": self.reasoning},
            tool_calls=tool_calls,
        )


Placement = Literal["INTERNALIZE", "RETAIN", "BOTH"]


class ComponentPlacement(BaseModel):


    model_config = ConfigDict(extra="forbid")

    component_id: str = Field(min_length=1)
    capability: str = Field(min_length=1, max_length=200)
    placement: Placement


class BinaryComponentPlacement(ComponentPlacement):


    placement: Literal["INTERNALIZE", "RETAIN"]


class RetainedSpan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: Literal["reasoning", "content", "command"]
    text: str = Field(min_length=1)
    component_id: str = Field(min_length=1)


class ReviewSubmission(BaseModel):


    model_config = ConfigDict(extra="forbid")

    candidate_id: str = Field(min_length=1)
    decision: Literal["PASS", "REPLACE"]
    replacement: AssistantResponse | None = None
    components_used: list[str] = Field(default_factory=list)
    reason: str = Field(min_length=1, max_length=500)


    placements: list[ComponentPlacement] = Field(default_factory=list)
    retained_spans: list[RetainedSpan] = Field(default_factory=list)

    @model_validator(mode="after")
    def decision_matches_replacement(self) -> ReviewSubmission:
        if self.decision == "PASS" and self.replacement is not None:
            raise ValueError("PASS must not include a replacement")
        if self.decision == "REPLACE" and self.replacement is None:
            raise ValueError("REPLACE requires a complete replacement")
        if self.replacement is not None and not self.replacement.is_actionable:
            raise ValueError("a replacement must contain visible content or a tool call")
        if self.replacement is not None and isinstance(self.replacement.tool_call, EnabledToolCall):
            raise ValueError("a replacement may only call execute")
        if self.placements:
            if self.decision != "REPLACE":
                raise ValueError("only REPLACE may carry placements")
            if {p.component_id for p in self.placements} != set(self.components_used):
                raise ValueError("placements must cover exactly the components_used ids")
        if self.retained_spans:
            if self.decision != "REPLACE" or self.replacement is None:
                raise ValueError("only REPLACE may carry retained_spans")
            retained = {p.component_id for p in self.placements if p.placement in ("RETAIN", "BOTH")}
            if any(span.component_id not in retained for span in self.retained_spans):
                raise ValueError("retained_spans must reference RETAIN components")
            from fahr.span_mask import validate_spans
            fields = {
                "reasoning": self.replacement.reasoning,
                "content": self.replacement.content,
                "command": (
                    self.replacement.tool_call.command
                    if isinstance(self.replacement.tool_call, ExecuteCall) else ""
                ),
            }
            validate_spans(fields, [s.model_dump() for s in self.retained_spans])
        return self


@dataclass(frozen=True)
class ReviewCandidate:
    candidate_id: str
    system_message: dict[str, Any] | None
    context: list[dict[str, Any]]
    original: AssistantResponse
    raw_original: dict[str, Any]
    candidate_issue: str | None = None

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "system_message": self.system_message,
            "context": self.context,
            "original": self.original.model_dump(mode="json"),
            "raw_original": self.raw_original,
            "candidate_issue": self.candidate_issue,
        }


class Reviewer(Protocol):
    async def review(
        self, candidate: ReviewCandidate
    ) -> ReviewSubmission: ...


def serialize_message(message: BaseMessage) -> dict[str, Any]:
    data = message.model_dump(mode="json", exclude_none=True)
    data.pop("id", None)
    return data


def candidate_issue(
    message: AIMessage,
    response: AssistantResponse,
    *,
    allowed_tools: Mapping[str, BaseTool] | None = None,
) -> str | None:
    if len(message.tool_calls) > 1:
        return f"student emitted {len(message.tool_calls)} tool calls; at most one is allowed"
    if message.tool_calls:
        raw = message.tool_calls[0]
        if raw.get("name") == "execute":
            command = (raw.get("args") or {}).get("command")
            if not isinstance(command, str) or not command:
                return "student emitted an execute call without a non-empty command"
        elif raw.get("name") not in (allowed_tools or {}):
            return f"student emitted unsupported tool {raw.get('name')!r}"
        elif _enabled_call(raw, allowed_tools) is None:
            return f"student emitted invalid arguments for tool {raw.get('name')!r}"
    if not response.is_actionable:
        return "student emitted neither visible content nor a structured tool call"
    return None
