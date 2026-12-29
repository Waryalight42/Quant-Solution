import unittest
from tempfile import TemporaryDirectory

from quant_solution.acquisition.storage import initialize


class StorageTests(unittest.TestCase):
    def test_empty_then_preserve(self):
        with TemporaryDirectory() as folder:
            root = initialize(folder)
            self.assertEqual(len(list(root.rglob("*"))), 3)
            note = root / "reviews" / "sample"
            note.write_text("invented")
            initialize(folder)
            self.assertEqual(note.read_text(), "invented")
