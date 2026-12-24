from __future__ import annotations

import json
import logging
import re
import shlex
from typing import Any

from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain_core.messages import AIMessage, HumanMessage

from deepagents_harbor.current import current_backend

_FIELD = re.compile(r"###\s*(answer_position|output_path)\s*\n([^\n]+)")

_PROBE = 'import json, re, sys\nimport openpyxl\nfrom openpyxl.utils import range_boundaries, get_column_letter\n\noutp, rng = sys.argv[1], sys.argv[2]\nsheet = None\nif "!" in rng:\n    sheet, rng = rng.split("!", 1)\n    sheet = sheet.strip("\'")\nNUMERIC = re.compile(r"^-?\\d+(\\.\\d+)?$")\nTIME = re.compile(r"^\\d{1,2}:\\d{2}(:\\d{2})?(\\s*[AP]M)?$", re.I)\nDATE = re.compile(r"^\\d{4}-\\d{2}-\\d{2}")\nERRORS = {"#VALUE!", "#NAME?", "#REF!", "#DIV/0!", "#NULL!", "#NUM!"}\ntry:\n    wb = openpyxl.load_workbook(outp)\n    ws = wb[sheet] if sheet else wb.active\n    min_c, min_r, max_c, max_r = range_boundaries(rng)\n    if (max_r - min_r + 1) * (max_c - min_c + 1) > 20000:\n        print(json.dumps({"status": "skip"}))\n        sys.exit(0)\n    nonempty, formulas, numstrings, errlits = [], [], [], []\n    values = set()\n    for row in range(min_r, max_r + 1):\n        for col in range(min_c, max_c + 1):\n            c = ws.cell(row=row, column=col)\n            coord = f"{get_column_letter(col)}{row}"\n            v = c.value\n            if v is None:\n                continue\n            nonempty.append(coord)\n            values.add(repr(v))\n            if isinstance(v, str):\n                if v.startswith("="):\n                    formulas.append(coord)\n                elif v in ERRORS:\n                    errlits.append(coord)\n                elif NUMERIC.match(v.strip()) or TIME.match(v.strip()) or DATE.match(v.strip()):\n                    numstrings.append(coord)\n    flags = []\n    if not nonempty:\n        flags.append({"flag": "ALL_EMPTY", "detail": "every cell in the answer range is empty"})\n    if formulas:\n        flags.append({"flag": "FORMULA_STRING", "cells": formulas[:5]})\n    if errlits:\n        flags.append({"flag": "ERROR_LITERAL", "cells": errlits[:5]})\n    if len(numstrings) >= 2:\n        flags.append({"flag": "NUMERIC_STRING", "cells": numstrings[:5]})\n    if len(nonempty) >= 6 and len(values) == 1:\n        flags.append({"flag": "SAME_VALUE", "detail": f"all {len(nonempty)} non-empty cells are identical"})\n    print(json.dumps({"status": "ok", "flags": flags}))\nexcept Exception as e:\n    print(json.dumps({"status": "error", "error": str(e)[:200]}))\n'.strip()

_REJECT = (
    "FINISH REJECTED (attempt {k}/{cap}): the answer range in your output "
    "workbook failed mechanical checks:\n"
    "{lines}\n"
    "Fix these before finishing: deliver literal computed values (the "
    "sandbox has no LibreOffice — an unverifiable formula string is a "
    "gamble, and an empty or broken answer range scores 0). If every "
    "flagged point is exactly what the instruction and the worked examples "
    "require (e.g. a genuinely constant fill), say so explicitly and "
    "finish again."
)

_DETAIL = {
    "ALL_EMPTY": "- answer range is completely EMPTY — your values landed elsewhere (wrong sheet/column/row); re-check coordinates with ws[\"...\"] reads",
    "FORMULA_STRING": "- formula strings in cells {cells} — write computed literal values instead",
    "ERROR_LITERAL": "- error literals in cells {cells} — a broken formula's output, not an answer",
    "NUMERIC_STRING": "- numbers/times written as TEXT in cells {cells} — write typed values (float/int/datetime), strings score 0 against numeric answers",
    "SAME_VALUE": "- {detail} — a conditional column collapsing to one constant usually means the rule is wrong",
}


class AnswerRangeGuardMiddleware(AgentMiddleware):


    MAX_NUDGES = 2

    def __init__(self, logger: logging.Logger | None = None) -> None:
        super().__init__()
        self._logger = logger or logging.getLogger("answer-range-guard")
        self._nudges = 0

    @staticmethod
    def _task_fields(state) -> tuple[str, str] | None:
        messages = list(state.get("messages") or [])
        text = ""
        for message in messages:
            if isinstance(message, HumanMessage):
                content = message.content
                text = content if isinstance(content, str) else str(content)
                break
        fields = {m.group(1): m.group(2).strip() for m in _FIELD.finditer(text)}
        if not all(fields.get(key) for key in ("answer_position", "output_path")):
            return None
        return fields["answer_position"], fields["output_path"]

    async def _flags(self, rng: str, outp: str) -> dict[str, Any]:
        cmd = (
            "python3 - "
            + " ".join(shlex.quote(arg) for arg in (outp, rng))
            + " <<'PYEOF'\n"
            + _PROBE
            + "\nPYEOF"
        )
        try:
            r = await current_backend.get().aexecute(cmd, timeout=90)
        except Exception as e:
            self._logger.warning("[answer-range-guard] probe failed, allowing finish: %s", e)
            return {"status": "error"}
        lines = (r.output or "").strip().splitlines()
        if not lines:
            return {"status": "error"}
        try:
            return json.loads(lines[-1])
        except ValueError:
            self._logger.warning("[answer-range-guard] probe output unparsable, allowing finish")
            return {"status": "error"}

    def _check(self, state, result: dict[str, Any]) -> dict[str, Any] | None:
        if self._nudges >= self.MAX_NUDGES:
            return None
        if result.get("status") != "ok" or not result.get("flags"):
            return None
        messages = list(state.get("messages") or [])
        if not messages:
            return None
        last = messages[-1]
        if not isinstance(last, AIMessage) or last.tool_calls:
            return None
        self._nudges += 1
        lines = "\n".join(
            _DETAIL[f["flag"]].format(cells=f.get("cells", []), detail=f.get("detail", ""))
            for f in result["flags"]
        )
        self._logger.warning(
            "[answer-range-guard] finish attempt with flags %s — rejecting (%d/%d)",
            [f["flag"] for f in result["flags"]], self._nudges, self.MAX_NUDGES,
        )
        return {
            "messages": [
                HumanMessage(
                    content=_REJECT.format(k=self._nudges, cap=self.MAX_NUDGES, lines=lines),
                    name="answer-range-guard",
                )
            ],
            "jump_to": "model",
        }

    @hook_config(can_jump_to=["model"])
    def after_model(self, state, runtime) -> dict[str, Any] | None:

        return None

    @hook_config(can_jump_to=["model"])
    async def aafter_model(self, state, runtime) -> dict[str, Any] | None:
        fields = self._task_fields(state)
        if fields is None:
            return None
        rng, outp = fields
        result = await self._flags(rng, outp)
        return self._check(state, result)


def make_middleware() -> AnswerRangeGuardMiddleware:

    return AnswerRangeGuardMiddleware()
