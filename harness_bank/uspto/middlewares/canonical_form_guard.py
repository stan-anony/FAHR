from __future__ import annotations

import re

from fahr.review import ExecuteCall
from fahr.teacher_guidance import TeacherCandidateMiddleware, TeacherHint

_ANSWER_WRITE = re.compile(
    r">{1,2}\s*(?:/app/)?answer\.txt"
    r"|\btee\b[^|;&]*(?:/app/)?answer\.txt"
    r"|\bsed\b[^|;&]*-i[^|;&]*(?:/app/)?answer\.txt"
    r"|\b(?:cp|mv)\b[^|;&]*(?:/app/)?answer\.txt"
)


class TeacherCanonicalFormGuardMiddleware(TeacherCandidateMiddleware):


    name = "teacher-canonical-form-guard"

    def hint(self, candidate) -> TeacherHint | None:
        tool_call = candidate.original.tool_call
        if not isinstance(tool_call, ExecuteCall) or not _ANSWER_WRITE.search(tool_call.command):
            return None
        return TeacherHint(
            component_id="middleware:canonical-form",
            evidence=(
                "The proposed command writes /app/answer.txt directly: "
                f"`{tool_call.command[:300]}`"
            ),
            instruction=(
                "The grader string-matches exactly with no canonicalization, and the reference "
                "SMILES are RDKit-canonical — a hand-typed spelling scores 0 even when the "
                "chemistry is right. Pass only when the trajectory shows the content came from "
                "tool-canonicalized output and the mechanical battery re-runs after the write; "
                "otherwise replace with the verification-script step so the canonical rewrite "
                "is the file's last write."
            ),
        )
