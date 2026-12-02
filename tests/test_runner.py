import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

RUNTIME = Path(__file__).resolve().parent.parent / "runtime"
sys.path.insert(0, str(RUNTIME))
os.environ["FORGE_WORK"] = tempfile.mkdtemp(prefix="forge-runner-test-")

import runner
import state


class TestCronFields(unittest.TestCase):
    def test_star(self):
        self.assertEqual(runner.field_values("*", 0, 3), {0, 1, 2, 3})

    def test_step(self):
        self.assertEqual(runner.field_values("*/15", 0, 59), {0, 15, 30, 45})

    def test_list(self):
        self.assertEqual(runner.field_values("2,17,32,47", 0, 59), {2, 17, 32, 47})

    def test_range_with_step(self):
        self.assertEqual(runner.field_values("0-10/5", 0, 59), {0, 5, 10})

    def test_dow_seven_maps_to_sunday(self):
        self.assertIn(0, runner.field_values("7", 0, 7, True))

    def test_out_of_range_values_dropped(self):
        self.assertEqual(runner.field_values("58,99", 0, 59), {58})


class TestCronDue(unittest.TestCase):
    def test_minute_match(self):
        when = datetime(2026, 1, 5, 0, 10, tzinfo=timezone.utc)
        self.assertTrue(runner.cron_due("*/10 * * * *", when))
        self.assertFalse(runner.cron_due("*/10 * * * *", when.replace(minute=11)))

    def test_weekday_match(self):
        monday = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(monday.weekday(), 0)
        self.assertTrue(runner.cron_due("0 0 * * 1", monday))
        self.assertFalse(runner.cron_due("0 0 * * 2", monday))

    def test_sunday_zero_and_seven(self):
        sunday = datetime(2026, 1, 4, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(sunday.weekday(), 6)
        self.assertTrue(runner.cron_due("0 0 * * 0", sunday))
        self.assertTrue(runner.cron_due("0 0 * * 7", sunday))

    def test_reboot_always_due(self):
        self.assertTrue(runner.cron_due("@reboot", datetime.now(timezone.utc)))

    def test_invalid_expression(self):
        self.assertFalse(runner.cron_due("not a cron", datetime.now(timezone.utc)))


class TestOrdering(unittest.TestCase):
    def task(self, task_id, deps):
        return {"id": task_id, "depends_on": deps}

    def test_topological_order(self):
        due = {
            "c": self.task("c", ["b"]),
            "a": self.task("a", []),
            "b": self.task("b", ["a"]),
        }
        ordered = [task["id"] for task in runner.order_due(due)]
        self.assertEqual(ordered, ["a", "b", "c"])

    def test_missing_dependency_ignored(self):
        due = {"b": self.task("b", ["not-due"])}
        self.assertEqual([task["id"] for task in runner.order_due(due)], ["b"])

    def test_cycle_detected(self):
        due = {"a": self.task("a", ["b"]), "b": self.task("b", ["a"])}
        with self.assertRaises(RuntimeError):
            runner.order_due(due)


class TestDueTasks(unittest.TestCase):
    def test_same_minute_not_repeated(self):
        schedules = {"t": {"id": "t", "cron": "* * * * *", "depends_on": []}}
        run_state = {"last": {}, "next": {}}
        when = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)
        first = runner.due_tasks(schedules, when, run_state)
        self.assertEqual(len(first), 1)
        run_state["last"]["t"] = run_state["next"]["t"]
        second = runner.due_tasks(schedules, when, run_state)
        self.assertEqual(second, [])

    def test_next_minute_due_again(self):
        schedules = {"t": {"id": "t", "cron": "* * * * *", "depends_on": []}}
        run_state = {"last": {}, "next": {}}
        when = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)
        runner.due_tasks(schedules, when, run_state)
        run_state["last"]["t"] = run_state["next"]["t"]
        later = when.replace(minute=1)
        self.assertEqual(len(runner.due_tasks(schedules, later, run_state)), 1)

    def test_reboot_runs_once_per_process(self):
        schedules = {"b": {"id": "b", "cron": "@reboot", "depends_on": []}}
        run_state = {"last": {}, "next": {}}
        when = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(len(runner.due_tasks(schedules, when, run_state)), 1)
        run_state["last"]["b"] = run_state["next"]["b"]
        self.assertEqual(runner.due_tasks(schedules, when.replace(minute=1), run_state), [])


class TestStopDetection(unittest.TestCase):
    def test_stop_file_in_workspace_detected(self):
        stop = state.WORK / "STOP"
        self.assertFalse(runner.stop_present())
        stop.write_text("halt\n", encoding="utf-8")
        try:
            self.assertTrue(runner.stop_present())
        finally:
            stop.unlink()
        self.assertFalse(runner.stop_present())


if __name__ == "__main__":
    unittest.main()
