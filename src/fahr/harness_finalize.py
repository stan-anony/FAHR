from __future__ import annotations

import ast
import copy
import json
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any, Callable

from fahr.capability_bank import (
    bank_digest, dependency_closure, deploy_catalog, digest, markdown_blocks,
    safe_path, validate_catalog, write_json_new, _isolated_registry, render_markdown,
)

FINALIZE_VERSION = "semantic-harness-v2-minimal"
PROMPT_PATH = Path(__file__).with_name("prompts") / "harness_finalize.md"
TEXT_KINDS = {"skill_rule", "memory_entry"}


def _module_file(bank: Path, module: str) -> Path | None:
    path = bank.joinpath(*module.split(".")) if module else bank
    for candidate in (path.with_suffix(".py"), path / "__init__.py"):
        if candidate.is_file():
            safe_path(bank, candidate.relative_to(bank).as_posix())
            return candidate
    return None


def _source_trees(text: str) -> list[ast.AST]:
    tree = ast.parse(text)
    trees = [tree]
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "\n" in node.value:
            try:
                trees.append(ast.parse(node.value))
            except SyntaxError:
                pass
    return trees


def _runtime_inventory(catalog: dict[str, Any]) -> dict[str, Any]:

    source = Path(catalog["source_bank"])
    units = {u["unit_id"]: u for u in catalog["units"]}
    known_paths = {p.relative_to(source).as_posix(): p for p in source.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    for path in source.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Source bank symlinks are not accepted for finalization: {path}")
    basename_to_paths: dict[str, set[str]] = {}
    for relative in known_paths:
        basename_to_paths.setdefault(Path(relative).name, set()).add(relative)
    inventories = {}
    for uid, unit in units.items():
        if unit["kind"] not in ("tool", "middleware", "skill_asset"):
            continue
        if unit["kind"] == "skill_asset":
            relative = unit["path"]
            if not relative.endswith(".py"):
                inventories[uid] = {"python_files": [], "required_files": [relative], "external_imports": [], "contracts": []}
                continue
            initial = known_paths[relative]
        else:
            initial = _module_file(source, unit["module_relative"])
            if initial is None:
                raise ValueError(f"Missing runtime module: {uid}")
        pending = [initial]
        visited = set()
        required = set(unit.get("required_files", []))
        external = set()
        contracts = []
        while pending:
            path = pending.pop()
            relative = path.relative_to(source).as_posix()
            if relative in visited:
                continue
            visited.add(relative)
            text = path.read_text()
            trees = _source_trees(text)
            parts = list(Path(relative).with_suffix("").parts)
            package_parts = parts[:-1]
            for ancestor in [source, *[source.joinpath(*package_parts[:i]) for i in range(1, len(package_parts) + 1)]]:
                init = ancestor / "__init__.py"
                if init.is_file() and init != path:
                    pending.append(init)
            for node in ast.walk(trees[0]):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    contracts.append({"path": relative, "name": node.name,
                                      "arguments": ast.dump(node.args, include_attributes=False),
                                      "returns": ast.dump(node.returns, include_attributes=False) if node.returns else None,
                                      "decorators": [ast.dump(d, include_attributes=False) for d in node.decorator_list]})
            for tree in trees:
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom) and node.level:
                        keep = len(package_parts) - node.level + 1
                        if keep < 0:
                            raise ValueError(f"Relative import escapes bank: {relative}")
                        target_parts = package_parts[:keep] + ((node.module or "").split(".") if node.module else [])
                        target = _module_file(source, ".".join(target_parts))
                        if target is None:
                            raise ValueError(f"Missing local imported module in {relative}: {node.module}")
                        pending.append(target)
                        for alias in node.names:
                            child = _module_file(source, ".".join(target_parts + [alias.name]))
                            if child:
                                pending.append(child)
                    elif isinstance(node, (ast.Import, ast.ImportFrom)):
                        imports = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
                        for name in imports:
                            if name.startswith("harness_bank."):
                                raise ValueError(f"Runtime import still targets the live source bank: {relative}: {name}")
                            local = _module_file(source, name)
                            if local:
                                pending.append(local)
                            else:
                                external.add(name)
                    if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                        continue
                    value = node.value
                    for candidate in known_paths:
                        if candidate != relative and candidate in value:
                            required.add(candidate)
                    if value in basename_to_paths:
                        candidates = basename_to_paths[value]
                        if len(candidates) == 1:
                            required.update(candidates)
                        else:
                            adjacent = (path.parent / value).relative_to(source).as_posix()
                            if adjacent in candidates:
                                required.add(adjacent)
                    for match in re.finditer(r"/opt/fahr/harness/([A-Za-z0-9_.\-/]+)", value):
                        resource = match.group(1).rstrip("/.,")
                        resolved = safe_path(source, resource)
                        if resolved.is_file():
                            required.add(resource)
                        elif resolved.is_dir():
                            for asset in resolved.rglob("*"):
                                if asset.is_file() and asset.suffix != ".md" and "__pycache__" not in asset.parts:
                                    required.add(asset.relative_to(source).as_posix())
                        elif not any(resource == p or p.startswith(resource + "/") for p in known_paths):
                            raise ValueError(f"Literal sandbox harness resource is missing: {relative}: {resource}")
            for relative_resource in list(required):
                resource = safe_path(source, relative_resource)
                if not resource.is_file():
                    raise ValueError(f"Required resource does not exist: {relative_resource}")
                if resource.suffix == ".py" and resource != path:
                    pending.append(resource)
        inventories[uid] = {"python_files": sorted(visited), "required_files": sorted(required),
                            "external_imports": sorted(external), "contracts": contracts}
    return inventories


