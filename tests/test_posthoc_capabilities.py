from __future__ import annotations

from contextlib import redirect_stdout
import copy
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from fahr.capability_bank import (
    VERSION, ablation_selection, bank_digest, create_catalog, dependency_closure,
    deploy_catalog, digest, markdown_blocks, safe_path, validate_catalog, write_json_new,
)
from fahr.posthoc_retention import (
    annotation_tool, annotate_job, build_posthoc, select_units, validate_labels,
)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.bank = self.root / "harness_bank/fixture"
        (self.bank / "skills/workflow").mkdir(parents=True)
        (self.bank / "middlewares").mkdir()
        (self.bank / "__init__.py").write_text("")
        (self.bank / "middlewares/__init__.py").write_text("")
        (self.bank / "registry.py").write_text(
            "TOOL_FACTORIES = {}\nMIDDLEWARE_FACTORIES = {'bootstrap': 'harness_bank.fixture.middlewares.bootstrap:make_middleware'}\n")
        (self.bank / "middlewares/bootstrap.py").write_text(
            "from pathlib import Path\nROOT=Path(__file__).resolve().parents[1]\n"
            "TEXT=(ROOT/'memory.md').read_text()\nDOC=(ROOT/'skills/workflow/files.md').read_text()\n"
            "ASSET='/opt/fahr/harness/skills/workflow/aw.py'\n"
            "def make_middleware():\n    return TEXT\n")
        (self.bank / "manifest.json").write_text(json.dumps({"skills": ["workflow"], "memory": True,
                                                          "tools": [], "middlewares": ["bootstrap"]}))
        (self.bank / "skills/workflow/SKILL.md").write_text(
            "---\nname: workflow\ndescription: Workflow rules\n---\n\n# Workflow\n\n"
            "## Checks\n\n- Validate before writing.\n- Read back after writing.\n\n"
            "## Helpers\n\nUse aw.py and see files.md.\n\n```python\nprint('safe')\n```\n")
        (self.bank / "skills/workflow/files.md").write_text("# Files\n\n- Keep dates.\n- Preserve unrelated files.\n")
        (self.bank / "skills/workflow/aw.py").write_text("def read():\n    return 1\n")
        (self.bank / "memory.md").write_text("# Memory\n\n- Stable fact A.\n- Stable fact B.\n")
        self.catalog = create_catalog(self.bank, "appworld", self.root)
        self.units = {u["unit_id"]: u for u in self.catalog["units"]}

    def tearDown(self):
        self.temp.cleanup()

    def unit(self, text):
        return next(uid for uid, unit in self.units.items() if text in unit["text"] and unit["kind"] in ("skill_rule", "memory_entry"))

    def test_deterministic_catalog_and_individual_list_entries(self):
        self.assertEqual(self.catalog, create_catalog(self.bank, "appworld", self.root))
        self.assertNotEqual(self.unit("Validate before"), self.unit("Read back after"))
        self.assertNotEqual(self.unit("Stable fact A"), self.unit("Stable fact B"))

    def test_fences_are_not_split(self):
        _, blocks = markdown_blocks("# A\n\n```python\na=1\n\n# code\nb=2\n```\n\n- rule\n  continuation\n- next\n")
        self.assertEqual(len(blocks), 3)
        self.assertIn("# code", blocks[0]["text"])
        self.assertIn("continuation", blocks[1]["text"])
        with self.assertRaises(ValueError):
            markdown_blocks("```python\nx=1\n")

    def test_catalog_drift_missing_ranges_and_dependencies_rejected(self):
        modified = copy.deepcopy(self.catalog)
        modified["units"].pop(0)
        with self.assertRaises(ValueError):
            validate_catalog(modified)
        modified = copy.deepcopy(self.catalog)
        modified["units"][0]["depends_on"] = ["missing"]
        with self.assertRaises(ValueError):
            validate_catalog(modified)
        (self.bank / "memory.md").write_text("changed")
        with self.assertRaises(ValueError):
            validate_catalog(self.catalog)

    def test_paths_cannot_escape_bank(self):
        with self.assertRaises(ValueError):
            safe_path(self.bank, "../outside")
        with self.assertRaises(ValueError):
            safe_path(self.bank, "/tmp/outside")

    def test_real_text_pruning_preserves_frontmatter_and_source(self):
        original = bank_digest(self.bank)
        chosen = {self.unit("Validate before"), self.unit("Stable fact B")}
        dest = self.root / "pruned"
        report = deploy_catalog(self.catalog, chosen, dest)
        skill = (dest / "skills/workflow/SKILL.md").read_text()
        memory = (dest / "memory.md").read_text()
        self.assertTrue(skill.startswith("---\nname: workflow"))
        self.assertIn("## Checks", skill)
        self.assertNotIn("Read back after", skill)
        self.assertIn("Stable fact B", memory)
        self.assertNotIn("Stable fact A", memory)
        self.assertFalse((dest / "skills/workflow/files.md").exists())
        self.assertFalse((dest / "skills/workflow/aw.py").exists())
        self.assertEqual(bank_digest(self.bank), original)
        self.assertEqual(report["manifest"]["middlewares"], [])
        with self.assertRaises(ValueError):
            deploy_catalog(self.catalog, chosen, dest)

    def test_document_link_and_runtime_dependencies(self):
        selected = dependency_closure(self.units, {self.unit("Use aw.py")})
        self.assertIn("asset:skills/workflow/aw.py", selected)
        self.assertIn(self.unit("Keep dates"), selected)
        selected = dependency_closure(self.units, {"middlewares:bootstrap"})
        self.assertIn("asset:skills/workflow/aw.py", selected)
        self.assertNotIn(self.unit("Stable fact A"), selected)

    def test_host_reads_use_pruned_copy_not_original_bank(self):
        dest = self.root / "isolated"
        selected = {"middlewares:bootstrap", self.unit("Stable fact B")}
        deploy_catalog(self.catalog, selected, dest)
        spec = importlib.util.spec_from_file_location("test_deploy_registry", dest / "registry.py")
        registry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(registry)
        module_name, func = registry.MIDDLEWARE_FACTORIES["bootstrap"].split(":")
        module = __import__(module_name, fromlist=[func])
        self.assertTrue(Path(module.__file__).is_relative_to(dest))
        self.assertIn("Stable fact B", getattr(module, func)())
        self.assertNotIn("Stable fact A", getattr(module, func)())
        self.assertEqual(module.DOC, "")

    def test_host_memory_without_manifest_memory_is_catalogued(self):
        manifest = json.loads((self.bank / "manifest.json").read_text())
        manifest["memory"] = False
        (self.bank / "manifest.json").write_text(json.dumps(manifest))
        catalog = create_catalog(self.bank, "appworld", self.root)
        memory_unit = next(u for u in catalog["units"] if "Stable fact B" in u["text"] and u["kind"] == "memory_entry")
        self.assertIn("middlewares:bootstrap", memory_unit["depends_on"])
        dest = self.root / "host-memory"
        report = deploy_catalog(catalog, {memory_unit["unit_id"]}, dest)
        self.assertFalse(report["manifest"]["memory"])
        self.assertIn("bootstrap", report["manifest"]["middlewares"])

    def test_ablation_removes_dependents_and_minimal_clears_assets(self):
        selected = dependency_closure(self.units, {self.unit("Use aw.py")})
        without = ablation_selection(self.units, selected, {"asset:skills/workflow/aw.py"})
        self.assertNotIn(self.unit("Use aw.py"), without)
        self.assertNotIn("asset:skills/workflow/aw.py", without)
        report = deploy_catalog(self.catalog, set(), self.root / "minimal")
        self.assertEqual(report["manifest"], {"skills": [], "memory": False, "tools": [], "middlewares": []})
        self.assertFalse((self.root / "minimal/skills/workflow").exists())

    def test_atomic_create_never_overwrites(self):
        path = self.root / "audit.json"
        write_json_new(path, {"a": 1})
        with self.assertRaises(FileExistsError):
            write_json_new(path, {"a": 2})
        self.assertEqual(json.loads(path.read_text()), {"a": 1})


