import unittest
from importlib.util import find_spec

from quant_solution.acquisition.adapters.matching import title_disagreement
from quant_solution.research.identity_trials import benchmark


class PairTrials(unittest.TestCase):
    def test_title_warning_is_order_sensitive(self):
        self.assertTrue(title_disagreement("risk factor", "factor risk"))
        self.assertTrue(title_disagreement("Variance", "Covariance"))
        self.assertTrue(title_disagreement("7%", "7"))
        self.assertTrue(title_disagreement("", ""))
        self.assertFalse(title_disagreement("Two-city", "two city"))

    def test_literal_misses_two_real_variants(self):
        self.assertEqual(benchmark()["literal"]["recall"], 0.5)

    @unittest.skipUnless(find_spec("bib_dedupe"), "Requires matching")
    def test_edited_terminal_term_flagged_without_decisions(self):
        report = benchmark(matching=True)
        self.assertEqual(report["versions"], 12)
        self.assertEqual(report["decisions"], 0)
        self.assertEqual(report["bib_dedupe"]["correct"], 4)
        self.assertEqual(report["bib_dedupe"]["extra"], [(6, 8), (7, 8)])
        self.assertEqual(report["unchanged_title_tokens"]["extra"], [])
        self.assertEqual(report["unchanged_title_tokens"]["correct"], 4)
