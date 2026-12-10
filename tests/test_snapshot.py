import unittest
from darkfactory.snapshot import Item, Snapshot


class SnapshotRoundTrip(unittest.TestCase):
    def test_round_trip(self):
        s = Snapshot("GuicedEE", 13, [Item("GuicedEE/DarkFactory", 2, "x", blocked_by=["GuicedEE/DevelopmentSuite#286"])])
        self.assertEqual(Snapshot.from_json(s.to_json()), s)
        self.assertEqual(s.items[0].key, "GuicedEE/DarkFactory#2")


if __name__ == "__main__":
    unittest.main()
