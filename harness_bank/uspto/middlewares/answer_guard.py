from __future__ import annotations

from fahr.teacher_guidance import TeacherCandidateMiddleware, TeacherHint


class TeacherAnswerGuardMiddleware(TeacherCandidateMiddleware):


    name = "teacher-answer-guard"

    def hint(self, candidate) -> TeacherHint | None:
        if candidate.original.tool_call is not None or not candidate.original.content.strip():
            return None
        return TeacherHint(
            component_id="middleware:answer-file",
            evidence="The candidate is a final response without an execute call.",
            instruction=(
                "PASS only when fresh student-visible evidence shows /app/answer.txt exists, "
                "holds exactly one dot-separated SMILES line (no prose, no empty fragments, no "
                "atom-mapping numbers), was read back, and passed the mechanical contract "
                "battery AFTER its last write. A missing or empty answer file scores 0 "
                "regardless of the reasoning."
            ),
        )
