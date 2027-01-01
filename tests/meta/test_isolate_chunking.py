"""The clinical splitter works independently of configuration and update helpers."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import clinical_chunking
import mcs_util


class ChunkingImports(unittest.TestCase):
    def test_splitter_and_update_bootstrap_load_independently(self):
        # Settings reconciliation extracts a limited set of files without the splitter.
        script = """
import sys
sys.path.insert(0, sys.argv[1])
import _mcs_path
sys.modules[sys.argv[2]] = None
__import__(sys.argv[3])
"""
        package = Path(__file__).resolve().parents[2] / "mcs"
        with tempfile.TemporaryDirectory() as home:
            for blocked, target in (("mcs_util", "clinical_chunking"), ("text_chunking", "mcs_util")):
                with self.subTest(target=target):
                    subprocess.run([sys.executable, "-I", "-B", "-c", script, str(package), blocked, target],
                                   cwd=home, env={"HOME": home, "MCS_ROOT": home}, timeout=15, check=True)

    def test_public_splitter_and_clinical_fallback_keep_boundaries(self):
        source = "甲。乙丙丁戊"
        for split in (mcs_util.text_chunks, clinical_chunking.text_chunks, clinical_chunking.plan_chunks):
            with self.subTest(split=split.__name__):
                self.assertEqual(split(source, size=3), ["甲。", "乙丙丁", "戊"])
        self.assertEqual(mcs_util.text_chunks("甲\n乙丙丁", size=3), ["甲\n", "乙丙丁"])
        self.assertEqual([len(s) for s in mcs_util.text_chunks("甲" * 3001)], [3000, 1])
        for size in (True, 0, -1, 1.5):
            with self.assertRaisesRegex(ValueError, "^chunk_size_must_be_positive_integer$"):
                mcs_util.text_chunks(source, size)