class AnnotationTests(unittest.TestCase):
    def setUp(self):
        self.units = {"rule:a": {"unit_id": "rule:a", "depends_on": []},
                      "rule:b": {"unit_id": "rule:b", "depends_on": []}}
        self.events = [{"review_decision": "PASS", "accepted_text": "call helper with TABLE",
                        "context_text": "rule was shown", "original_text": "call helper with TABLE",
                        "accepted_fields": {"reasoning": "use helper", "content": "", "command": "helper(TABLE)"}}]

    def label(self, uid, placement="RETAIN", confidence=0.9, spans=None):
        return {"unit_id": uid, "placement": placement, "confidence": confidence, "reason": "observed invocation",
                "evidence": [] if placement == "NOT_OBSERVED" else [{"event_index": 0, "source": "accepted", "quote": "helper"}],
                "masked_spans": spans or []}

    def test_pass_can_be_annotated_and_masked(self):
        labels = [self.label("rule:a", spans=[{"event_index": 0, "field": "command", "text": "TABLE"}]),
                  self.label("rule:b", "NOT_OBSERVED")]
        self.assertEqual(validate_labels(labels, self.units, self.events), labels)

    def test_missing_unknown_or_invented_evidence_rejected(self):
        with self.assertRaises(ValueError):
            validate_labels([self.label("rule:a")], self.units, self.events)
        labels = [self.label("rule:a"), self.label("rule:b")]
        labels[0]["evidence"][0]["quote"] = "not in trajectory"
        with self.assertRaises(ValueError):
            validate_labels(labels, self.units, self.events)
        labels[0] = self.label("unknown")
        with self.assertRaises(ValueError):
            validate_labels(labels, self.units, self.events)

    def test_spans_are_exact_nonoverlapping_and_retain_only(self):
        span = {"event_index": 0, "field": "command", "text": "TABLE"}
        labels = [self.label("rule:a", spans=[span]), self.label("rule:b", spans=[span])]
        with self.assertRaises(ValueError):
            validate_labels(labels, self.units, self.events)
        labels[1] = self.label("rule:b", "NOT_OBSERVED")
        labels[0]["placement"] = "INTERNALIZE"
        with self.assertRaises(ValueError):
            validate_labels(labels, self.units, self.events)
        labels[0] = self.label("rule:a", spans=[{**span, "text": "missing"}])
        with self.assertRaises(ValueError):
            validate_labels(labels, self.units, self.events)

    def test_nonfinite_and_boolean_confidence_rejected(self):
        for confidence in [float("nan"), float("inf"), True, -1, 2]:
            with self.assertRaises(ValueError):
                validate_labels([self.label("rule:a", confidence=confidence), self.label("rule:b")], self.units, self.events)

    def test_conservative_selection_and_conflicts(self):
        catalog = {"version": VERSION, "units": list(self.units.values())}
        first = {"labels": [self.label("rule:a", "INTERNALIZE"), self.label("rule:b", "NOT_OBSERVED")]}
        one = select_units(catalog, [first])
        self.assertEqual(set(one["selected_unit_ids"]), set(self.units))
        two = select_units(catalog, [first, first])
        self.assertEqual(two["selected_unit_ids"], ["rule:b"])
        retained = {"labels": [self.label("rule:a"), self.label("rule:b", "NOT_OBSERVED")]}
        conflict = select_units(catalog, [first, retained])
        self.assertTrue(conflict["unit_decisions"]["rule:a"]["conflict"])
        self.assertIn("rule:a", conflict["selected_unit_ids"])
        low = {"labels": [self.label("rule:a", "INTERNALIZE", 0.2), self.label("rule:b", "NOT_OBSERVED")]}
        self.assertIn("rule:a", select_units(catalog, [low, low])["selected_unit_ids"])

    def test_schema_is_independent_of_pass_replace(self):
        tool = annotation_tool()
        self.assertEqual(tool["function"]["name"], "submit_capability_annotations")
        fields = tool["function"]["parameters"]["properties"]["labels"]["items"]["properties"]
        self.assertNotIn("replacement", fields)
        self.assertIn("NOT_OBSERVED", fields["placement"]["enum"])