def repair_runtime_dependencies(catalog: dict[str, Any], selected: set[str]) -> tuple[dict[str, Any], set[str], dict[str, Any]]:
    units = validate_catalog(catalog)
    repaired = copy.deepcopy(catalog)
    target_units = {u["unit_id"]: u for u in repaired["units"]}
    inventory = _runtime_inventory(catalog)
    file_units: dict[str, set[str]] = {}
    for uid, unit in units.items():
        if unit.get("path"):
            file_units.setdefault(unit["path"], set()).add(uid)
    additions = []
    for uid, item in inventory.items():
        target_units[uid]["required_files"] = item["required_files"]
        dependencies = set(target_units[uid]["depends_on"])
        for relative in set(item["required_files"]) | set(item["python_files"]):
            for dep in file_units.get(relative, set()):
                if units[dep]["kind"] == "skill_asset" and dep != uid:
                    if dep not in dependencies:
                        additions.append({"from_unit": uid, "required_unit": dep, "reason": "runtime_resource_or_import"})
                    dependencies.add(dep)
        target_units[uid]["depends_on"] = sorted(dependencies)
    for uid, unit in units.items():
        if unit["kind"] not in TEXT_KINDS:
            continue
        dependencies = set(target_units[uid]["depends_on"])
        for target, runtime in units.items():
            if runtime["kind"] in ("tool", "middleware") and re.search(r"(?<![\w])" + re.escape(runtime["component"]) + r"(?![\w])", unit["text"]):
                dependencies.add(target)
                additions.append({"from_unit": uid, "required_unit": target, "reason": "explicit_runtime_interface_reference"})
        target_units[uid]["depends_on"] = sorted(dependencies)
    chosen = dependency_closure(target_units, selected)
    unresolved = []
    for uid in sorted(chosen):
        for relative in target_units[uid].get("required_files", []):
            text_units = {dep for dep in file_units.get(relative, set()) if units[dep]["kind"] in TEXT_KINDS}
            if text_units and not text_units & chosen:
                unresolved.append({"from_unit": uid, "path": relative,
                                   "reason": "Required document has no retained content; needs minimal evidence-backed completion, not wholesale restoration"})
    return repaired, chosen, {"runtime_dependency_edges": additions, "restored_runtime_documents": [],
                              "unresolved_runtime_documents": unresolved, "runtime_inventory": inventory}


