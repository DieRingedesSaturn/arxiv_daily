import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import astronote_manager
import site_generator


INDEX_HTML = """
<div id="note-2026-100" class="note note-2026-100 clearfix note-public" note-id="2026-100">
  <div class="note-top-param note-id">
    <a href="https://www.wis-tns.org/astronotes/astronote/2026-100" class="note-link">AstroNote 2026-100</a>
  </div>
  <div class="note-top-param type">
    <a href="https://www.wis-tns.org/astronotes?note_typeid%5B%5D=11">Object/s-Data/Analysis</a>
  </div>
  <div class="note-top-param latmodified"><span class="note-lastmodified">2026-12-23 09:30:39</span></div>
  <div class="note-title">Test AstroNote title</div>
  <div class="note-coauthors">A. Author (Institute)</div>
  <div class="note-keywords"><span class="field-title">Source Group: </span><a class="link-groupid">Test Group</a></div>
  <div class="note-keywords"><span class="field-title">Keywords: </span><a class="link-keyword">AGN</a>, <a class="link-keyword">Black Hole</a></div>
  <div class="object-wrapper"><a class="object-tooltip-link">MAXI J1820+070</a></div>
</div>
<div id="note-2026-99" class="note note-2026-99 clearfix note-public" note-id="2026-99">
  <div class="note-top-param note-id"><a class="note-link" href="https://www.wis-tns.org/astronotes/astronote/2026-99">AstroNote 2026-99</a></div>
  <div class="note-title">Older note</div>
</div>
"""

DETAIL_HTML = """
<div class="page-note-wrapper note-public">
  <div class="page-note-top">
    <div class="note-date">2026-12-23 09:30:39</div>
    <div class="note-type"><span class="note-top-title">Type:</span> Object/s-Data/Analysis</div>
    <div class="note-title">Test AstroNote title</div>
    <div class="note-coauthors"><span class="note-top-title">Authors:</span> A. Author (Institute)</div>
    <div class="note-groupid"><span class="note-top-title">Source Group:</span> Test Group</div>
    <div class="note-keywords"><span class="note-top-title">Keywords:</span> <a class="link-keyword">AGN</a>, <a class="link-keyword">Black Hole</a></div>
  </div>
  <div class="note-abstract"><span class="note-top-title">Abstract:</span><div class="abstract-wraapper">Short abstract.</div></div>
  <div class="note-body">Full body text.</div>
  <div class="page-note-objects"><a class="link-object">See object MAXI J1820+070</a></div>
</div>
"""


class AstroNoteParsingTests(unittest.TestCase):
    def test_id_key_orders_numerically(self):
        self.assertLess(
            astronote_manager.astronote_id_key("2026-99"),
            astronote_manager.astronote_id_key("2026-100"),
        )

    def test_parse_index(self):
        notes = astronote_manager.parse_astronote_index(INDEX_HTML)
        self.assertEqual([n["id"] for n in notes], ["2026-100", "2026-99"])
        first = notes[0]
        self.assertEqual(first["title"], "Test AstroNote title")
        self.assertEqual(first["source_group"], "Test Group")
        self.assertEqual(first["keywords"], ["AGN", "Black Hole"])
        self.assertEqual(first["related_objects"], ["MAXI J1820+070"])

    def test_parse_detail(self):
        note = astronote_manager.parse_astronote_detail(DETAIL_HTML, "2026-100")
        self.assertEqual(note["date"], "23 Dec 2026 09:30 UTC")
        self.assertEqual(note["note_type"], "Object/s-Data/Analysis")
        self.assertEqual(note["authors"], "A. Author (Institute)")
        self.assertEqual(note["abstract"], "Short abstract.")
        self.assertIn("Full body text.", note["body"])
        self.assertIn("MAXI J1820+070", note["related_objects"])
        self.assertIn("Test AstroNote title", note["content"])

    def test_weekly_astronote_write_and_idempotency(self):
        item = {
            "obj": {
                "id": "2026-100",
                "title": "Test AstroNote title",
                "link": "https://www.wis-tns.org/astronotes/astronote/2026-100",
                "date": "23 Dec 2026 09:30 UTC",
                "released": "2026-12-23 09:30:39",
                "note_type": "Object/s-Data/Analysis",
            },
            "analysis": {
                "score": 8,
                "object_name": "MAXI J1820+070",
                "classification": "BHXRB",
                "summary_md": "**简报要点**: test\n**观测短评**: test",
            },
        }
        with TemporaryDirectory() as tmp, patch.object(site_generator, "ATELS_DIR", tmp):
            site_generator.update_weekly_astronotes([item])
            site_generator.update_weekly_astronotes([item])
            weekly = Path(tmp) / "2026-W52.md"
            content = weekly.read_text(encoding="utf-8")
            self.assertEqual(content.count("TNS AstroNote 2026-100:"), 1)
            self.assertIn("TNS AstroNote 2026-100", content)


if __name__ == "__main__":
    unittest.main()
