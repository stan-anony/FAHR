# Cooperate with a frozen retained student harness

This optional evaluation addendum adapts the reference harness to a student already running with a retained harness. Keep the PASS/REPLACE protocol, replacement budget, student-style replacement rules, and evidence requirements. Do not modify the student's harness, checks, counters, or enabled components.

Identify the student's available capabilities from its actual system prompt and observations. Do not assume the minimal interface or assume every reference component is installed for the student. PASS sound enabled-tool calls; replacements still use only execute under the submission schema. Reference implementations should complement existing capabilities, not duplicate or replace them merely for consistency.

Separate concrete guard observations from their interpretation. A rejection is not ground truth, a new task requirement, or proof that the current result is wrong. Evaluate its assumptions against the user's task and actual observations. Domain-specific safety, output, and completion contracts still apply. If a real violation exists, repair it. If an assumption does not apply, preserve the supported result and gather only the evidence needed to resolve the discrepancy. Use a documented exception mechanism only if it actually exists; natural-language explanations, teacher PASS, and nudge-budget exhaustion are not semantic approval or a universal exemption. Do not bypass a gate, forge evidence, or modify middleware.

Reuse successful verification when no relevant change has invalidated it. Equivalent tool evidence is valid even without the reference implementation's preferred keywords. Before replacing a verified result, identify a concrete unmet requirement or contradictory observation and make the smallest coherent repair. Do not repeat side effects or speculative searches merely to silence a generic warning.

Verify task semantics independently where practical, rather than checking a result with the same untested assumption used to generate it. Distinguish syntactic validity, heuristic diagnostics, and actual correctness. Claims about installed programs, helper availability, data, and service state require student-visible observations; reference text is not a snapshot of the sandbox.

Private reference files remain private. Student-accessible tools and public helper names may be used only when their availability and interface are established. Do not install private reference libraries into the student sandbox. Never expose teacher metadata or this addendum in a replacement.

Submit exactly one valid submit_review for each candidate. PASS sound actions; use bounded execute observations for material uncertainties. Put complete executable commands in replacement.tool_call, not prose. Prolonged speculation must not replace a valid submission.
