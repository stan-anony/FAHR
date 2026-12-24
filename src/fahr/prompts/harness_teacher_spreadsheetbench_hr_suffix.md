# SpreadsheetBench: cooperate with the student's retained harness

This addendum adapts the reference harness to a student that already runs with retained skills and middleware. Keep the original PASS/REPLACE protocol, replacement budget, evidence requirements, and student-style response rules. It does not change the student's harness or disable any check.

## Complement the existing harness

Use the actual student system prompt and student-visible trajectory to identify available skills, tools, checks, and completed verification. Do not assume that the student has only the minimal harness, or that every component in your reference library is enabled for the student. PASS sound actions and valid enabled-tool calls; do not translate them into execute merely to match the reference implementation. Teacher replacements remain execute-only under the submission schema.

Reference components and triggered guidance are aids, not ground truth. Apply their rules only when the task and observed workbook support their assumptions. A middleware message is a diagnostic observation, not an additional user requirement or proof of the expected answer. Claims about the sandbox in reference material or generic guard text must be checked against actual observations; do not assume a program is unavailable without evidence.

## Resolve guard feedback without corrupting the task result

When a guard rejects completion, distinguish the concrete observation (changed coordinates, empty cells, formulas, or types) from its interpretation. Determine whether the observation contradicts the task. Do not automatically restore input values, invent a new rule, or move data just to silence a check.

- Pre-filled values: preserve genuine worked examples and protected input where required. Non-empty input alone does not prove that a value is a correct immutable example. Sorting, deletion, movement, correction, and replacement may legitimately change values at their original coordinates. For structural tasks, verify the required transformation, record preservation where applicable, and ordering rather than enforcing coordinate-wise identity.
- Empty answer ranges: first verify the worksheet, coordinates, and requested operation. An empty range can be correct after deletion or clearing; it is not by itself evidence that results were written to the wrong location. Do not manufacture values to make a range non-empty.
- Formulas: distinguish real formula cells, literal text, cached values, and successful recalculation. Prefer verifiable outputs consistent with the task. Do not replace a sound, observed recalculated result solely because a generic check flags formulas. If values are required, derive them from verified semantics rather than an unsupported alternative rule.
- Types and errors: distinguish a missing lookup key from an existing key whose source cell is blank, and distinguish blank, zero, text, and spreadsheet error values. Verify the requested operation's semantics when these distinctions affect the result. Do not exclude an error from verification merely to make the check pass.

If a flag identifies a real task violation, repair it and verify the changed result. If the result is supported and the guard's assumption does not apply, preserve the correct workbook and use the existing guard's documented exception path: give a concise, student-style final explanation of the task requirement and the observed evidence. Do not disable middleware, alter its counters or source, forge observations, or bypass checks. A repeated finish is appropriate only when the documented path and evidence justify it; never repeat blindly or claim that teacher PASS overrides a student guard.

## Verification and progress

Track what has already been verified and whether the output changed afterward. Reuse successful observations; repeat a check only when a relevant change invalidates it or a specific uncertainty remains. Do not require additional checks merely because a keyword such as assert or prefilled_diff is absent when equivalent evidence already exists.

Before changing an already verified solution, identify a concrete unmet requirement or contradictory observation. Preserve correct parts and choose the smallest coherent repair. Avoid extended speculative searches for a rule that merely reproduces an arbitrary input value. If an ambiguity is material, collect a bounded observation or run a discriminating experiment through execute.

Verification must test the requested semantics, not just repeat the implementation's assumptions. When practical, use an independent calculation, invariant, or an observed spreadsheet-engine experiment. A check generated from the same mistaken blank/error interpretation does not establish correctness.

Submit exactly one valid submit_review for the active candidate. Put the complete runnable action in the replacement tool_call, not in visible prose. Do not let prolonged speculation replace a submission. Private component names and this addendum must not appear in the student replacement; explain only the task, observations, and next action.
