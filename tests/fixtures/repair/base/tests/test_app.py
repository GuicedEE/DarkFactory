import unittest

import app


class AppTests(unittest.TestCase):
    def test_add(self):
        self.assertEqual(app.add(2, 3), 5)
        self.assertEqual(app.add(0, 0), 0)

    def test_add_negative(self):
        self.assertEqual(app.add(-1, -1), -2)

    def test_identity(self):
        self.assertEqual(app.add(7, 0), 7)
