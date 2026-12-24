from __future__ import annotations

from fahr.review import ExecuteCall
from fahr.teacher_guidance import TeacherCandidateMiddleware, TeacherHint

from harness_bank.uspto.middlewares.canonical_form_guard import _ANSWER_WRITE


class TeacherEnumerationGuardMiddleware(TeacherCandidateMiddleware):


    name = "teacher-enumeration-guard"

    def hint(self, candidate) -> TeacherHint | None:
        tool_call = candidate.original.tool_call
        if not isinstance(tool_call, ExecuteCall) or not _ANSWER_WRITE.search(tool_call.command):
            return None
        return TeacherHint(
            component_id="middleware:enumeration",
            evidence=(
                "The proposed command writes an answer set directly: "
                f"`{tool_call.command[:300]}`"
            ),
            instruction=(
                "Check whether the candidate follows a parsed product graph and a chemically "
                "explained site/family choice. If competing families remain plausible, compare "
                "them before varying halides or protecting groups. Parsing, MCS and atom deltas "
                "validate representation; they do not identify the recorded reaction. Do not "
                "force three candidates, minimum-atom ranking or unobserved dataset frequencies. "
                "PASS a justified write; REPLACE only a material unsupported choice or graph error."
            ),
        )
