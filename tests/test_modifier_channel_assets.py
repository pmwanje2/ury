"""Both deployed ordering pages must ship their modifier-aware request format."""
import re
import unittest
from pathlib import Path


class ModifierChannelAssets(unittest.TestCase):
    def test_deployed_menu_entry_sends_configured_lines(self):
        app = Path(__file__).resolve().parents[1] / "ury"
        for channel, child_field in (("serve", "custom_parent_line_key"), ("order", "modifier_children")):
            with self.subTest(channel=channel):
                page = (app / "www" / f"{channel}.html").read_text()
                entry = re.search(rf'src="/assets/ury/{channel}/(assets/[^"]+\.js)"', page)
                self.assertIsNotNone(entry)
                script = (app / "public" / channel / entry[1]).read_text()
                for field in ("custom_modifiers_json", child_field):
                    self.assertTrue(field in script, f"{channel} entry lacks {field}")
