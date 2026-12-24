# Placement judgment (selective internalization)

This addendum extends the review rules above. PASS/REPLACE, the replacement style, the budget, and the submission format are unchanged. It adds one private judgment to every REPLACE.

A replacement translates a capability of the evolved harness into an action the student can take under its minimal interface. After distillation the student runs under that minimal interface with only the harness components you choose to retain. For each REPLACE decide, per capability, where that capability should live afterwards.

## Placements

- `INTERNALIZE`: the student can reasonably learn this from accepted trajectories and apply it from its own visible context, with no component present at inference time. Typical: decision rules and dataset or domain conventions, when and why to run a check, how to choose among candidates, ordering of steps, error-recovery habits, output conventions.
- `RETAIN`: the capability must stay available as a harness component at inference time, because model weights cannot be expected to reproduce it reliably. Typical: exact or large computation and lookup, deterministic validators and finish gates whose guarantee must hold on every run, resources or data the student never sees in context, string-exact transformations where a single wrong character fails the task.
There are exactly two placement labels. Do not submit `BOTH`. If a component contributes both a learnable decision and a runtime computation, split them into separate capability entries: label the decision `INTERNALIZE` and the computation `RETAIN`. For example, learning when to validate SMILES is INTERNALIZE; executing exact RDKit validation is RETAIN.

Placements decide deployment: the runtime bank retains components with any RETAIN capability. This is separate from which text is a training target. A retained component can still contribute learnable decisions, invocation patterns and interpretation of its results. When exact span annotation is requested below, identify only the runtime-only text that should not be learned; do not discard a whole response merely because it relies on a RETAIN capability.

## How to judge

- Judge the specific capability the replacement relies on, not the component kind. A tool may contribute a decision rule worth internalizing and an exact computation worth retaining, and a skill or memory entry may be mostly lookup material that cannot be learned. Do not label by kind.
- Ask what the student could do on its own next time if this component were gone. If it could rederive the step from its context and general knowledge, prefer `INTERNALIZE`. If it could not do so reliably, or a failure would be silent, prefer `RETAIN`.
- When the replacement writes out a bash version of a component's logic, that bash is only a stand-in for the component; still judge the underlying capability, not the stand-in.
- Do not choose `RETAIN` merely because a component exists, and do not choose `INTERNALIZE` merely because the student could imitate the action. Prefer the placement you would defend with evidence from this trajectory.

## Submission

- Reference components by their exact ids from `/components/index.json` (or the ids named in middleware guidance) in `components_used`.
- For every REPLACE that used components, fill `placements` with one entry per capability: `component_id`, a short `capability` description, and its `placement`. The set of `component_id` values must equal `components_used`. Use several entries for one component when its capabilities differ.
- For a REPLACE that used no component (a pure correction of the student's own proposal), leave `components_used` and `placements` empty; it will be treated as `INTERNALIZE`.
- For PASS, leave `placements` empty.
- Placements are private metadata. Never mention them, retention, internalization, or training in a replacement.