def semantic_tool() -> dict[str, Any]:
    def obj(properties):
        return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}
    string = {"type": "string", "minLength": 1}
    edge = obj({"from_unit": string, "required_unit": string, "quote": string, "reason": string})
    section = obj({"heading": {"type": "string"}, "unit_ids": {"type": "array", "items": string, "minItems": 1}})
    return {"type": "function", "function": {"name": "submit_harness_document_plan",
            "description": "Validate one retained document and propose evidence-backed prerequisite units, without writing code or new rules.",
            "parameters": obj({"coherent": {"type": "boolean"}, "reason": string,
                               "dependencies": {"type": "array", "items": edge},
                               "sections": {"type": "array", "items": section}})}}


def validate_plan(plan: Any, document: str, units: dict[str, dict[str, Any]], selected: set[str]) -> dict[str, Any]:
    if not isinstance(plan, dict) or set(plan) != {"coherent", "reason", "dependencies", "sections"}:
        raise ValueError("Document plan has invalid fields")
    if type(plan["coherent"]) is not bool or not isinstance(plan["reason"], str) or not plan["reason"].strip():
        raise ValueError("Plan needs a coherence judgment and reason")
    if not isinstance(plan["dependencies"], list) or not isinstance(plan["sections"], list):
        raise ValueError("Plan dependencies and sections must be lists")
    local = {uid for uid in selected if units[uid].get("path") == document and units[uid]["kind"] in TEXT_KINDS}
    runtime_roots = {uid for uid in selected if document in units[uid].get("required_files", [])}
    if not local and not runtime_roots:
        raise ValueError("Cannot finalize an unneeded empty document")
    if plan["coherent"]:
        if not local or plan["dependencies"] or plan["sections"]:
            raise ValueError("Already coherent means keep the current document unchanged: dependencies=[] and sections=[]")
        return plan
    allowed = set(local)
    pairs = set()
    for edge in plan["dependencies"]:
        if not isinstance(edge, dict) or set(edge) != {"from_unit", "required_unit", "quote", "reason"}:
            raise ValueError("Malformed semantic dependency")
        source, target = edge["from_unit"], edge["required_unit"]
        if source not in (local | runtime_roots) or target not in units or target in selected or source == target or (source, target) in pairs:
            raise ValueError("A completion must address a missing prerequisite of a retained document unit or its actual runtime reader")
        if source in runtime_roots and source not in local and (units[target].get("path") != document or units[target]["kind"] not in TEXT_KINDS):
            raise ValueError("Runtime-reader completion may restore only necessary entries of its required document")
        if not isinstance(edge["quote"], str) or not edge["quote"].strip() or edge["quote"] not in units[source]["text"]:
            raise ValueError(f"Dependency quote must occur in the retained source unit: from_unit={source}, "
                             f"required_unit={target}, rejected_quote={str(edge['quote'])[:240]!r}")
        if not isinstance(edge["reason"], str) or not edge["reason"].strip():
            raise ValueError("Dependency needs a reason")
        pairs.add((source, target))
        if units[target].get("path") == document and units[target]["kind"] in TEXT_KINDS:
            allowed.add(target)
    ordered = []
    for section in plan["sections"]:
        if not isinstance(section, dict) or set(section) != {"heading", "unit_ids"}:
            raise ValueError("Malformed document section")
        heading = section["heading"]
        original_titles = {h.lstrip("#").strip() for uid in allowed for h in units[uid].get("headings", [])}
        if not isinstance(heading, str) or heading not in (original_titles | {""}):
            raise ValueError("Use an existing source heading or empty heading; no new headings allowed")
        ids = section["unit_ids"]
        if not isinstance(ids, list) or not ids or any(uid not in allowed for uid in ids):
            raise ValueError("Section references unretained or invented content")
        ordered.extend(ids)
    if len(ordered) != len(set(ordered)) or set(ordered) != allowed:
        raise ValueError("Document must include every retained/prerequisite unit exactly once")
    positions = {uid: index for index, uid in enumerate(ordered)}
    precedence = pairs | {(uid, dep) for uid in allowed for dep in units[uid].get("depends_on", []) if dep in allowed}
    if any(target in positions and source in positions and positions[target] >= positions[source] for source, target in precedence):
        raise ValueError("A document prerequisite must precede the unit relying on it")
    original_order = sorted(local, key=lambda uid: units[uid]["start_line"])
    if not plan["dependencies"] and ordered == original_order:
        raise ValueError("Teacher cannot resolve document coherence; unchanged plan is not a repair")
    return plan


