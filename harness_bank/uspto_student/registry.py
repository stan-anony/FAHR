from __future__ import annotations

import json
from pathlib import Path

BANK_ROOT = Path(__file__).resolve().parent

TOOL_FACTORIES: dict[str, str] = {


    "propose_retrosynthesis": (
        "harness_bank.uspto_student.tools.propose_retrosynthesis:make_tool"
    ),


    "smiles_check": "harness_bank.uspto_student.tools.smiles_check:make_tool",

    "verify_answer": "harness_bank.uspto_student.tools.verify_answer:make_tool",
}

MIDDLEWARE_FACTORIES: dict[str, str] = {


    "answer_guard": (
        "harness_bank.uspto_student.middlewares.answer_guard:make_middleware"
    ),


    "completeness_guard": (
        "harness_bank.uspto_student.middlewares.completeness_guard:make_middleware"
    ),
}


def load_manifest() -> dict:
    return json.loads((BANK_ROOT / "manifest.json").read_text(encoding="utf-8"))


def catalog_text() -> str:
    manifest = load_manifest()
    lines = ["uspto_student harness bank", f"root: {BANK_ROOT}", ""]
    lines.append("skills: " + (", ".join(manifest.get("skills", [])) or "(none)"))
    lines.append("memory: " + ("enabled" if manifest.get("memory") else "disabled"))
    tools = manifest.get("tools", [])
    lines.append("tools: " + (", ".join(tools) or "(none)"))
    middlewares = manifest.get("middlewares", [])
    lines.append("middlewares: " + (", ".join(middlewares) or "(none)"))
    return "\n".join(lines)
