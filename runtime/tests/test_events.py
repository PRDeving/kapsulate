import unittest

from app.runtime.events import availability, semantic


class EventTests(unittest.TestCase):
    def test_create_and_comment_do_not_reenter(self):
        issue = dict(status="open", id="a")
        row = dict(op="create", issue=issue)
        self.assertEqual(["task.created", "task.entered"], [k for k, _ in semantic(row, {})])
        row.update(op="comment", comment={"text": "note"})
        self.assertEqual(["task.commented"], [k for k, _ in semantic(row, issue)])
        row["comment"]["text"] = '{"kapsulate":1,"status":"completed","hook":"review"}'
        self.assertEqual(["run.completed"], [k for k, _ in semantic(row, issue)])

    def test_dependency_can_unblock_without_status_change(self):
        before = {"a": dict(status="open", is_blocked=True)}
        after = {"a": dict(status="open", available=True)}
        self.assertEqual(["task.unblocked", "task.available"], [k for k, _ in availability(before, after)])
        self.assertEqual([], list(availability(after, after)))
