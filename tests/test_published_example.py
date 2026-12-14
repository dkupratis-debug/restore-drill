"""Keep the published example honest by exercising the actual CLI."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PublishedExample(unittest.TestCase):
    def invoke(self, code, *args):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "restore_drill", *args],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, code)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def test_equal_counts_do_not_prove_a_restore(self):
        with tempfile.TemporaryDirectory() as temp:
            manifest = Path(temp) / "manifest.json"
            baseline, altered = "examples/baseline", "examples/altered"
            for folder in (baseline, altered):
                self.assertEqual(sum(p.is_file() for p in (ROOT / folder).rglob("*")), 3)
            self.assertEqual(self.invoke(0, "snapshot", baseline, manifest)["files"], 3)
            self.assertEqual(self.invoke(0, "verify", baseline, manifest)["status"], "match")
            report = self.invoke(1, "verify", altered, manifest)
            self.assertEqual(report, json.loads((ROOT / "examples/report.json").read_bytes()))
            self.assertEqual(self.invoke(2, "snapshot", baseline, manifest)["status"], "incomplete")
