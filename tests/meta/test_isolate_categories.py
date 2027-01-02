"""Summary selection uses the public category vocabulary without loading the extractor."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import patient_context
import patient_context_selection as selection


class CategoryImports(unittest.TestCase):
    def test_selection_without_extraction(self):
        script = """
import sys
sys.path.insert(0, sys.argv[1])
import _mcs_path
sys.modules["patient_context"] = None
import patient_context_selection
patient_context_selection.select_facts({})
"""
        package = Path(__file__).resolve().parents[2] / "mcs"
        with tempfile.TemporaryDirectory() as home:
            subprocess.run([sys.executable, "-I", "-B", "-c", script, str(package)],
                           cwd=home, env={"HOME": home, "MCS_ROOT": home}, timeout=15, check=True)

    def test_summary_uses_every_public_category_once_and_excludes_unknowns(self):
        self.assertIs(selection.CATEGORIES, patient_context.CATEGORIES)
        categories = list(patient_context.LABELS)
        facts = {i: {"id": str(i), "category": category, "view_bucket": "current"}
                 for i, category in enumerate([*categories, "synthetic_unknown"])}
        selected, total = selection.select_facts(facts)
        self.assertEqual(total, len(categories))
        self.assertEqual([fact["category"] for fact in selected], sorted(categories))
