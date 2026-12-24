# Harness memory (uspto)

## Output & answer discipline

- [ ] The grader is an exact string SET match (order-free, case-normalized, "."-separated) with NO chemical canonicalization — ship every reactant in RDKit-canonical form; a chemically-correct molecule written in a non-canonical string scores 0.

- [ ] Write the answer file as ONE line — reactant SMILES joined by "." with no spaces and no prose — then read it back before finishing.

- [ ] Write a best-guess answer file as your FIRST action, then refine it in place — a run that dies mid-analysis still scores whatever is on disk, while an unsubmitted perfect analysis scores 0.

- [ ] Validation must come AFTER the answer file's last write — a check run on an earlier draft is stale evidence; re-run the mechanical battery whenever the file was rewritten since.

- [ ] Copy tool-canonicalized SMILES into the answer file character-for-character, and never retype, reorder, or "simplify" a fragment by hand afterwards — an alternate valid spelling of the correct molecule is a string mismatch, so hand-reverting a canonical string after validation throws the score away; the canonicalizing final gate must be the LAST action before finishing.

## Verification & chemistry-specific checks

- [ ] Never eyeball-parse or hand-transcribe a SMILES — validate and canonicalize every structure with RDKit; fused rings and ring-substitution positions drift when copied by hand.

- [ ] Every candidate reactant set must pass mechanically: all fragments parse, the summed heavy atoms account for EVERY product heavy atom, and each fragment's MCS overlap with the product is near-complete — coverage well below 1.0 means skeleton drift (wrong ring, wrong substituent position), not a creative disconnection.

- [ ] Elements found in reactants but not the product must be explainable as leaving groups/reagents/byproducts (halides, P, S, B, metals, water); any other surplus or deficit means a dropped or invented fragment.

- [ ] Candidate scoring is not submission validation: per-candidate checks rank candidate SETS, but the answer file must still pass the final contract battery after its last write — skipping the file-level gate ships uncanonicalized or contract-violating strings.

- [ ] A verification step must discriminate between your enumerated candidates — re-deriving your own candidate's formula or re-reading the answer file proves consistency, not correctness; a wrong candidate is usually self-consistent too.

## Process & decomposition

- [ ] Enumerate candidates mechanically BEFORE reasoning by hand: run the transform-library enumeration on the product with the stated reaction type, then choose among its candidates — observed losses trace to committing to the first in-head disconnection.

- [ ] The stated reaction type is a HARD filter that outranks every motif prior: a candidate whose transform belongs to a different class is disqualified no matter how salient its motif — a C–C coupling (Sonogashira/Suzuki/Heck) is never an FGI, Protection, Reduction, or heteroatom-alkylation step, and a plain deprotection belongs to the Deprotection class, not FGI.
