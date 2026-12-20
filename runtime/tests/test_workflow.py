import unittest

from app.runtime.config import change, labels, matches, witness


class WorkflowTests(unittest.TestCase):
    def test_labels(self):
        before = ["phase:dev", "draft", "backend"]
        op = {"add": ["phase:review", "backend"], "remove": ["draft", "absent"]}
        after = change(before, op)
        self.assertEqual(["backend", "phase:review"], after)
        self.assertEqual(after, change(after, op))
        self.assertFalse(matches({}, {"labels": ["a:b", "a:c"]}))
        self.assertTrue(matches({"labels": {"count": 0}}, {}))
        with self.assertRaises(ValueError):
            labels({"add": ["x:a", "x:b"]}, True)

    def test_overlapping_selectors(self):
        def sample(a, b):
            return witness({"labels": a}, {"labels": b})
        self.assertIsNone(sample({"every": ["phase:x"]}, {"every": ["phase:y"]}))
        self.assertIsNone(sample({"count": 0}, {"any": ["x"]}))
        self.assertEqual(["y"], sample({"none": ["x"]}, {"any": ["x", "y"]}))
        self.assertEqual([], sample({"count": 0}, {}))
        self.assertEqual(["a", "b"], sample({"every": ["a"]}, {"every": ["b"]}))
        self.assertIsNone(sample({"every": ["a"], "count": 1}, {"every": ["b"]}))
