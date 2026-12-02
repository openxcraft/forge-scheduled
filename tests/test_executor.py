import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parent.parent / "runtime"
sys.path.insert(0, str(RUNTIME))
os.environ["FORGE_WORK"] = tempfile.mkdtemp(prefix="forge-executor-test-")

import budget
import context
import executor
import gates
import llm
import state


def make_workspace():
    work = state.WORK
    for name in ("ledger", "evidence", "decisions", "reports", "schedules", "schemas", "gates/core", "budget", "runtime/queue", "projects", "archive"):
        state.ensure_dir(work / name)
    state.write_json(work / "ledger" / "state.json", {"cycle": 0, "last_started": None, "last_finished": None})
    state.write_json(work / "projects" / "registry.json", {"active": "default", "projects": {"default": {}}})
    context.ensure_project("default")
    gate = work / "gates" / "core" / "check-file.sh"
    gate.write_text("test -f \"$FORGE_WORK/target.txt\"\n", encoding="utf-8")
    return work


class TestRunTask(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = make_workspace()

    def setUp(self):
        shutil.rmtree(self.work / "evidence")
        shutil.rmtree(self.work / "decisions")
        state.ensure_dir(self.work / "evidence")
        state.ensure_dir(self.work / "decisions")
        target = self.work / "target.txt"
        if target.exists():
            target.unlink()

    def base_task(self):
        target = str(self.work / "target.txt")
        return {
            "id": "smoke-task",
            "preconditions": [{"kind": "absent", "path": target}],
            "effects": [
                {"kind": "write", "path": target, "content": "built\n"},
                {"kind": "run", "cmd": "test -f " + target},
                {"kind": "evidence", "path": str(self.work / "evidence" / "smoke.json")},
                {"kind": "decide", "path": str(self.work / "decisions" / "smoke.json"), "question": "approve", "options": ["accept", "reject"], "chosen": "accept"},
            ],
            "postconditions": [{"kind": "exists", "path": target}, {"kind": "gate", "gate_id": "check-file"}],
            "retry": {"on": ["io_error"], "max": 1, "backoff": "linear"},
            "rollback": [{"kind": "delete", "path": target}],
            "policy": {"autonomous": True, "human_gate": "none", "budget_minutes": 2, "on_fail": "continue"},
        }

    def _run(self, task):
        task_file = self.work / "runtime" / "queue" / (task["id"] + ".json")
        state.write_json(task_file, task)
        return executor.run_task(task["id"], str(task_file))

    def test_successful_task_returns_zero(self):
        task = self.base_task()
        code = self._run(task)
        self.assertEqual(code, 0)
        self.assertTrue((self.work / "target.txt").exists())

    def test_ledger_cycle_increments(self):
        before = state.read_json(self.work / "ledger" / "state.json")["cycle"]
        self._run(self.base_task())
        after = state.read_json(self.work / "ledger" / "state.json")["cycle"]
        self.assertEqual(after, before + 1)

    def test_one_evidence_and_decision_per_effect(self):
        self._run(self.base_task())
        evidence = list((self.work / "evidence").glob("effect-*.json"))
        decisions = list((self.work / "decisions").glob("effect-*.json"))
        self.assertEqual(len(evidence), len(self.base_task()["effects"]))
        self.assertEqual(len(decisions), len(self.base_task()["effects"]))
        for path in evidence:
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["sha256"], state.sha256_bytes(payload["raw"]))

    def test_audit_lines_are_valid_json(self):
        self._run(self.base_task())
        audit = self.work / "ledger" / "audit.ndjson"
        self.assertTrue(audit.exists())
        for line in audit.read_text(encoding="utf-8").splitlines():
            json.loads(line)

    def test_precondition_failure_blocks_effects(self):
        task = self.base_task()
        task["rollback"] = []
        (self.work / "target.txt").write_text("occupied\n", encoding="utf-8")
        code = self._run(task)
        self.assertEqual(code, 1)
        self.assertEqual((self.work / "target.txt").read_text(encoding="utf-8"), "occupied\n")

    def test_failed_effect_triggers_rollback(self):
        task = self.base_task()
        task["preconditions"] = []
        task["effects"] = [
            {"kind": "write", "path": str(self.work / "target.txt"), "content": "partial\n"},
            {"kind": "run", "cmd": "exit 1"},
        ]
        task["postconditions"] = []
        code = self._run(task)
        self.assertEqual(code, 1)
        self.assertFalse((self.work / "target.txt").exists())

    def test_retry_eventually_succeeds(self):
        marker = self.work / "retry-marker"
        task = self.base_task()
        task["preconditions"] = []
        task["effects"] = [{"kind": "run", "cmd": "if test -f " + str(marker) + "; then exit 0; else touch " + str(marker) + "; exit 1; fi"}]
        task["postconditions"] = []
        task["retry"] = {"on": ["command_failed"], "max": 2, "backoff": "linear"}
        code = self._run(task)
        self.assertEqual(code, 0)

    def test_halt_policy_creates_stop(self):
        stop = self.work / "STOP"
        if stop.exists():
            stop.unlink()
        task = self.base_task()
        task["preconditions"] = [{"kind": "exists", "path": str(self.work / "never-there")}]
        task["policy"]["on_fail"] = "halt"
        code = self._run(task)
        self.assertEqual(code, 1)
        self.assertTrue(stop.exists())
        stop.unlink()

    def test_llm_effect_writes_schema_valid_output(self):
        schema = {"type": "object", "required": ["id", "period", "objectives", "tasks"], "properties": {"id": {"type": "string"}, "period": {"type": "string"}, "objectives": {"type": "array"}, "tasks": {"type": "array"}}}
        state.write_json(self.work / "schemas" / "roadmap.json", schema)
        output = self.work / "projects" / "default" / "roadmap" / "hour.json"
        task = self.base_task()
        task["preconditions"] = []
        task["effects"] = [{"kind": "llm", "prompt_template": "hour-plan", "output": str(output), "schema": "roadmap"}]
        task["postconditions"] = [{"kind": "exists", "path": str(output)}]
        code = self._run(task)
        self.assertEqual(code, 0)
        data = state.read_json(output)
        self.assertEqual(state.validate_schema(data, schema), [])


class TestWorkerFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = make_workspace()

    def test_claim_apply_gates_rollback(self):
        queue = self.work / "runtime" / "queue"
        for suffix in (".task.json", ".output.json", ".done", ".failed", ".backup.json"):
            candidate = queue / ("worker-1" + suffix)
            if candidate.exists():
                candidate.unlink()
        state.write_json(queue / "worker-1.task.json", {"id": "t1", "title": "demo"})
        claimed = executor.worker_claim("worker-1")
        self.assertIn("claimed_at", claimed)
        target = self.work / "projects" / "default" / "src" / "demo.txt"
        if target.exists():
            target.unlink()
        state.write_json(queue / "worker-1.output.json", {"status": "completed", "summary": "s", "changes": [{"kind": "write", "path": str(target), "content": "v1\n"}], "tests": [], "confidence": 0.9})
        executor.worker_apply("worker-1")
        self.assertEqual(target.read_text(encoding="utf-8"), "v1\n")
        executor.worker_rollback("worker-1")
        self.assertFalse(target.exists())

    def test_local_gates_writes_done_marker(self):
        queue = self.work / "runtime" / "queue"
        (self.work / "target.txt").write_text("ok\n", encoding="utf-8")
        for name in ("no-comments", "no-identity", "no-secrets", "complexity", "security"):
            gate = self.work / "gates" / "core" / (name + ".sh")
            gate.write_text("test -f \"$FORGE_WORK/target.txt\"\n", encoding="utf-8")
        ok = executor.worker_local_gates("worker-1")
        self.assertTrue(ok)
        self.assertTrue((queue / "worker-1.done").exists())
        (self.work / "target.txt").unlink()

    def test_apply_rejects_schema_invalid_output(self):
        queue = self.work / "runtime" / "queue"
        repo_schema = Path(__file__).resolve().parent.parent / "schemas" / "worker_output.json"
        shutil.copy2(repo_schema, self.work / "schemas" / "worker_output.json")
        state.write_json(queue / "worker-2.output.json", {"changes": "not-a-list"})
        with self.assertRaises(RuntimeError):
            executor.worker_apply("worker-2")

    def test_workers_paused_blocks_claim(self):
        budget.pause_workers("test pause")
        with self.assertRaises(RuntimeError):
            executor.worker_claim("worker-1")
        budget.reset()
        self.assertFalse((self.work / "budget" / "workers.paused").exists())


class TestBudgetAndLlm(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = make_workspace()

    def test_budget_exhaustion_pauses_workers(self):
        budget.reset()
        data = budget.load()
        data["daily_limit_usd"] = 0.0
        budget.save(data)
        with self.assertRaises(RuntimeError):
            budget.spend(1.0, "test")
        self.assertTrue((self.work / "budget" / "workers.paused").exists())
        budget.reset()
        data = budget.load()
        data["daily_limit_usd"] = 25.0
        budget.save(data)

    def test_llm_generate_spends_budget_and_validates(self):
        repo_schema = Path(__file__).resolve().parent.parent / "schemas" / "worker_output.json"
        shutil.copy2(repo_schema, self.work / "schemas" / "worker_output.json")
        before = budget.load()["spent_daily_usd"]
        output = self.work / "runtime" / "queue" / "worker-9.output.json"
        result = llm.generate("worker-task", str(output), "worker_output", {"cycle": 1})
        self.assertTrue(output.exists())
        self.assertGreater(budget.load()["spent_daily_usd"], before)
        self.assertEqual(result["status"], "completed")


if __name__ == "__main__":
    unittest.main()