def plan_retry_feedback(plan: Any, units: dict[str, dict[str, Any]], error: Exception) -> str:
    sources = {}
    dependencies = plan.get("dependencies", []) if isinstance(plan, dict) else []
    for edge in dependencies if isinstance(dependencies, list) else []:
        if not isinstance(edge, dict):
            continue
        uid = edge.get("from_unit")
        if isinstance(uid, str) and uid in units:
            sources[uid] = {"unit_id": uid, "source_path": units[uid].get("path"),
                            "exact_source_text": units[uid]["text"]}
    data = {"validation_error": str(error), "rejected_plan": plan, "dependency_sources": list(sources.values())}
    return (
        "Your previous document plan was NOT accepted. Correct this SAME document plan; no change has been applied. "
        "The rejected plan and exact from_unit source texts follow. quote must be a literal substring of the "
        "specified from_unit's exact_source_text, NOT its heading, another unit's text, current_document as a whole, "
        "or your explanatory reason. Preserve punctuation, capitalization, and whitespace. "
        "Do not paraphrase or mechanically change the source unit to justify an unrelated restoration. "
        "If no actual missing prerequisite is supported, withdraw that dependency. "
        "Already-coherent content must use coherent=true, dependencies=[], sections=[]; do not claim coherence "
        "only to bypass a real unresolved defect. Keep the original minimal-completion limits. "
        "Submit the complete corrected plan.\n" + json.dumps(data, ensure_ascii=False)
    )


