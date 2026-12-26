"""Pure selection rules for tests/run-parallel."""
import importlib.machinery
import importlib.util
from collections import Counter
import unittest
from pathlib import Path

RUNNER = Path(__file__).with_name("run-parallel")
loader = importlib.machinery.SourceFileLoader("run_parallel_selection", str(RUNNER))
spec = importlib.util.spec_from_loader(loader.name, loader)
runner = importlib.util.module_from_spec(spec)
loader.exec_module(runner)


class SelectionTest(unittest.TestCase):
    def setUp(self):
        self.files = [Path("test_flowy_schedule.py"), Path("test_flowy_tick_schedule.py"), Path("test_demo.py")]

    def test_unit_and_integration_cases_are_disjoint_and_cover_discovery(self):
        modules = {p.stem for p in RUNNER.parent.glob("test*.py")}
        self.assertEqual(runner.UNIT_FILES | runner.INTEGRATION_FILES, modules)
        self.assertEqual(runner.UNIT_FILES & runner.INTEGRATION_FILES, set(runner.MIXED_UNIT_TESTS))
        discovered, unit, integration = [], [], []
        for stem in sorted(modules):
            cases = list(flatten(unittest.defaultTestLoader.loadTestsFromName("tests." + stem)))
            discovered.extend(test.id() for test in cases)
            unit.extend(runner.suite_case_ids(stem, "unit", cases))
            integration.extend(runner.suite_case_ids(stem, "integration", cases))
        duplicate_ids = sorted(test_id for test_id, count in Counter(discovered).items() if count > 1)
        self.assertFalse(duplicate_ids, "duplicate test IDs across discovered modules: " + ", ".join(duplicate_ids))
        self.assertFalse(Counter(unit) & Counter(integration))
        self.assertEqual(Counter(unit) + Counter(integration), Counter(discovered))

    def test_flow_module_has_no_external_process_cases(self):
        cases = list(flatten(unittest.defaultTestLoader.loadTestsFromName("tests.test_flowy_flow")))
        self.assertEqual(len(runner.cases_for_suite("test_flowy_flow", "unit", cases)), len(cases))
        self.assertEqual(runner.cases_for_suite("test_flowy_flow", "integration", cases), [])

    def test_selects_each_suite_from_the_available_files(self):
        self.assertEqual([p.stem for p in runner.select_files(self.files, "unit")], ["test_flowy_schedule"])
        self.assertEqual([p.stem for p in runner.select_files(self.files, "integration")],
                         ["test_flowy_tick_schedule"])

    def test_mixed_suite_shards_never_outnumber_selected_cases(self):
        unit = tuple("SendIfLiveTest.test_%d" % i for i in range(5))
        self.assertEqual(runner.suite_shard_count("test_board_actions", "unit", unit), 5)
        self.assertEqual(runner.suite_shard_count("test_board_actions", "integration", unit), 5)
        self.assertEqual(runner.suite_shard_count("test_flowy_tick", "unit", unit), 4)

    def test_named_target_accepts_module_package_and_path_forms(self):
        for name in ("test_flowy_schedule", "tests.test_flowy_schedule", "tests/test_flowy_schedule.py"):
            with self.subTest(name=name):
                self.assertEqual([p.stem for p in runner.select_files(self.files, "unit", [name])],
                                 ["test_flowy_schedule"])

    def test_rejects_unknown_and_cross_suite_targets(self):
        with self.assertRaisesRegex(ValueError, "no such test file"):
            runner.select_files(self.files, names=["test_missing"])
        with self.assertRaisesRegex(ValueError, "outside unit suite"):
            runner.select_files(self.files, "unit", ["test_flowy_tick_schedule"])

    def test_integration_suite_leaves_all_only_files_to_all(self):
        name = sorted(runner.ALL_ONLY)[0]
        files = [Path(name + ".py"), Path("test_flowy_tick_schedule.py")]
        self.assertEqual([p.stem for p in runner.select_files(files, "integration")], ["test_flowy_tick_schedule"])
        self.assertEqual([p.stem for p in runner.select_files(files)], [name, "test_flowy_tick_schedule"])
        self.assertEqual([p.stem for p in runner.select_files(files, "integration", [name])], [name])

    def test_all_only_files_are_board_integration_files(self):
        self.assertLessEqual(runner.ALL_ONLY, runner.INTEGRATION_FILES)
        self.assertTrue(all(name.startswith("test_board_") for name in runner.ALL_ONLY))

    def test_empty_selection_fails(self):
        with self.assertRaisesRegex(ValueError, "no test files selected"):
            runner.select_files([Path("test_demo.py")], "unit")


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


if __name__ == "__main__":
    unittest.main()
