"""Check the selection register without importing optional dependencies."""

import csv
import hashlib
import unittest
from pathlib import Path


class Adoption(unittest.TestCase):
    def test_preserve_reviewed_ids_and_separate_evidence(self):
        root = Path(__file__).resolve().parents[1] / "docs"
        with (root / "adoption.csv").open(encoding="utf8", newline="") as f:
            rows = list(csv.DictReader(f))
        ids = [r["id"] for r in rows]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreaterEqual(len(ids), 102)
        self.assertTrue(
            {"mcp-python", "setuptools", "uv", "requests-cache", "actions-checkout"}
            <= set(ids[97:])
        )
        self.assertEqual(
            hashlib.sha256(("\n".join(sorted(ids[:97])) + "\n").encode()).hexdigest(),
            "85e5f565a2133d34a42e1642dde306fcb46492d4ee22ef0c6e5fdc14e4bc3d6a",
        )
        for r in rows:
            with self.subTest(project=r["id"]):
                self.assertTrue(all(r.values()))
                for k in (
                    "version",
                    "license",
                    "retest",
                    "limits",
                    "rights",
                    "documentary_review",
                    "installation",
                    "integration",
                    "comparison",
                    "validated_adoption",
                    "benchmark",
                ):
                    self.assertTrue(r[k].strip())
                self.assertTrue(all(s.startswith("https://") for s in r["evidence_urls"].split()))
                self.assertTrue((root / r["result_source"]).is_file())
                if r["integration"] == "none":
                    self.assertEqual(r["validated_adoption"], "none")
                if r["comparison"] != "not measured":
                    self.assertNotEqual(r["installation"], "not verified")
                    self.assertNotEqual(r["benchmark"], "not run")
