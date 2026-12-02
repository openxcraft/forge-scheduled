import importlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parent.parent / "runtime"
sys.path.insert(0, str(RUNTIME))
os.environ["FORGE_WORK"] = tempfile.mkdtemp(prefix="forge-state-test-")

import state


class TestStateIO(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.environ["FORGE_WORK"])

    def test_atomic_write_and_read_json_roundtrip(self):
        path = self.base / "a" / "b.json"
        state.write_json(path, {"x": 1, "y": ["a", "b"]})
        self.assertEqual(state.read_json(path), {"x": 1, "y": ["a", "b"]})

    def test_atomic_write_leaves_no_temp_files(self):
        directory = state.ensure_dir(self.base / "clean")
        state.write_json(directory / "value.json", {"k": "v"})
        leftovers = [p.name for p in directory.iterdir() if p.name.startswith(".")]
        self.assertEqual(leftovers, [])

    def test_append_line_produces_valid_json_lines(self):
        path = self.base / "log.jsonl"
        state.append_line(path, {"n": 1})
        state.append_line(path, {"n": 2})
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line)["n"] for line in lines], [1, 2])

    def test_read_json_missing_returns_default(self):
        self.assertEqual(state.read_json(self.base / "missing.json", {"d": 1}), {"d": 1})

    def test_make_evidence_sha256_matches_raw(self):
        payload = state.make_evidence({"a": 1}, "test")
        self.assertEqual(payload["sha256"], state.sha256_bytes(payload["raw"]))

    def test_make_decision_rejects_unknown_choice(self):
        with self.assertRaises(ValueError):
            state.make_decision("q", ["a", "b"], "c", "r")

    def test_make_decision_records_rejected(self):
        decision = state.make_decision("q", ["a", "b"], "a", "r")
        self.assertEqual(decision["rejected"], ["b"])


class TestYamlParser(unittest.TestCase):
    SAMPLE = "\n".join([
        "id: sample-task",
        "cron: \"*/10 * * * *\"",
        "scope: coordinator",
        "depends_on: [plan-hour]",
        "preconditions:",
        "  - {kind: exists, path: /work/ledger/state.json}",
        "  - {kind: gate, gate_id: stop-honored}",
        "effects:",
        "  - {kind: run, cmd: \"echo ok\"}",
        "retry: {on: [io_error], max: 3, backoff: linear}",
        "rollback: []",
        "policy: {autonomous: true, human_gate: none, budget_minutes: 3, on_fail: continue}",
    ])

    def test_parse_mapping_and_scalars(self):
        data = state.load_yaml_text(self.SAMPLE)
        self.assertEqual(data["id"], "sample-task")
        self.assertEqual(data["cron"], "*/10 * * * *")
        self.assertEqual(data["depends_on"], ["plan-hour"])
        self.assertEqual(data["retry"], {"on": ["io_error"], "max": 3, "backoff": "linear"})

    def test_parse_nested_lists(self):
        data = state.load_yaml_text(self.SAMPLE)
        self.assertEqual(data["preconditions"][0], {"kind": "exists", "path": "/work/ledger/state.json"})
        self.assertEqual(data["preconditions"][1]["gate_id"], "stop-honored")
        self.assertEqual(data["effects"][0]["cmd"], "echo ok")

    def test_parse_policy_types(self):
        data = state.load_yaml_text(self.SAMPLE)
        self.assertIs(data["policy"]["autonomous"], True)
        self.assertEqual(data["policy"]["budget_minutes"], 3)
        self.assertEqual(data["rollback"], [])

    def test_parse_all_repository_schedules(self):
        schedules = Path(__file__).resolve().parent.parent / "schedules"
        for path in sorted(schedules.glob("*.yaml")):
            data = state.load_yaml(path)
            self.assertEqual(data["id"], path.stem, path.name)

    def test_tabs_rejected(self):
        with self.assertRaises(ValueError):
            state.load_yaml_text("a:\n\tb: 1")


class TestSchemaValidation(unittest.TestCase):
    def test_schedule_schema_accepts_repository_schedules(self):
        repo = Path(__file__).resolve().parent.parent
        schema = json.loads((repo / "schemas" / "schedule.json").read_text(encoding="utf-8"))
        for path in sorted((repo / "schedules").glob("*.yaml")):
            errors = state.validate_schema(state.load_yaml(path), schema)
            self.assertEqual(errors, [], path.name)

    def test_worker_output_schema_accepts_local_provider_output(self):
        repo = Path(__file__).resolve().parent.parent
        schema = json.loads((repo / "schemas" / "worker_output.json").read_text(encoding="utf-8"))
        import llm

        result = llm.local_generate("worker-task", {"cycle": 1})
        self.assertEqual(state.validate_schema(result, schema), [])

    def test_validation_reports_enum_and_required(self):
        schema = {"type": "object", "required": ["id"], "properties": {"kind": {"type": "string", "enum": ["a"]}}}
        errors = state.validate_schema({"kind": "b"}, schema)
        self.assertTrue(any("required" in item for item in errors))
        self.assertTrue(any("one of" in item for item in errors))

    def test_pattern_and_minimum(self):
        schema = {"type": "object", "properties": {"name": {"type": "string", "pattern": "^[a-z]+$"}, "n": {"type": "integer", "minimum": 2}}}
        self.assertEqual(state.validate_schema({"name": "abc", "n": 3}, schema), [])
        errors = state.validate_schema({"name": "ABC", "n": 1}, schema)
        self.assertEqual(len(errors), 2)


if __name__ == "__main__":
    unittest.main()
