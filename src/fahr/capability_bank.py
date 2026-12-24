from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

VERSION = "posthoc-capabilities-v1"


def digest(value: Any) -> str:
    if isinstance(value, bytes):
        data = value
    else:
        data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def bank_digest(bank: Path) -> str:
    result = hashlib.sha256()
    files = sorted(p for p in bank.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    for path in files:
        result.update(path.relative_to(bank).as_posix().encode())
        result.update(b"\0")
        result.update(path.read_bytes())
        result.update(b"\0")
    return "sha256:" + result.hexdigest()


def safe_path(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if Path(relative).is_absolute() or not path.is_relative_to(root.resolve()):
        raise ValueError(f"Path escapes source bank: {relative}")
    return path


def write_json_new(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def markdown_blocks(text: str) -> tuple[str, list[dict[str, Any]]]:

    lines = text.splitlines(keepends=True)
    index = 0
    prefix = ""
    if lines and lines[0].strip() == "---":
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
        if end is None:
            raise ValueError("Unclosed Markdown front matter")
        index = end + 1
        prefix = "".join(lines[:index])
    headings: list[tuple[int, str]] = []
    blocks = []
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        heading = re.match(r"^(#{1,6})\s+", line)
        if heading:
            level = len(heading.group(1))
            headings = [h for h in headings if h[0] < level]
            headings.append((level, line.rstrip()))
            index += 1
            continue
        start = index
        fence = re.match(r"^\s*(`{3,}|~{3,})", line)
        if fence:
            token = fence.group(1)
            index += 1
            while index < len(lines) and not re.match(r"^\s*" + re.escape(token[0]) + "{" + str(len(token)) + r",}\s*$", lines[index]):
                index += 1
            if index == len(lines):
                raise ValueError(f"Unclosed code fence at line {start + 1}")
            index += 1
        else:
            bullet = re.match(r"^([-+*]|\d+[.)])\s+", line)
            index += 1
            while index < len(lines):
                following = lines[index]
                if not following.strip() or re.match(r"^#{1,6}\s+|^\s*(`{3,}|~{3,})", following):
                    break
                if bullet and re.match(r"^([-+*]|\d+[.)])\s+", following):
                    break
                if not bullet and re.match(r"^([-+*]|\d+[.)])\s+", following):
                    break
                index += 1
        blocks.append({"start_line": start + 1, "end_line": index,
                       "headings": [h[1] for h in headings], "text": "".join(lines[start:index])})
    return prefix, blocks


def _registry(bank: Path) -> dict[str, dict[str, str]]:
    tree = ast.parse((bank / "registry.py").read_text())
    result = {}

    def factory_value(node):
        if isinstance(node, ast.Dict):
            return {ast.literal_eval(key): factory_value(value) for key, value in zip(node.keys, node.values)}
        if isinstance(node, ast.JoinedStr):
            pieces = []
            for value in node.values:
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    pieces.append(value.value)
                elif (isinstance(value, ast.FormattedValue) and isinstance(value.value, ast.Name)
                      and value.value.id == "PACKAGE" and value.format_spec is None and value.conversion == -1):
                    pieces.append("__bank__")
                else:
                    raise ValueError("Unsupported dynamic registry expression")
            return "".join(pieces)
        return ast.literal_eval(node)

    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in ("TOOL_FACTORIES", "MIDDLEWARE_FACTORIES"):
                    result[target.id] = factory_value(node.value)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id in ("TOOL_FACTORIES", "MIDDLEWARE_FACTORIES"):
                result[node.target.id] = factory_value(node.value)
    return result


def create_catalog(bank: Path, domain: str, repo_root: Path) -> dict[str, Any]:
    bank = bank.resolve()
    manifest = json.loads((bank / "manifest.json").read_text())
    units: list[dict[str, Any]] = []
    files = {}
    registry = _registry(bank)
    for skill in manifest.get("skills", []):
        skill_dir = safe_path(bank, f"skills/{skill}")
        if not (skill_dir / "SKILL.md").is_file():
            raise ValueError(f"Missing SKILL.md for {skill}")
        for path in sorted(skill_dir.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            relative = path.relative_to(bank).as_posix()
            if path.suffix.lower() == ".md":
                prefix, blocks = markdown_blocks(path.read_text())
                files[relative] = {"sha256": digest(path.read_bytes()), "prefix": prefix}
                for block in blocks:
                    unit_id = "skill:" + skill + ":" + digest([relative, block["start_line"], block["text"]])[:16]
                    units.append({"unit_id": unit_id, "kind": "skill_rule", "component": skill,
                                  "path": relative, "depends_on": [], **block})
            else:
                units.append({"unit_id": "asset:" + relative, "kind": "skill_asset", "component": skill,
                              "path": relative, "sha256": digest(path.read_bytes()), "depends_on": [],
                              "text": f"Opaque supporting asset {relative}; kept or removed as a whole."})
    if (bank / "memory.md").is_file():
        path = bank / "memory.md"
        prefix, blocks = markdown_blocks(path.read_text())
        files["memory.md"] = {"sha256": digest(path.read_bytes()), "prefix": prefix}
        for block in blocks:
            units.append({"unit_id": "memory:" + digest([block["start_line"], block["text"]])[:16],
                          "kind": "memory_entry", "component": "memory", "path": "memory.md",
                          "depends_on": [], **block})
    for section, registry_name in (("tools", "TOOL_FACTORIES"), ("middlewares", "MIDDLEWARE_FACTORIES")):
        for name in manifest.get(section, []):
            factory = registry.get(registry_name, {}).get(name)
            if not isinstance(factory, str) or ":" not in factory:
                raise ValueError(f"Cannot statically resolve factory for {section}/{name}")
            module, function = factory.split(":", 1)
            module_path = bank / module.removeprefix("__bank__.").replace(".", "/") if module.startswith("__bank__.") else repo_root / module.replace(".", "/")
            module_file = module_path.with_suffix(".py")
            if not module_file.is_file():
                module_file = module_path / "__init__.py"
            if not module_file.is_file() or not module_file.resolve().is_relative_to(bank):
                raise ValueError(f"Runtime factory must reside in the source bank for isolated deployment: {factory}")
            source = module_file.read_text()
            module_parts = list(module_file.relative_to(bank).with_suffix("").parts)
            if module_parts[-1] == "__init__":
                module_parts.pop()
            module_relative = ".".join(module_parts)
            required_files = [relative for relative in files if relative in source
                              or (relative == "memory.md" and "memory.md" in source)]
            units.append({"unit_id": f"{section}:{name}", "kind": section[:-1], "component": name,
                          "factory": factory, "module_relative": module_relative,
                          "depends_on": [], "required_files": required_files,
                          "text": f"Opaque runtime interface {name}, factory {function}.\n{source[:6000]}"})
    for unit in units:
        dependencies = set()
        runtime = unit["kind"] in ("tool", "middleware")
        for other in units:
            if other["unit_id"] == unit["unit_id"]:
                continue
            path = other.get("path", "")
            if path and other["kind"] == "skill_asset" and (
                    Path(path).name in unit["text"] or (runtime and other["component"] in unit["text"])):
                dependencies.add(other["unit_id"])
            if (not runtime and path and other["kind"] == "skill_rule" and Path(path).name != "SKILL.md"
                    and Path(path).name in unit["text"]):
                dependencies.add(other["unit_id"])
            if (unit["kind"] == "memory_entry" and not manifest.get("memory")
                    and other["kind"] in ("tool", "middleware") and "memory.md" in other.get("required_files", [])):
                dependencies.add(other["unit_id"])
        unit["depends_on"] = sorted(dependencies)
    catalog = {"version": VERSION, "domain": domain, "source_bank": str(bank),
               "source_bank_sha256": bank_digest(bank), "manifest": manifest, "files": files, "units": units}
    validate_catalog(catalog)
    return catalog


def validate_catalog(catalog: dict[str, Any]) -> dict[str, dict[str, Any]]:
    if catalog.get("version") != VERSION or catalog.get("domain") not in ("uspto", "appworld", "spreadsheetbench"):
        raise ValueError("Invalid capability catalog version/domain")
    bank = Path(catalog["source_bank"]).resolve()
    if bank_digest(bank) != catalog["source_bank_sha256"]:
        raise ValueError("Source bank changed since catalog creation; create a new experiment")
    if json.loads((bank / "manifest.json").read_text()) != catalog["manifest"]:
        raise ValueError("Catalog manifest differs from source")
    units = {unit["unit_id"]: unit for unit in catalog["units"]}
    if len(units) != len(catalog["units"]) or not units:
        raise ValueError("Catalog units must be nonempty and have unique IDs")
    ranges: dict[str, list[tuple[int, int]]] = {}
    expected_kinds = {"skill_rule", "skill_asset", "memory_entry", "tool", "middleware"}
    for unit in units.values():
        if unit["kind"] not in expected_kinds:
            raise ValueError("Unknown capability kind")
        if not isinstance(unit.get("depends_on"), list) or any(dep not in units for dep in unit["depends_on"]):
            raise ValueError(f"Unknown dependency for {unit['unit_id']}")
        if unit["kind"] in ("skill_rule", "memory_entry"):
            path = safe_path(bank, unit["path"])
            lines = path.read_text().splitlines(keepends=True)
            a, b = unit["start_line"], unit["end_line"]
            if not 1 <= a <= b <= len(lines) or "".join(lines[a - 1:b]) != unit["text"]:
                raise ValueError(f"Invalid source range/text for {unit['unit_id']}")
            if any(a <= y and b >= x for x, y in ranges.get(unit["path"], [])):
                raise ValueError("Overlapping source units")
            ranges.setdefault(unit["path"], []).append((a, b))
        elif unit["kind"] == "skill_asset":
            if digest(safe_path(bank, unit["path"]).read_bytes()) != unit["sha256"]:
                raise ValueError("Skill asset hash mismatch")
        else:
            section = "tools" if unit["kind"] == "tool" else "middlewares"
            if unit["component"] not in catalog["manifest"].get(section, []):
                raise ValueError("Runtime unit is not enabled in source manifest")
    for relative, metadata in catalog["files"].items():
        path = safe_path(bank, relative)
        if digest(path.read_bytes()) != metadata["sha256"]:
            raise ValueError("Catalog file hash mismatch")
        prefix, blocks = markdown_blocks(path.read_text())
        if prefix != metadata["prefix"]:
            raise ValueError("Front matter was modified")
        expected = {i for b in blocks for i in range(b["start_line"], b["end_line"] + 1)}
        covered = {i for a, b in ranges.get(relative, []) for i in range(a, b + 1)}
        if expected != covered:
            raise ValueError(f"Catalog must cover every source block: {relative}")
    return units


def dependency_closure(units: dict[str, dict[str, Any]], selected: set[str]) -> set[str]:
    if not selected <= units.keys():
        raise ValueError("Selected capability ID is absent from catalog")
    result = set(selected)
    while True:
        expanded = result | {dep for uid in result for dep in units[uid]["depends_on"]}
        if expanded == result:
            return result
        result = expanded


def ablation_selection(units: dict[str, dict[str, Any]], selected: set[str], removed: set[str]) -> set[str]:
    if not removed <= units.keys():
        raise ValueError("Unknown ablation unit")
    selected = dependency_closure(units, selected)
    excluded = set(removed)
    while True:
        expanded = excluded | {uid for uid in selected if set(units[uid]["depends_on"]) & excluded}
        if expanded == excluded:
            return selected - excluded
        excluded = expanded


def render_markdown(prefix: str, units: list[dict[str, Any]]) -> str:
    parts = [prefix.rstrip()] if prefix else []
    current: list[str] = []
    for unit in sorted(units, key=lambda u: u["start_line"]):
        headings = unit["headings"]
        common = 0
        while common < min(len(current), len(headings)) and current[common] == headings[common]:
            common += 1
        parts.extend(headings[common:])
        parts.append(unit["text"].rstrip())
        current = headings
    return "\n\n".join(parts).rstrip() + "\n"


def _isolated_registry(dest: Path, units: dict[str, dict[str, Any]], selected: set[str]) -> None:
    package = "fahr_capability_" + digest([str(dest), sorted(selected), bank_digest(dest)])[:20]
    mappings = {}
    for kind, name in (("tool", "TOOL_FACTORIES"), ("middleware", "MIDDLEWARE_FACTORIES")):
        mappings[name] = {units[uid]["component"]: package + "." + units[uid]["module_relative"] + ":" + units[uid]["factory"].split(":", 1)[1]
                          for uid in selected if units[uid]["kind"] == kind}
    code = (
        "import importlib.util\nimport sys\nfrom pathlib import Path\n"
        "BANK_ROOT = Path(__file__).resolve().parent\n"
        f"PACKAGE = {package!r}\n"
        "if PACKAGE not in sys.modules:\n"
        "    spec = importlib.util.spec_from_file_location(PACKAGE, BANK_ROOT / '__init__.py', submodule_search_locations=[str(BANK_ROOT)])\n"
        "    module = importlib.util.module_from_spec(spec)\n"
        "    sys.modules[PACKAGE] = module\n"
        "    spec.loader.exec_module(module)\n"
        f"TOOL_FACTORIES = {mappings['TOOL_FACTORIES']!r}\n"
        f"MIDDLEWARE_FACTORIES = {mappings['MIDDLEWARE_FACTORIES']!r}\n"
    )
    (dest / "registry.py").write_text(code)


def deploy_catalog(catalog: dict[str, Any], selected: set[str], dest: Path, *, audit: dict[str, Any] | None = None) -> dict[str, Any]:
    units = validate_catalog(catalog)
    source = Path(catalog["source_bank"]).resolve()
    dest = dest.resolve()
    if dest.exists() or dest.is_relative_to(source) or source.is_relative_to(dest):
        raise ValueError("Deployment must be a new directory outside the source bank")
    closure = dependency_closure(units, selected)
    manifest = dict(catalog["manifest"])
    manifest["skills"] = [name for name in manifest.get("skills", [])
                          if any(units[uid]["component"] == name and units[uid]["kind"].startswith("skill_") for uid in closure)]
    manifest["memory"] = bool(catalog["manifest"].get("memory")) and any(
        units[uid]["kind"] == "memory_entry" for uid in closure)
    for section, kind in (("tools", "tool"), ("middlewares", "middleware")):
        manifest[section] = [name for name in manifest.get(section, [])
                             if any(units[uid]["kind"] == kind and units[uid]["component"] == name for uid in closure)]
    shutil.copytree(source, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "retention_audit.json"))
    for skill in catalog["manifest"].get("skills", []):
        if skill not in manifest["skills"]:
            shutil.rmtree(dest / "skills" / skill)
    required_files = {relative for uid in closure for relative in units[uid].get("required_files", [])}
    for relative, metadata in catalog["files"].items():
        path = dest / relative
        if not path.exists():
            continue
        chosen = [units[uid] for uid in closure if units[uid].get("path") == relative and units[uid]["kind"] in ("skill_rule", "memory_entry")]
        if chosen:
            original_units = [u for u in units.values() if u.get("path") == relative and u["kind"] in ("skill_rule", "memory_entry")]
            if len(chosen) != len(original_units):
                path.write_text(render_markdown(metadata["prefix"], chosen))
        elif relative.endswith("/SKILL.md"):
            retained_files = sorted({units[uid].get("path", "") for uid in closure if units[uid]["component"] == path.parent.name})
            index = "\n".join(f"- `{Path(p).name}`" for p in retained_files)
            path.write_text(metadata["prefix"].rstrip() + "\n\nRetained supporting files:\n" + index + "\n")
        elif relative in required_files:
            path.write_text("")
        else:
            path.unlink()
    for unit in units.values():
        if unit["kind"] == "skill_asset" and unit["unit_id"] not in closure:
            path = dest / unit["path"]
            if path.exists():
                path.unlink()
    (dest / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    _isolated_registry(dest, units, closure)
    report = {"version": VERSION, "catalog_sha256": digest(catalog),
              "source_bank_sha256": catalog["source_bank_sha256"], "selected_unit_ids": sorted(selected),
              "dependency_added_unit_ids": sorted(closure - selected), "deployed_unit_ids": sorted(closure),
              "manifest": manifest, "payload_sha256_before_audit": bank_digest(dest),
              "source_text_characters": sum(len(u["text"]) for u in units.values() if u["kind"] in ("skill_rule", "memory_entry")),
              "retained_text_characters": sum(len(units[uid]["text"]) for uid in closure if units[uid]["kind"] in ("skill_rule", "memory_entry")),
              "audit": audit or {}}
    write_json_new(dest / "capability_deployment.json", report)
    return report
