from __future__ import annotations

import json
from pathlib import Path

BANK_ROOT = Path(__file__).resolve().parent

TOOL_FACTORIES: dict[str, str] = {}

MIDDLEWARE_FACTORIES: dict[str, str] = {
    "empty_turn_guard": "harness_bank.spreadsheetbench_student.middlewares.empty_turn_guard:make_middleware",
    "output_guard": "harness_bank.spreadsheetbench_student.middlewares.output_guard:make_middleware",
    "prefilled_guard": "harness_bank.spreadsheetbench_student.middlewares.prefilled_guard:make_middleware",
    "answer_range_guard": "harness_bank.spreadsheetbench_student.middlewares.answer_range_guard:make_middleware",
    "turn_budget": "harness_bank.spreadsheetbench_student.middlewares.turn_budget:make_middleware",
}


def load_manifest() -> dict:
    return json.loads((BANK_ROOT / "manifest.json").read_text(encoding="utf-8"))


def catalog_text() -> str:
    manifest = load_manifest()
    lines = ["spreadsheetbench_student harness bank", f"root: {BANK_ROOT}", ""]
    lines.append("skills: " + (", ".join(manifest.get("skills", [])) or "(none)"))
    lines.append("memory: " + ("enabled" if manifest.get("memory") else "disabled"))
    tools = manifest.get("tools", [])
    lines.append("tools: " + (", ".join(tools) or "(none)"))
    middlewares = manifest.get("middlewares", [])
    lines.append("middlewares: " + (", ".join(middlewares) or "(none)"))
    return "\n".join(lines)