def render_plan(prefix: str, plan: dict[str, Any], units: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:

    text = prefix.rstrip()
    provenance = []
    current_headings = []
    previous_list_item = False
    for section in plan["sections"]:
        for uid in section["unit_ids"]:
            unit = units[uid]
            headings = unit.get("headings", [])
            same_headings = current_headings == headings
            common = 0
            while common < min(len(current_headings), len(headings)) and current_headings[common] == headings[common]:
                common += 1
            for heading in headings[common:]:
                text += ("\n\n" if text else "") + heading
            current_headings = headings
            list_item = bool(re.match(r"^([-+*]|\d+[.)])\s+", unit["text"]))
            separator = "\n" if same_headings and previous_list_item and list_item else "\n\n"
            text += (separator if text else "") + unit["text"].rstrip()
            previous_list_item = list_item
            provenance.append({"unit_id": uid, "source_path": unit["path"],
                               "start_line": unit["start_line"], "end_line": unit["end_line"],
                               "source_text_sha256": digest(unit["text"])})
    return text.rstrip() + "\n", provenance


def _validate_runtime(catalog: dict[str, Any], selected: set[str], bank: Path, inventory: dict[str, Any]) -> dict[str, Any]:
    source = Path(catalog["source_bank"])
    units = {u["unit_id"]: u for u in catalog["units"]}
    manifest = json.loads((bank / "manifest.json").read_text())
    tree = ast.parse((bank / "registry.py").read_text())
    maps = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in ("TOOL_FACTORIES", "MIDDLEWARE_FACTORIES"):
                    maps[target.id] = ast.literal_eval(node.value)
    runtime_files, resource_files, external, contracts = set(), set(), set(), []
    for section, registry in (("tools", "TOOL_FACTORIES"), ("middlewares", "MIDDLEWARE_FACTORIES")):
        expected = {units[uid]["component"] for uid in selected if units[uid]["kind"] == section[:-1]}
        if set(manifest.get(section, [])) != expected or set(maps.get(registry, {})) != expected:
            raise ValueError("Manifest and isolated runtime registry do not match retained units")
        for name, factory in maps.get(registry, {}).items():
            module, function = factory.split(":", 1)
            if not module.startswith("fahr_capability_"):
                raise ValueError("Final runtime factory does not use the isolated bank")
            path = _module_file(bank, module.split(".", 1)[1])
            if path is None:
                raise ValueError("Missing final runtime module")
            if function not in {n.name for n in ast.walk(ast.parse(path.read_text())) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}:
                raise ValueError(f"Missing runtime factory function: {factory}")
    for uid in selected:
        item = inventory.get(uid)
        if not item:
            continue
        runtime_files.update(item["python_files"])
        resource_files.update(item["required_files"])
        external.update(item["external_imports"])
        contracts.extend(item["contracts"])
    for path in bank.rglob("*"):
        if path.is_symlink():
            raise ValueError("Final bank contains a symlink")
        if path.is_file() and path.suffix == ".py" and path.name != "registry.py" and "__pycache__" not in path.parts:
            runtime_files.add(path.relative_to(bank).as_posix())
    checks = []
    for relative in sorted(runtime_files | resource_files):
        original, deployed = safe_path(source, relative), safe_path(bank, relative)
        if not original.is_file() or not deployed.is_file():
            raise ValueError(f"Final runtime/resource file missing: {relative}")
        if relative not in catalog["files"] and original.read_bytes() != deployed.read_bytes():
            raise ValueError(f"Runtime code/resource was rewritten: {relative}")
        if relative in catalog["files"] and not deployed.read_text().strip():
            raise ValueError(f"Required runtime document is empty: {relative}")
        if relative.startswith("skills/") and relative.split("/")[1] not in manifest["skills"]:
            raise ValueError(f"Required skill asset is not reachable by sandbox upload: {relative}")
        checks.append({"path": relative, "sha256": digest(deployed.read_bytes()),
                       "check": "authorized_document_edit" if relative in catalog["files"] else "source_bytes_unchanged"})
    for skill in manifest.get("skills", []):
        path = bank / "skills" / skill / "SKILL.md"
        prefix, _ = markdown_blocks(path.read_text())
        if prefix != catalog["files"][f"skills/{skill}/SKILL.md"]["prefix"]:
            raise ValueError("Skill front matter changed")
    return {"status": "static_checks_passed", "files": checks, "runtime_contracts": contracts,
            "external_imports": sorted(external), "runtime_execution_verified": False,
            "environment_requirements": {
                "uspto": ["sandbox python3", "RDKit or permitted pip installation", "shell timeout", "writable /app and /tmp"],
                "appworld": ["AppWorld apis in sandbox", "world:8000 service", "persistent appworld exec session"],
                "spreadsheetbench": ["sandbox python3 and openpyxl", "benchmark spreadsheet environment"],
            }[catalog["domain"]],
            "boundary": "No factory/module imported or executed; external packages/services must be checked on the experiment machine."}


def _document_state(catalog, document, units, chosen):
    local = sorted((uid for uid in chosen if units[uid].get("path") == document and units[uid]["kind"] in TEXT_KINDS),
                   key=lambda uid: units[uid]["start_line"])
    all_local = {uid for uid, u in units.items() if u.get("path") == document and u["kind"] in TEXT_KINDS}
    if not local:
        text = ""
    elif set(local) == all_local:
        text = safe_path(Path(catalog["source_bank"]), document).read_text()
    else:
        text = render_markdown(catalog["files"][document]["prefix"], [units[uid] for uid in local])
    return {"text": text, "unit_ids": local, "coherent": False, "reason": "Not yet checked"}


def _completion_budget(units, original, chosen, max_added_units, max_added_text_chars):
    added = sorted(uid for uid in chosen - original if units[uid]["kind"] in TEXT_KINDS)
    size = sum(len(units[uid]["text"]) for uid in added)
    if len(added) > max_added_units or size > max_added_text_chars:
        raise ValueError(f"Minimal completion budget exceeded: added text units={len(added)}/{max_added_units}, "
                         f"characters={size}/{max_added_text_chars}. Stop rather than silently restore content; inspect dependencies.")
    return {"added_text_unit_ids": added, "added_text_characters": size,
            "max_added_units": max_added_units, "max_added_text_chars": max_added_text_chars}


def finalize_harness(catalog: dict[str, Any], report: dict[str, Any], output: Path, *,
                     provider: str, model: str, reasoning: str, resume: bool = False,
                     max_rounds: int = 3, max_retries: int = 2, max_input_chars: int = 160000,
                     max_added_units: int = 3, max_added_text_chars: int = 1024,
                     planner: Callable[[dict[str, Any]], dict[str, Any]] | None = None) -> dict[str, Any]:
    original_units = validate_catalog(catalog)
    if report.get("catalog_sha256") != digest(catalog):
        raise ValueError("Selection report does not match the original capability catalog")
    if max_rounds < 1 or max_retries < 0 or max_input_chars < 1 or max_added_units < 0 or max_added_text_chars < 0:
        raise ValueError("Invalid finalization budgets")
    selected = set(report["deployed_unit_ids"])
    if not selected <= original_units.keys():
        raise ValueError("Selection report has unknown units")
    output = output.resolve()
    source = Path(catalog["source_bank"]).resolve()
    if output.is_relative_to(source) or source.is_relative_to(output):
        raise ValueError("Finalization output must not overlap source bank")
    prompt = PROMPT_PATH.read_text()
    header = {"version": FINALIZE_VERSION, "original_catalog_sha256": digest(catalog),
              "selection_report_sha256": digest(report), "prompt_sha256": digest(prompt),
              "teacher_provider": provider, "teacher_model": model, "reasoning": reasoning,
              "max_rounds": max_rounds, "max_retries": max_retries, "max_input_chars": max_input_chars,
              "max_added_units": max_added_units, "max_added_text_chars": max_added_text_chars,
              "keep_coherent_documents_unchanged": True, "whole_document_auto_restore": False}
    if output.exists():
        if not resume or not (output / "inputs.json").is_file() or json.loads((output / "inputs.json").read_text()) != header:
            raise ValueError("Existing finalization output: resume requires identical inputs/options")
        if (output / "finalization_report.json").exists():
            prior = json.loads((output / "finalization_report.json").read_text())
            if bank_digest(output / "deploy_bank") != prior["final_bank_sha256"]:
                raise ValueError("Previously finalized bank was modified")
            return prior
        if (output / "deploy_bank").exists():
            raise ValueError("Incomplete final bank exists; keep it for diagnosis and use a new finalization output")
    else:
        output.mkdir(parents=True)
        write_json_new(output / "inputs.json", header)
    repaired, chosen, runtime_audit = repair_runtime_dependencies(catalog, selected)
    units = {u["unit_id"]: u for u in repaired["units"]}
    semantic_edges, plans, calls = [], {}, 0
    document_states = {}
    teacher = None
    completed = False
    _completion_budget(units, selected, chosen, max_added_units, max_added_text_chars)
    for round_index in range(max_rounds):
        changed = False
        required_docs = {p for uid in chosen for p in units[uid].get("required_files", []) if p in repaired["files"]}
        documents = sorted({units[uid]["path"] for uid in chosen if units[uid]["kind"] in TEXT_KINDS} | required_docs)
        for document in documents:
            retained = sorted((uid for uid in chosen if units[uid].get("path") == document and units[uid]["kind"] in TEXT_KINDS),
                              key=lambda uid: units[uid]["start_line"])
            state = document_states.get(document)
            if state is None or set(state["unit_ids"]) != set(retained):
                state = _document_state(repaired, document, units, chosen)
                document_states[document] = state
            elif state["coherent"]:
                continue
            payload = {"document": document, "retained_unit_ids": state["unit_ids"], "current_document": state["text"],
                       "required_by_unit_ids": sorted(uid for uid in chosen if document in units[uid].get("required_files", [])),
                       "completion_budget": _completion_budget(units, selected, chosen, max_added_units, max_added_text_chars),
                       "available_units": [{"unit_id": uid, "kind": u["kind"], "path": u.get("path"),
                                             "headings": u.get("headings", []), "text": u["text"],
                                             "depends_on": u["depends_on"]} for uid, u in units.items()],
                       "deployed_unit_ids": sorted(chosen), "runtime_contracts": {
                           uid: runtime_audit["runtime_inventory"][uid]["contracts"]
                           for uid in chosen if uid in runtime_audit["runtime_inventory"]}}
            cache = output / "plans" / (digest([header, payload]) + ".json")
            if len(prompt) + len(json.dumps(payload, ensure_ascii=False)) > max_input_chars:
                raise ValueError(f"Document input exceeds explicit budget: {document}; no silent truncation")
            print(f"Finalize round {round_index + 1}/{max_rounds}: {document}, retained units={len(retained)}", flush=True)
            if cache.is_file():
                cached = json.loads(cache.read_text())
                if cached.get("input_sha256") != digest(payload):
                    raise ValueError("Stale semantic plan cache")
                plan = validate_plan(cached["plan"], document, units, chosen)
                print(f"Reused validated plan: {document}; no teacher call", flush=True)
            else:
                records = []
                plan = None
                if planner is None and teacher is None:
                    from fahr.teacher_models import build_teacher_model
                    teacher = build_teacher_model(provider=provider, model=model, reasoning_effort=reasoning)
                    teacher = teacher.bind_tools([semantic_tool()], tool_choice="submit_harness_document_plan")
                messages = [{"role": "system", "content": prompt},
                            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
                for attempt in range(max_retries + 1):
                    submission, usage = None, None
                    print(f"Document plan request: {document}, attempt {attempt + 1}/{max_retries + 1}", flush=True)
                    try:
                        if planner is not None:
                            submission, usage = planner(payload), None
                        else:
                            response = teacher.invoke(messages)
                            calls += 1
                            if len(response.tool_calls) != 1 or response.tool_calls[0]["name"] != "submit_harness_document_plan":
                                raise ValueError("Teacher must submit exactly one document plan")
                            submission, usage = response.tool_calls[0]["args"], response.usage_metadata
                        plan = validate_plan(submission, document, units, chosen)
                        records.append({"attempt": attempt, "usage": usage})
                        break
                    except (ValueError, KeyError, TypeError) as error:
                        failed = {"document": document, "input_sha256": digest(payload), "attempt": attempt,
                                  "error": str(error), "rejected_plan": submission, "usage": usage}
                        records.append(failed)
                        write_json_new(output / "failed_plans" / (uuid.uuid4().hex + ".json"), failed)
                        print(f"Plan rejected: {document}: {error}", flush=True)
                        if attempt == max_retries:
                            raise ValueError(f"Invalid semantic plan for {document}: {error}. "
                                             f"Rejected plans saved in {output / 'failed_plans'}; resume reuses completed documents.") from error
                        correction = plan_retry_feedback(submission, units, error)
                        retry_messages = messages[:2] + [{"role": "user", "content": correction}]
                        if sum(len(m["content"]) for m in retry_messages) > max_input_chars:
                            raise ValueError("Corrective plan feedback exceeds max-input-chars; no silent truncation or validation bypass") from error
                        messages = retry_messages
                write_json_new(cache, {"input_sha256": digest(payload), "plan": plan, "requests": records})
            plans[document] = plan
            if plan["coherent"]:
                state.update(coherent=True, reason=plan["reason"])
                continue
            repaired_text, provenance = render_plan(repaired["files"][document]["prefix"], plan, units)
            if repaired_text == state["text"]:
                raise ValueError("Incoherent plan did not change the document; minimal repair is unresolved")
            original_size = len(safe_path(source, document).read_bytes())
            if len(repaired_text.encode()) > original_size:
                raise ValueError(f"Repair would make {document} larger than its full original; no final bank published")
            state.update(text=repaired_text, unit_ids=[u["unit_id"] for u in provenance],
                         coherent=False, reason=plan["reason"])
            changed = True
            for edge in plan["dependencies"]:
                uid = edge["from_unit"]
                dependencies = set(units[uid]["depends_on"])
                dependencies.add(edge["required_unit"])
                units[uid]["depends_on"] = sorted(dependencies)
                if edge not in semantic_edges:
                    semantic_edges.append(edge)
            expanded = dependency_closure(units, chosen)
            if expanded != chosen:
                repaired, expanded, refreshed_audit = repair_runtime_dependencies(repaired, expanded)
                units = {u["unit_id"]: u for u in repaired["units"]}
                runtime_audit["runtime_dependency_edges"].extend(refreshed_audit["runtime_dependency_edges"])
                runtime_audit["restored_runtime_documents"].extend(refreshed_audit["restored_runtime_documents"])
                runtime_audit["unresolved_runtime_documents"] = refreshed_audit["unresolved_runtime_documents"]
            _completion_budget(units, selected, expanded, max_added_units, max_added_text_chars)
            if expanded != chosen:
                chosen = expanded
                changed = True
        if not changed:
            if any(not plan["coherent"] for plan in plans.values()):
                raise ValueError("Semantic review remains unresolved; no final bank accepted")
            completed = True
            break
    if not completed:
        raise ValueError("Semantic dependency closure did not converge within max-rounds; cached plans retained for resuming")
    final_bank = output / "deploy_bank"
    document_provenance = {}
    with tempfile.TemporaryDirectory(prefix=".finalize-stage-", dir=output) as temporary:
        staged_bank = Path(temporary) / "deploy_bank"
        deploy_catalog(repaired, chosen, staged_bank, audit={"stage": FINALIZE_VERSION, "original_catalog_sha256": digest(catalog)})
        for document, state in document_states.items():
            expected = {uid for uid in chosen if units[uid].get("path") == document and units[uid]["kind"] in TEXT_KINDS}
            if not state["coherent"] or set(state["unit_ids"]) != expected:
                raise ValueError("Final document was not checked after its retained set changed")
            text = state["text"]
            initial_text = _document_state(catalog, document, original_units, selected)["text"]
            original_text = safe_path(source, document).read_text()
            if len(text.encode()) > len(original_text.encode()):
                raise ValueError(f"Final document exceeds full original size: {document}")
            path = safe_path(staged_bank, document)
            if path.read_text() != text:
                path.write_text(text)
            provenance = [{"unit_id": uid, "source_path": units[uid]["path"],
                           "start_line": units[uid]["start_line"], "end_line": units[uid]["end_line"],
                           "source_text_sha256": digest(units[uid]["text"])} for uid in state["unit_ids"]]
            document_provenance[document] = {"sha256": digest(text.encode()), "units": provenance,
                                            "coherence_reason": state["reason"], "changed": text != initial_text,
                                            "raw_bytes": len(initial_text.encode()), "final_bytes": len(text.encode()),
                                            "full_original_bytes": len(original_text.encode()),
                                            "added_unit_ids": sorted(expected - selected)}
        _isolated_registry(staged_bank, units, chosen)
        acceptance = _validate_runtime(repaired, chosen, staged_bank, runtime_audit["runtime_inventory"])
        if final_bank.exists():
            raise FileExistsError("Final bank already exists; no output overwritten")
        os.rename(staged_bank, final_bank)
    result = {**header, "status": "finalized", "original_retained_unit_ids": sorted(selected),
              "final_retained_unit_ids": sorted(chosen), "completion_added_unit_ids": sorted(chosen - selected),
              "semantic_dependency_edges": semantic_edges, "runtime_repair": runtime_audit,
              "completion_budget": _completion_budget(units, selected, chosen, max_added_units, max_added_text_chars),
              "document_provenance": document_provenance, "acceptance": acceptance,
              "teacher_calls_this_invocation": calls, "final_bank": str(final_bank),
              "final_bank_sha256": bank_digest(final_bank),
              "semantic_scope": "Teacher-reviewed prerequisite completeness and order; no generated factual prose or code. Not a proof of task performance."}
    write_json_new(output / "final_catalog.json", repaired)
    write_json_new(output / "finalization_report.json", result)
    return result