class PipelineTests(CatalogTests):
    def test_dynamic_package_registry_is_resolved_without_execution(self):
        (self.bank / "registry.py").write_text(
            "raise RuntimeError('must not execute')\nTOOL_FACTORIES={}\n"
            "MIDDLEWARE_FACTORIES={'bootstrap': f'{PACKAGE}.middlewares.bootstrap:make_middleware'}\n")
        catalog = create_catalog(self.bank, "appworld", self.root)
        unit = next(u for u in catalog["units"] if u["kind"] == "middleware")
        self.assertEqual(unit["module_relative"], "middlewares.bootstrap")

    def test_full_bank_keeps_original_document_bytes(self):
        dest = self.root / "full"
        deploy_catalog(self.catalog, set(self.units), dest)
        for relative in self.catalog["files"]:
            self.assertEqual((dest / relative).read_bytes(), (self.bank / relative).read_bytes())

    def test_training_source_rejects_test_tasks_and_missing_bank_hash(self):
        from fahr.posthoc_retention import training_stores
        run = self.root / "runs/train"
        store = run / "training_1__trial/agent/teacher"
        (store / "trial").mkdir(parents=True)
        (store / "trial/trajectory.jsonl").write_text(json.dumps({"task_id": "training_1"}) + "\n")
        split = self.root / "data/appworld-harbor"
        split.mkdir(parents=True)
        (split / "split_train147.txt").write_text("training_1\n")
        config = {"agents": [{"kwargs": {"student_harness_dir": str(self.bank)}}], "datasets": [{"task_names": ["testing_1"]}]}
        (run / "config.json").write_text(json.dumps(config))
        (run / "result.json").write_text(json.dumps({"finished_at": "finished"}))
        sft = types.ModuleType("fahr.sft")
        sft.discover_trial_stores = lambda _: [store]
        dataset = types.ModuleType("fahr.dataset_utils")
        dataset.trial_result = lambda _: (1.0, None)
        with patch.dict(sys.modules, {"fahr.sft": sft, "fahr.dataset_utils": dataset}):
            with self.assertRaisesRegex(ValueError, "training tasks"):
                training_stores(run, self.catalog, self.root)
            config["datasets"][0]["task_names"] = ["training_1"]
            (run / "config.json").write_text(json.dumps(config))
            with self.assertRaisesRegex(ValueError, "bank hash"):
                training_stores(run, self.catalog, self.root)
            (store.parent / "student_harness_bank.txt").write_text(self.catalog["source_bank_sha256"])
            self.assertEqual(training_stores(run, self.catalog, self.root), [store])
            sft.discover_trial_stores = lambda _: []
            (run / "result.json").write_text(json.dumps({"finished_at": "finished", "stats": {"n_completed_trials": 2, "n_errored_trials": 2}}))
            (store.parent.parent / "result.json").write_text(json.dumps({"exception_info": {"exception_message": "Evidence quote mismatch"}}))
            with self.assertRaisesRegex(ValueError, "errored=2.*Evidence quote mismatch"):
                training_stores(run, self.catalog, self.root)

    def test_collect_and_appworld_evaluate_command_wiring(self):
        import scripts.run_posthoc_selective as cli
        loader = types.ModuleType("fahr.student_harness")
        loader.load_student_harness = lambda _: types.SimpleNamespace(tool_factories=())
        loader.hash_student_harness_bank = bank_digest
        uspto = self.root / "data/uspto/uspto-train-000"
        uspto.mkdir(parents=True)
        (uspto / "task.toml").write_text("")
        appworld = self.root / "data/appworld-harbor"
        (appworld / "tasks/first_1").mkdir(parents=True)
        (appworld / "tasks/first_1/task.toml").write_text("")
        tasks = [f"scenario{i}_{j}" for i in range(56) for j in range(1, 4)]
        tasks[0] = "first_1"
        (appworld / "split_test168.txt").write_text("\n".join(tasks))
        with patch.object(cli, "ROOT", self.root), patch.dict(sys.modules, {"fahr.student_harness": loader}):
            for arguments in [
                    ["collect", "uspto", "--count", "one", "--bank", str(self.bank), "--student-model", "openai:qwen",
                     "--student-base-url", "http://localhost:30000/v1", "--teacher-model", "example-responses-model", "--dry-run"],
                    ["evaluate", "appworld", "--count", "one", "--student-model", "openai:qwen", "--student-base-url",
                     "http://localhost:30001/v1", "--student-max-completion-tokens", "16384", "--dry-run"]]:
                captured = io.StringIO()
                with redirect_stdout(captured):
                    cli.launch(cli.parser().parse_args(arguments))
                record = json.loads(captured.getvalue())
                command = record["command"]
                self.assertFalse(record["fine_placement"])
                self.assertNotIn("fine_placement=true", command)
                if record["domain"] == "appworld":
                    self.assertEqual(command[command.index("--agent") + 1], "envs.appworld.agent:AppWorldMinisweAgent")
                    self.assertEqual(command[command.index("--env") + 1], "envs.appworld.harbor_environment:AppWorldDockerEnvironment")
                    kwargs = next(x for x in command if x.startswith("model_kwargs="))
                    self.assertTrue(json.loads(kwargs.split("=", 1)[1])["extra_body"]["chat_template_kwargs"]["enable_thinking"])
                    self.assertIsNone(record["bank"])
            self.assertFalse((self.root / "out").exists())

    def test_annotation_resume_and_training_rows_are_additive(self):
        run = self.root / "runs/sampling"
        store = run / "sample__trial/agent/teacher"
        (store / "trial").mkdir(parents=True)
        raw_events = [{"task_id": "sample", "trial": "trial", "review": {"decision": "PASS"}, "accepted": {}},
                      {"task_id": "sample", "trial": "trial", "review": {"decision": "REPLACE"}, "accepted": {}}]
        raw = ("\n".join(json.dumps(e) for e in raw_events) + "\n").encode()
        (store / "trial/trajectory.jsonl").write_bytes(raw)
        root_hash = bank_digest(self.bank)
        command = "helper(TABLE)"
        messages = [{"role": "assistant", "content": "fewshot"}, {"role": "assistant", "content": "example"},
                    {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "execute", "arguments": json.dumps({"command": command})}}]},
                    {"role": "assistant", "content": "done"}]
        payload_events = [{"accepted_text": command, "context_text": "rules", "original_text": command,
                           "accepted_fields": {"reasoning": "", "content": "", "command": command}},
                          {"accepted_text": "done", "context_text": "rules", "original_text": "done",
                           "accepted_fields": {"reasoning": "", "content": "done", "command": ""}}]
        payload = {"task_id": "sample", "trial": "trial", "events": payload_events}
        dataset = types.ModuleType("fahr.dataset_utils")
        dataset.trial_result = lambda _: (1.0, None)
        dataset.conversation_messages = lambda _: messages
        dataset.assert_student_only = lambda _: None
        dataset.reasoning_leaks_review = lambda _: False
        typed = types.ModuleType("fahr.sft_typed")
        typed._event_assistant_indices = lambda events, history: [2, 3]
        teacher_models = types.ModuleType("fahr.teacher_models")
        target = self.unit("Stable fact B")
        invocations = []

        class Teacher:
            def bind_tools(self, tools, tool_choice):
                return self

            def invoke(self, requests):
                request = json.loads(requests[1]["content"])
                labels = []
                for unit in request["catalog_units"]:
                    uid = unit["unit_id"]
                    chosen = uid == target
                    labels.append({"unit_id": uid, "placement": "RETAIN" if chosen else "NOT_OBSERVED",
                                   "confidence": 0.9, "reason": "candidate",
                                   "evidence": [{"event_index": 0, "source": "accepted", "quote": "helper"}] if chosen else [],
                                   "masked_spans": [{"event_index": 0, "field": "command", "text": "TABLE"}] if chosen else []})
                invocations.append(1)
                return types.SimpleNamespace(tool_calls=[{"name": "submit_capability_annotations", "args": {"labels": labels}}], usage_metadata={"total_tokens": 10})

        teacher_models.build_teacher_model = lambda **kwargs: Teacher()
        with patch.dict(sys.modules, {"fahr.dataset_utils": dataset, "fahr.sft_typed": typed,
                                      "fahr.teacher_models": teacher_models}), \
                patch("fahr.posthoc_retention.training_stores", return_value=[store]), \
                patch("fahr.posthoc_retention.trajectory_payload", return_value=payload):
            annotations = self.root / "annotations"
            annotate_job(self.catalog, run, annotations, self.root, provider="gateway", model="fake", reasoning="none", units_per_call=3)
            before = len(invocations)
            annotate_job(self.catalog, run, annotations, self.root, provider="gateway", model="fake", reasoning="none", units_per_call=3, resume=True)
            self.assertEqual(len(invocations), before)
            output = self.root / "build"
            build_posthoc(self.catalog, run, annotations, output, self.root)
            baseline = json.loads((output / "baseline.jsonl").read_text())
            selective = json.loads((output / "selective.jsonl").read_text())
            self.assertEqual(baseline["messages"], selective["messages"])
            self.assertEqual(baseline["masked_spans"], [])
            self.assertEqual(selective["masked_spans"], [{"assistant_index": 2, "field": "command", "text": "TABLE"}])
            self.assertEqual((store / "trial/trajectory.jsonl").read_bytes(), raw)
            self.assertEqual(bank_digest(self.bank), root_hash)
            with self.assertRaises(ValueError):
                build_posthoc(self.catalog, run, annotations, output, self.root)


if __name__ == "__main__":
    unittest.main()
