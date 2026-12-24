from __future__ import annotations

from fahr.teacher_guidance import TeacherCandidateMiddleware, TeacherHint


class TeacherCompletenessGuardMiddleware(TeacherCandidateMiddleware):


    name = "teacher-completeness-guard"

    def hint(self, candidate) -> TeacherHint | None:
        if candidate.original.tool_call is not None or not candidate.original.content.strip():
            return None
        return TeacherHint(
            component_id="middleware:completeness",
            evidence="The candidate is a final response without an execute call.",
            instruction=(
                "Check for concrete lost scaffold atoms, invalid fragments, or a missing "
                "chemically necessary partner using visible evidence. Atom-count/MCS flags "
                "are diagnostic, not proof of reaction identity or reference membership. "
                "A recorded reactant list need not be a fully balanced equation: do not "
                "automatically add water, redox reagents or counterions to satisfy a count. "
                "PASS when the choice and saved output are adequately supported; REPLACE "
                "only a concrete omission, not an uncertain representation convention."
            ),
        )
