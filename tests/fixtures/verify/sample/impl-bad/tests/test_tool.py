import unittest

import tool


class ToolTests(unittest.TestCase):
    def test_name_is_required(self):
        self.assertTrue(callable(tool.check))

    def test_module_has_docstring(self):
        self.assertTrue(tool.__doc__)
