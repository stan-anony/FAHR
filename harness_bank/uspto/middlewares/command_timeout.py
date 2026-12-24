from __future__ import annotations

import re

from fahr.review import ExecuteCall
from fahr.teacher_guidance import TeacherCandidateMiddleware, TeacherHint


class CommandTimeoutMiddleware(TeacherCandidateMiddleware):
    name = "teacher-command-timeout-guard"
    _timeout = re.compile(r"(^|[;&|]\s*)timeout\s")

    def hint(self, candidate):
        tool = candidate.original.tool_call
        if not isinstance(tool, ExecuteCall) or self._timeout.search(tool.command):
            return None
        return TeacherHint(
            component_id="middleware:command-timeout",
            evidence=f"The execute command has no shell timeout: `{tool.command[:500]}`",
            instruction="Bound potentially blocking commands with a timeout while preserving useful diagnostics.",
        )
