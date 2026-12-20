import unittest
from pathlib import Path

import yaml

from infrastructure.run import select


class GuestShards(unittest.TestCase):
    def test_ci_runs_each_case_exactly_once(self):
        workflow = Path(__file__).resolve().parents[2] / ".github/workflows/checks.yml"
        jobs = yaml.safe_load(workflow.read_text())["jobs"]
        suites = jobs["integration"]["strategy"]["matrix"]["suite"]
        shards = [suite for suite in suites if "/" in suite]
        self.assertCountEqual([suite for suite in suites if "/" not in suite], ["power", "shared"])
        # Include nested suites and a remainder so a dropped case cannot go unnoticed.
        tests = [unittest.FunctionTestCase(lambda: None) for _ in range(23)]
        suite = unittest.TestSuite([unittest.TestSuite(tests[:15]), *tests[15:]])
        self.assertCountEqual([test for shard in shards for test in select(suite, shard)], tests)

    def test_invalid_or_empty_shards_fail(self):
        suite = unittest.TestSuite([self])
        for shard in ("0/1", "1/0", "2/1", "1/2", "1", "invalid"):
            with self.subTest(shard=shard), self.assertRaises(ValueError):
                select(suite, shard)
