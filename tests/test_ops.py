import json
import unittest

from darkfactory.ops import GhOps, MemoryOps, OpsError


class FakeGh:
    def __init__(self):
        self.calls = []

    def __call__(self, args):
        self.calls.append(args)
        if args[:2] == ["project", "field-list"]:
            return json.dumps({"fields": [{"name": "Status", "id": "F1", "options": [{"name": "Ready", "id": "O1"}, {"name": "Blocked", "id": "O2"}]}]})
        if args[:2] == ["project", "view"]:
            return json.dumps({"id": "P1"})
        if args[:2] == ["project", "item-list"]:
            return json.dumps({"items": [{"id": "I1", "content": {"repository": "https://github.com/GuicedEE/DarkFactory", "number": 5}}]})
        return ""


class OpsTests(unittest.TestCase):
    def test_gh_set_status_resolves_ids(self):
        gh = FakeGh()
        GhOps("GuicedEE", 13, gh).set_status("GuicedEE/DarkFactory", 5, "Blocked")
        self.assertEqual(gh.calls[-1][:2], ["project", "item-edit"])
        self.assertIn("O2", gh.calls[-1])
        self.assertIn("I1", gh.calls[-1])

    def test_unknown_status_and_item(self):
        ops = GhOps("GuicedEE", 13, FakeGh())
        with self.assertRaises(OpsError):
            ops.set_status("GuicedEE/DarkFactory", 5, "Nope")
        with self.assertRaises(OpsError):
            ops.set_status("GuicedEE/DarkFactory", 99, "Ready")

    def test_memory_ops_records(self):
        m = MemoryOps()
        m.set_status("a/b", 1, "Ready")
        m.comment("a/b", 1, "hi")
        self.assertEqual(m.statuses[("a/b", 1)], "Ready")
        self.assertEqual(m.comments("a/b", 1), ["hi"])
        self.assertEqual(len(m.log), 2)


if __name__ == "__main__":
    unittest.main()
