from __future__ import annotations

import logging
from typing import Any

from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain_core.messages import AIMessage, HumanMessage

from deepagents_harbor.current import current_backend

_ANSWER_PATH = "/app/answer.txt"

_PROBE = (
    f'if [ ! -f {_ANSWER_PATH} ]; then echo MISSING; '
    f'elif [ ! -s {_ANSWER_PATH} ] || ! grep -q "[^[:space:]]" {_ANSWER_PATH}; '
    f'then echo EMPTY; else head -c 300 {_ANSWER_PATH}; fi'
)

_REJECT = (
    "FINISH REJECTED (attempt {k}/{cap}): {path} is {why}. A missing or "
    "empty answer file scores 0 regardless of your reasoning. Write your "
    "final reactant SMILES (dot-separated, one line) to {path} NOW, read it "
    "back, run your final verification, and only then finish."
)

_FORMAT_REJECT = (
    "FINISH REJECTED (attempt {k}/{cap}): {path} does not look like a "
    "dot-separated SMILES line (found: {found!r}). The grader string-matches "
    "the file content — write ONLY the reactant SMILES joined by '.', no "
    "prose, no labels, then verify and finish."
)


class AnswerGuardMiddleware(AgentMiddleware):


    name = "answer-guard"

    MAX_NUDGES = 3

    def __init__(
        self, logger: logging.Logger | None = None, strict: bool = False
    ) -> None:
        super().__init__()
        self._logger = logger or logging.getLogger(__name__)
        self._strict = strict
        self._nudges = 0

    def _parse_probe(self, out: str) -> tuple[str, str]:
        out = (out or "").strip()
        if out == "MISSING":
            return "missing", ""
        if out == "EMPTY":
            return "empty", ""
        if self._strict:
            import re

            if not re.fullmatch(r"[A-Za-z0-9@+\-\[\]()=#$:/\\.%*]+", out.splitlines()[0].strip()):
                return "bad_format", out[:80]
        return "ok", out

    def _answer_state(self) -> tuple[str, str]:

        try:
            r = current_backend.get().execute(_PROBE, timeout=30)
        except Exception as e:
            self._logger.warning("[answer-guard] probe failed, allowing finish: %s", e)
            return "ok", ""
        return self._parse_probe(r.output)

    async def _answer_state_async(self) -> tuple[str, str]:
        try:
            r = await current_backend.get().aexecute(_PROBE, timeout=30)
        except Exception as e:
            self._logger.warning("[answer-guard] probe failed, allowing finish: %s", e)
            return "ok", ""
        return self._parse_probe(r.output)

    def _check(self, state, status: str, found: str) -> dict[str, Any] | None:
        if self._nudges >= self.MAX_NUDGES:
            return None
        messages = list(state.get("messages") or [])
        if not messages:
            return None
        last = messages[-1]
        if not isinstance(last, AIMessage) or last.tool_calls:
            return None
        if status == "ok":
            return None
        self._nudges += 1
        self._logger.warning(
            "[answer-guard] finish attempt with answer file %s — rejecting (%d/%d)",
            status, self._nudges, self.MAX_NUDGES,
        )
        if status == "bad_format":
            text = _FORMAT_REJECT.format(k=self._nudges, cap=self.MAX_NUDGES,
                                         path=_ANSWER_PATH, found=found)
        else:
            text = _REJECT.format(k=self._nudges, cap=self.MAX_NUDGES,
                                  path=_ANSWER_PATH, why=status)
        return {
            "messages": [HumanMessage(content=text, name="answer-guard")],
            "jump_to": "model",
        }

    @hook_config(can_jump_to=["model"])
    def after_model(self, state, runtime) -> dict[str, Any] | None:
        status, found = self._answer_state()
        return self._check(state, status, found)

    @hook_config(can_jump_to=["model"])
    async def aafter_model(self, state, runtime) -> dict[str, Any] | None:
        status, found = await self._answer_state_async()
        return self._check(state, status, found)


def make_middleware() -> AnswerGuardMiddleware:

    return AnswerGuardMiddleware()
