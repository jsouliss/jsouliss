"""The README must point at the cards with absolute URLs.

github.com rewrites relative image paths when it shows the README, but
everything else that renders it (GitHub's API hands the paths out exactly as
written) has to resolve them itself. Many viewers resolve <img src> and
forget <source srcset>, and a browser in dark mode picks the <source>, so a
relative path there shows up as a broken image.

Run from the repository root:

    python3 -m unittest discover -s .github/htb-badge/tests -v
"""

import re
import unittest
from pathlib import Path

README = Path(__file__).resolve().parents[3] / "README.md"

# Any mention of a card file, together with whatever URL or path leads up to it.
CARD_REFERENCE = re.compile(r"""[^\s"'()<>]*htb-badge-(?:dark|light)\.svg""")


class ReadmeCardLinkTests(unittest.TestCase):
    def test_cards_are_referenced_by_absolute_url(self):
        if not README.is_file():
            self.skipTest("no README.md next to .github/")
        references = CARD_REFERENCE.findall(README.read_text(encoding="utf-8"))
        relative = [reference for reference in references if not reference.startswith("https://")]
        self.assertEqual(relative, [], "these card references need a full https:// URL")


if __name__ == "__main__":
    unittest.main()
