from __future__ import annotations

import json
import shlex

from langchain_core.tools import StructuredTool, tool

from deepagents_harbor.backend import HarborSandboxBackend
from deepagents_harbor.current import current_backend

_SCRIPT = 'import json, os, re, sys\nspec = json.loads(sys.argv[1])\npath = spec["path"]\nfails = 0\n\ndef report(ok, label):\n    global fails\n    fails += not ok\n    print(("PASS" if ok else "FAIL") + " " + label)\n\nif not os.path.exists(path):\n    print(f"FAIL exists: {path}: no such file — a missing answer file scores 0")\n    sys.exit(1)\nreport(True, f"exists: {path}")\n\nraw = open(path, "rb").read()\nreport(bool(raw.strip()), f"non-empty: {len(raw)}B")\nif not raw.strip():\n    sys.exit(1)\n\ntext = raw.decode("utf-8", errors="replace")\nlines = [ln for ln in text.splitlines() if ln.strip()]\nreport(len(lines) == 1, f"single line ({len(lines)} non-empty lines)")\nline = lines[0].strip()\nreport(line == lines[0] or True, f"content: {line[:200]!r}")\n\nfrags = line.split(".")\nreport(all(f.strip() for f in frags), f"no empty fragments ({len(frags)} fragments)")\nfrags = [f.strip() for f in frags]\nreport(not any(re.search(r"\\s", f) for f in frags), "no whitespace inside fragments")\n\nMAP_RE = re.compile(r":\\d+\\]")\nmapped = [f for f in frags if MAP_RE.search(f)]\nreport(not mapped, f"no atom-mapping numbers ({len(mapped)} fragments mapped: {mapped[:2]})")\n\ndef boot():\n    try:\n        from rdkit import Chem\n        return Chem\n    except ImportError:\n        import subprocess\n        r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "rdkit"],\n                           capture_output=True, text=True, timeout=spec["install_timeout"])\n        if r.returncode != 0:\n            print("ERROR: rdkit install failed:", (r.stderr or r.stdout)[-400:])\n            sys.exit(2)\n        from rdkit import Chem\n        return Chem\n\nChem = boot()\n\ncanonical, mols = [], []\nfor i, f in enumerate(frags, 1):\n    f2 = MAP_RE.sub("]", f)\n    m = Chem.MolFromSmiles(f2)\n    if m is None:\n        report(False, f"fragment {i}: valid SMILES ({f[:80]!r})")\n        continue\n    can = Chem.MolToSmiles(m)\n    canonical.append(can)\n    mols.append(m)\n    if can != f:\n        print(f"INFO fragment {i}: not in canonical form ({f[:60]!r} -> {can[:60]!r})")\nreport(len(canonical) == len(frags), "all fragments valid SMILES")\n\nif spec["product"] and mols:\n    pm = Chem.MolFromSmiles(spec["product"])\n    if pm is not None:\n        from rdkit.Chem import rdFMCS\n        p_heavy = sum(1 for a in pm.GetAtoms() if a.GetAtomicNum() > 1)\n        p_elem = {a.GetSymbol() for a in pm.GetAtoms() if a.GetAtomicNum() > 1}\n        p_can = Chem.MolToSmiles(pm)\n        for i, can in enumerate(canonical, 1):\n            report(can != p_can, f"fragment {i}: is not the product itself (no reaction predicted)")\n        p_set = []\n        for pf in spec["product"].split("."):\n            pfm = Chem.MolFromSmiles(pf.strip()) if pf.strip() else None\n            if pfm is not None:\n                p_set.append(Chem.MolToSmiles(pfm))\n        if p_set:\n            report(sorted(canonical) != sorted(p_set),\n                   "answer SET: is not the product set itself (no reaction predicted)")\n        r_elem = {a.GetSymbol() for m in mols for a in m.GetAtoms() if a.GetAtomicNum() > 1}\n        tot = sum(sum(1 for a in m.GetAtoms() if a.GetAtomicNum() > 1) for m in mols)\n        missing = p_elem - r_elem\n        report(not missing, f"atom budget: product elements covered (missing: {sorted(missing) or \'none\'})")\n        report(tot >= p_heavy, f"atom budget: reactants {tot} >= product {p_heavy} heavy atoms")\n        for i, m in enumerate(mols, 1):\n            h = sum(1 for a in m.GetAtoms() if a.GetAtomicNum() > 1)\n            try:\n                mcs = rdFMCS.FindMCS([m, pm], timeout=10,\n                                     bondCompare=rdFMCS.BondCompare.CompareOrderExact)\n                cov = mcs.numAtoms / max(h, 1)\n                print(f"INFO fragment {i} MCS coverage vs product: {mcs.numAtoms}/{h} = {cov:.2f}"\n                      + ("" if cov >= 0.85 else "  <-- LOW: skeleton drift"))\n            except Exception as e:\n                print(f"INFO fragment {i} MCS: error {e}")\n\nif fails == 0 and spec["rewrite_canonical"]:\n    out = ".".join(canonical)\n    if out != line:\n        with open(path, "w") as fh:\n            fh.write(out + "\\n")\n        print(f"REWRITE: file rewritten in RDKit-canonical form: {out[:200]!r}")\n    else:\n        print("INFO: file already in canonical form")\n\nprint(f"VERDICT: {\'PASS — answer file satisfies the output contract\' if fails == 0 else f\'FAIL ({fails} checks failed)\'}")\nsys.exit(0 if fails == 0 else 1)\n'

@tool
def verify_answer(
    path: str = "/app/answer.txt",
    product: str = "",
    rewrite_canonical: bool = True,
    install_timeout: int = 180,
) -> str:
    """Run the mechanical output-contract battery on the retrosynthesis
    answer file: exists at the exact path, non-empty, single line,
    "."-separated fragments with no empties and no inner whitespace, no
    atom-mapping numbers, every fragment a valid SMILES (RDKit,
    auto-installed on first call). With `rewrite_canonical=True` (default)
    the file is rewritten with each fragment in RDKit-canonical form — the
    grader is an exact string set match with NO canonicalization and dataset
    references are RDKit-canonical, so this rescues chemically-correct
    answers written in a non-canonical string. Pass `product` (the product
    SMILES from the instruction) to also get the atom-budget and MCS
    skeleton-drift summary on the final set. Run this as the LAST step
    before finishing; finish only on a PASS verdict."""
    spec = {
        "path": path,
        "product": product,
        "rewrite_canonical": bool(rewrite_canonical),
        "install_timeout": max(60, min(int(install_timeout), 600)),
    }
    cmd = f"python3 - {shlex.quote(json.dumps(spec))} <<'PYEOF'\n{_SCRIPT}\nPYEOF"
    try:
        r = current_backend.get().execute(cmd, timeout=int(install_timeout) + 120)
    except Exception as e:
        return f"error: backend execute failed: {e}"
    return r.output if r.exit_code in (0, 1) else f"error (exit {r.exit_code}): {r.output}"


def make_tool(backend: HarborSandboxBackend) -> StructuredTool:

    return verify_answer
