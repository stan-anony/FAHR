from __future__ import annotations

import re

from fahr.teacher_guidance import TeacherCandidateMiddleware, TeacherHint


class StallMiddleware(TeacherCandidateMiddleware):
    name = "teacher-stall-guard"
    _intent = re.compile(r"(let me|i will|i'll|going to|next|step \d|then i)", re.I)

    def hint(self, candidate):
        proposal = candidate.original
        if proposal.tool_call is not None:
            return None
        if (
            proposal.content.strip()
            and not self._intent.search(proposal.content[-300:])
            and not proposal.content.rstrip().endswith(":")
        ):
            return None
        evidence = (
            "no tool call"
            if not proposal.content.strip()
            else f"intent without action: `{proposal.content[-300:]}`"
        )
        return TeacherHint(
            component_id="middleware:stall",
            evidence=evidence,
            instruction=(
                "An empty or intent-only turn wastes the student's 40-turn "
                "budget and can silently end the trial. REPLACE with the "
                "concrete next execute action now (the first action of a "
                "trial should explore the input workbook: list sheets, "
                "dimensions, headers, and any pre-filled cells in the "
                "answer range); PASS only a finish that carries a real "
                "visible summary of what was delivered and verified."
            ),
        )
