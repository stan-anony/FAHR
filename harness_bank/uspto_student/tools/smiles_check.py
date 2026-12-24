from __future__ import annotations

import json
import shlex

from langchain_core.tools import StructuredTool, tool

from deepagents_harbor.backend import HarborSandboxBackend
from deepagents_harbor.current import current_backend

_SCRIPT = 'import json, sys\nspec = json.loads(sys.argv[1])\n\ndef boot():\n    try:\n        from rdkit import Chem\n        return Chem\n    except ImportError:\n        import subprocess\n        r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "rdkit"],\n                           capture_output=True, text=True, timeout=spec["install_timeout"])\n        if r.returncode != 0:\n            print("ERROR: rdkit install failed:", (r.stderr or r.stdout)[-400:])\n            sys.exit(2)\n        from rdkit import Chem\n        return Chem\n\nChem = boot()\nfrom rdkit.Chem import rdFMCS\n\nMAP_RE = __import__("re").compile(r":\\d+\\]")\n\ndef parse(s, label):\n    if MAP_RE.search(s):\n        print(f"  WARN {label}: atom-mapping numbers present (strip them: {s!r})")\n    m = Chem.MolFromSmiles(s)\n    if m is None:\n        print(f"  FAIL {label}: invalid SMILES: {s!r}")\n        return None\n    return m\n\ndef heavy(m):\n    return sum(1 for a in m.GetAtoms() if a.GetAtomicNum() > 1)\n\ndef elements(m):\n    return sorted({a.GetSymbol() for a in m.GetAtoms() if a.GetAtomicNum() > 1})\n\nLG_OK = {"Cl","Br","I","F","P","S","B","Si","Na","K","Li","Mg","Zn","Cu","Sn","O"}\n\nHANDLE = {"Cl","Br","I","P","B","Sn","Si","Mg","Zn","Li","Cu","S"}\n\ndef site_clusters(mol, idxs):\n\n    idxs, seen, clusters = set(idxs), set(), 0\n    for i in idxs:\n        if i in seen:\n            continue\n        clusters += 1\n        stack = [i]\n        while stack:\n            x = stack.pop()\n            if x in seen:\n                continue\n            seen.add(x)\n            for b in mol.GetAtomWithIdx(x).GetBonds():\n                y = b.GetOtherAtomIdx(x)\n                if y in idxs and y not in seen:\n                    stack.append(y)\n    return clusters\n\nprod = parse(spec["product"], "product")\nif prod is None:\n    sys.exit(1)\np_heavy, p_elem = heavy(prod), set(elements(prod))\nprint(f"product: {Chem.MolToSmiles(prod)}  heavy_atoms={p_heavy} elements={sorted(p_elem)}")\n\nfor i, cand in enumerate(spec["candidate_sets"], 1):\n    print(f"--- candidate set {i} ({len(cand)} reactants)")\n    mols, ok = [], True\n    tot = 0\n    r_elem = set()\n    for j, s in enumerate(cand, 1):\n        m = parse(s, f"r{j}")\n        if m is None:\n            ok = False\n            continue\n        can = Chem.MolToSmiles(m)\n        h = heavy(m)\n        tot += h\n        r_elem |= set(elements(m))\n        print(f"  r{j}: {can}  heavy_atoms={h}")\n        if can == Chem.MolToSmiles(prod):\n            ok = False\n            print(f"  FAIL r{j}: identical to the product — no reaction predicted")\n        mols.append((j, m, h))\n    if not ok:\n        print("  VERDICT: FAIL (see FAIL lines above)")\n        continue\n    missing = p_elem - r_elem\n    extra = r_elem - p_elem\n    if missing:\n        ok = False\n        print(f"  FAIL atom budget: product elements absent from reactants: {sorted(missing)} (dropped fragment?)")\n    if extra:\n        bad = extra - LG_OK\n        tag = "leaving-group/reagent candidates" if not bad else "FAIL unexpected elements"\n        if bad:\n            ok = False\n        print(f"  {\'INFO\' if not bad else \'FAIL\'} extra elements in reactants: {sorted(extra)} ({tag})")\n    if tot < p_heavy:\n        ok = False\n        print(f"  FAIL atom budget: reactants have {tot} heavy atoms < product {p_heavy} (product atoms unaccounted)")\n    else:\n        print(f"  atom budget: reactants {tot} vs product {p_heavy} heavy atoms (delta {tot - p_heavy} = leaving groups/reagents)")\n    if tot - p_heavy <= 1 and not (extra & HANDLE):\n        print("  WARN no-handle: no halide/P/B/metal handle among the reactants and near-zero atom surplus — "\n              "if this is a coupling/substitution disconnection, one partner MUST bear a leaving group "\n              "at the reaction center (a bare C-H cannot react); fine only for addition-type chemistry")\n    for j, m, h in mols:\n        try:\n            mcs = rdFMCS.FindMCS([m, prod], timeout=10,\n                                 bondCompare=rdFMCS.BondCompare.CompareOrderExact)\n            cov = mcs.numAtoms / max(h, 1)\n            print(f"  r{j} MCS coverage vs product: {mcs.numAtoms}/{h} = {cov:.2f}"\n                  + ("" if cov >= 0.85 else "  <-- LOW: skeleton drift vs product (transcription error?)"))\n            patt = Chem.MolFromSmarts(mcs.smartsString)\n            outside = [x for x in range(prod.GetNumAtoms())\n                       if x not in set(prod.GetSubstructMatch(patt))]\n            nsites = site_clusters(prod, outside) if outside else 0\n            print(f"  r{j} changed product sites: {len(outside)} atom(s) in {nsites} site(s)"\n                  + ("" if nsites <= 1 else\n                     "  <-- 2+ disconnected changed sites: a single recorded step changes "\n                     "ONE site (over-transformation?)"))\n        except Exception as e:\n            print(f"  r{j} MCS: error {e}")\n    print(f"  VERDICT: {\'PASS (mechanical checks only — still judge forward plausibility)\' if ok else \'FAIL\'}")\n'

