import os
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
GOOGLE_FONTS = re.compile(rb"fonts\.(?:googleapis|gstatic)\.com", re.I)


class OfflineFontTests(unittest.TestCase):
    def test_source_templates_and_bundles_have_no_google_fonts(self):
        violations = []
        for directory, children, files in os.walk(ROOT):
            children[:] = [name for name in children if name not in {".git", "node_modules", ".venv"}]
            for filename in files:
                path = Path(directory, filename)
                if path.suffix.lower() in {".html", ".css", ".scss", ".vue", ".js", ".jsx",
                                           ".ts", ".tsx", ".jinja", ".jinja2", ".json", ".py"}:
                    if GOOGLE_FONTS.search(path.read_bytes()):
                        violations.append(str(path.relative_to(ROOT)))
        self.assertEqual(sorted(violations), [])