@tool
def smiles_check(
    product: str,
    candidate_sets: list[list[str]],
    install_timeout: int = 180,
) -> str:
    """Mechanically score retrosynthesis candidate reactant sets against the
    product SMILES with RDKit (auto-installed on first call). `candidate_sets`
    is a list of candidate answers, each a list of reactant SMILES — pass
    EVERY candidate you are considering, one call. Per set reports: fragment
    validity (FAIL kills the set), RDKit-canonical form of each fragment (the
    exact string to ship — the grader is string-exact with no
    canonicalization), atom-mapping-number warnings, heavy-atom budget vs the
    product (every product atom must be accounted for), unexpected-element
    flags (only leaving-group elements may appear in reactants but not the
    product), and per-fragment MCS coverage against the product skeleton
    (coverage << 1.0 = you drifted from the skeleton: wrong ring, wrong
    substituent position — a transcription error, not a disconnection). Use
    this BEFORE choosing a candidate, never on a single favorite."""
    spec = {
        "product": product,
        "candidate_sets": [[str(s) for s in cand] for cand in candidate_sets],
        "install_timeout": max(60, min(int(install_timeout), 600)),
    }
    cmd = f"python3 - {shlex.quote(json.dumps(spec))} <<'PYEOF'\n{_SCRIPT}\nPYEOF"
    try:
        r = current_backend.get().execute(cmd, timeout=int(install_timeout) + 120)
    except Exception as e:
        return f"error: backend execute failed: {e}"
    return r.output if r.exit_code in (0, 1) else f"error (exit {r.exit_code}): {r.output}"


def make_tool(backend: HarborSandboxBackend) -> StructuredTool:

    return smiles_check
