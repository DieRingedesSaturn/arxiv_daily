import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest.mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import astronote_manager
import main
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


TINYFISH_INDEX_TEXT = """
Showing results 1 to 50 out of 2,533

AstroNote 2026-411

Type: Announcement-General

Released: 2026-12-28 19:20:14

Guidelines for the submission of discovery (AT) reports to the TNS

Ofer Yaron, Avishay Gal-Yam (WIS)

Source Group: None

Abstract is truncated here…

AstroNote 2026-410

Type: Object/s-Data/Analysis

Released: 2026-12-28 14:33:52

ePESSTO+ spectroscopic classification of optical transients

N. Ihanec (ING), J. Majumdar (Warsaw)

Source Group: ePESSTO+

Keywords: Spectroscopy, Transient, Supernova

Related Objects:

See object 2026apjr [ASASSN-26go]

See object 2026apsn [ZTF24abchgxv]

AstroNote BAD-HEADING
"""

TINYFISH_DETAIL_TEXT = """
DRAFT

2026-12-23 09:30:39

Type: Object/s-Discovery/Classification

Bibcode: 2026TNSAN.404....1P

Independent discoveries of JWST-identified Supernova candidates

Authors: V. Petrecca (INAF-OACn), F. Poidevin (IAC)

Source Group: Euclid STSWG

Keywords: Transient, Supernova

Abstract:

We report the independent discovery of 42 supernova candidates.

The candidates were identified using difference image analysis.

Related Objects:

| Catalog | Name | Reported RA | Reported DEC |
| --- | --- | --- | --- |
| TNS | 2025xcm | 17:54:15.461 | +65:09:55.52 |
| TNS | 2025xco | 17:53:52.319 | +65:11:40.96 |

Related Files:

| File | Comments |
| --- | --- |
| photometry.txt | test file |

## Comments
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

    def test_parse_tinyfish_index_and_unresolved(self):
        unresolved = []
        notes = astronote_manager.parse_astronote_index_text(
            TINYFISH_INDEX_TEXT,
            links=None,
            unresolved_out=unresolved,
        )
        self.assertEqual([n["id"] for n in notes], ["2026-411", "2026-410"])
        self.assertEqual(notes[0]["note_type"], "Announcement-General")
        self.assertEqual(notes[0]["released"], "2026-12-28 19:20:14")
        self.assertEqual(notes[1]["source_group"], "ePESSTO+")
        self.assertEqual(notes[1]["related_objects"], ["2026apjr [ASASSN-26go]", "2026apsn [ZTF24abchgxv]"])
        self.assertEqual(len(unresolved), 1)
        self.assertEqual(unresolved[0]["reason"], "no_astronote_id")

    def test_parse_tinyfish_detail(self):
        note = astronote_manager.parse_astronote_detail_text(
            TINYFISH_DETAIL_TEXT,
            "2026-404",
        )
        self.assertEqual(note["date"], "23 Dec 2026 09:30 UTC")
        self.assertEqual(note["title"], "Independent discoveries of JWST-identified Supernova candidates")
        self.assertEqual(note["authors"], "V. Petrecca (INAF-OACn), F. Poidevin (IAC)")
        self.assertEqual(note["keywords"], ["Transient", "Supernova"])
        self.assertIn("42 supernova candidates", note["abstract"])
        self.assertIn("difference image analysis", note["abstract"])
        self.assertEqual(note["related_objects"], ["2025xcm", "2025xco"])

    def test_tinyfish_sidebar_does_not_stop_pagination(self):
        pages = [
            {"text": "AstroNote 2026-413\n## Most Viewed\nAstroNote 2020-70",
             "links": ["/astronotes/astronote/2020-70"]},
            {"text": "AstroNote 2026-412\nAstroNote 2026-411\n"
                     "## Recent Released Tools\nAstroNote 2026-315"},
        ]
        unresolved = []
        with (
            patch.object(astronote_manager, "TINYFISH_API_KEY", "test-key"),
            patch.object(astronote_manager, "_fetch_tinyfish", side_effect=pages) as fetch,
        ):
            notes = astronote_manager.get_astronotes_index(
                stop_at_id="2026-411", unresolved_out=unresolved,
            )
        self.assertEqual(fetch.call_count, 2)
        self.assertTrue(fetch.call_args.args[0].endswith("?page=1"))
        self.assertEqual([item["id"] for item in notes], ["2026-413", "2026-412", "2026-411"])
        self.assertEqual(unresolved, [])

    def test_partial_pagination_reports_gap(self):
        unresolved = []
        with (
            patch.object(astronote_manager, "TINYFISH_API_KEY", "test-key"),
            patch.object(astronote_manager, "_fetch_tinyfish",
                         side_effect=[{"text": "AstroNote 2026-413"}, None]),
        ):
            notes = astronote_manager.get_astronotes_index(
                stop_at_id="2026-411", unresolved_out=unresolved,
            )
        self.assertEqual([item["id"] for item in notes], ["2026-413"])
        self.assertEqual(unresolved[0]["reason"], "incomplete_pagination")

    def test_mixed_headings_recover_only_matching_links(self):
        unresolved = []
        notes = astronote_manager.parse_astronote_index_text(
            "AstroNote 2026-414\n[AstroNote BAD](/astronotes/astronote/2026-413)\n"
            "AstroNote BAD\nRecovered title\nAstroNote 2026-411\n"
            "## Most Viewed\nAstroNote 2020-70",
            links=["https://www.wis-tns.org/astronotes/astronote/2026-412",
                   "/astronotes/astronote/2020-70", "/astronotes/astronote/2026-378"],
            unresolved_out=unresolved,
        )
        self.assertEqual([n["id"] for n in notes], ["2026-414", "2026-413", "2026-412", "2026-411"])
        self.assertEqual(notes[2]["title"], "Recovered title")
        self.assertEqual(unresolved, [])

    def test_ambiguous_links_do_not_fill_missing_heading(self):
        unresolved = []
        notes = astronote_manager.parse_astronote_index_text(
            "AstroNote 2026-414\nAstroNote BAD\nAstroNote 2026-411",
            links=["/astronotes/astronote/2026-412", "/astronotes/astronote/2026-413"],
            unresolved_out=unresolved,
        )
        self.assertEqual([n["id"] for n in notes], ["2026-414", "2026-411"])
        self.assertEqual(unresolved[0]["reason"], "no_astronote_id")

    def test_only_adjacent_link_can_recover_last_heading(self):
        for links, expected in (
            (["/astronotes/astronote/2020-70"], ["2026-413"]),
            (["/astronotes/astronote/2020-70", "/astronotes/astronote/2026-412"],
             ["2026-413", "2026-412"]),
        ):
            with self.subTest(links=links):
                unresolved = []
                notes = astronote_manager.parse_astronote_index_text(
                    "AstroNote 2026-413\nAstroNote BAD", links, unresolved,
                )
                self.assertEqual([n["id"] for n in notes], expected)
                self.assertEqual(len(unresolved), 2 - len(expected))

    def test_detect_missing_row_without_heading(self):
        unresolved = []
        astronote_manager.parse_astronote_index_text(
            "Showing results 1 to 3 out of 300\nAstroNote 2026-413\nAstroNote 2026-411",
            unresolved_out=unresolved,
        )
        self.assertEqual(unresolved[0]["reason"], "incomplete_index")

    def test_reject_invalid_tinyfish_detail(self):
        for text in (
            "403 Forbidden\nAccess denied", "Please sign in", TINYFISH_INDEX_TEXT,
            TINYFISH_DETAIL_TEXT.replace("2026-12-23", "2026-02-31"),
            TINYFISH_DETAIL_TEXT.replace("V. Petrecca (INAF-OACn), F. Poidevin (IAC)", ""),
            TINYFISH_DETAIL_TEXT.replace("Independent discoveries of JWST-identified Supernova candidates", ""),
            TINYFISH_DETAIL_TEXT.split("Abstract:")[0] + "Abstract:\n\nRelated Objects:\n| TNS | foo |",
        ):
            with self.subTest(text=text):
                self.assertIsNone(astronote_manager.parse_astronote_detail_text(text, "2026-404"))

    def test_fetch_tinyfish_parses_api_response(self):
        response = unittest.mock.Mock()
        response.status_code = 200
        response.json.return_value = {
            "results": [
                {
                    "url": "https://www.wis-tns.org/astronotes",
                    "text": TINYFISH_INDEX_TEXT,
                    "links": [],
                }
            ]
        }
        with (
            patch.object(astronote_manager, "TINYFISH_API_KEY", "test-key"),
            patch.object(astronote_manager.requests, "post", return_value=response) as post,
        ):
            item = astronote_manager._fetch_tinyfish("https://www.wis-tns.org/astronotes")

        self.assertIn("AstroNote 2026-411", item["text"])
        self.assertEqual(post.call_args.kwargs["headers"]["X-API-Key"], "test-key")
        self.assertEqual(post.call_args.kwargs["json"]["ttl"], 0)
        self.assertTrue(post.call_args.kwargs["json"]["links"])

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


class AstroNoteSyncTests(unittest.TestCase):
    def test_rescan_missing_id_and_retry_invalid_detail_without_duplicates(self):
        partial = {"text": "AstroNote 2026-405\nAstroNote BAD\nAstroNote 2026-403"}
        complete = {"text": partial["text"].replace("BAD", "2026-404")}
        responses = [
            partial, {"text": TINYFISH_DETAIL_TEXT.replace(".404.", ".405.")},
            complete, {"text": "403 Forbidden\nAccess denied"},
            complete, {"text": TINYFISH_DETAIL_TEXT},
        ]
        with TemporaryDirectory() as tmp:
            state = Path(tmp) / "astronotes_state.json"
            notify = Path(tmp) / "notify.json"
            weekly = Path(tmp) / "2026-W52.md"
            state.write_text('{"last_id":"2026-403", "pending_ids":[]}', encoding="utf-8")
            with (
                patch.object(main, "ASTRONOTES_STATE_FILE", str(state)),
                patch.object(main, "ATELS_DIR", tmp),
                patch.object(site_generator, "ATELS_DIR", tmp),
                patch.dict("os.environ", {"ATEL_NOTIFY_FILE": str(notify)}),
                patch.object(astronote_manager, "TINYFISH_API_KEY", "test-key"),
                patch.object(astronote_manager, "_fetch_tinyfish", side_effect=responses),
                patch.object(main, "ai_summarize_astronote",
                             return_value={"score": 7, "summary_md": "test"}) as analyze,
                patch.object(main, "update_indexes"),
            ):
                main.run_astronotes_task()
                self.assertEqual(json.loads(state.read_text())["last_id"], "2026-403")
                self.assertIn("TNS AstroNote 2026-405:", weekly.read_text())

                main.run_astronotes_task()
                self.assertEqual(json.loads(state.read_text())["pending_ids"], ["2026-404"])
                self.assertEqual(analyze.call_count, 1)
                self.assertNotIn("2026-404", weekly.read_text())
                self.assertEqual([n["id"] for n in json.loads(notify.read_text())], ["2026-405"])

                main.run_astronotes_task()
                final = json.loads(state.read_text())
                self.assertEqual(final["last_id"], "2026-405")
                self.assertEqual(final["pending_ids"], [])
                self.assertEqual([c.args[0]["id"] for c in analyze.call_args_list],
                                 ["2026-405", "2026-404"])
                for note_id in ("2026-404", "2026-405"):
                    self.assertEqual(weekly.read_text().count(f"TNS AstroNote {note_id}:"), 1)
                self.assertEqual([n["id"] for n in json.loads(notify.read_text())],
                                 ["2026-405", "2026-404"])

    def test_incomplete_first_page_defers_baseline(self):
        incomplete = {"text": "AstroNote 2026-405\nAstroNote BAD"}
        complete = {"text": "AstroNote 2026-405\nAstroNote 2026-404"}
        with (
            TemporaryDirectory() as tmp,
            patch.object(main, "ATELS_DIR", tmp),
            patch.object(main, "ASTRONOTES_STATE_FILE", str(Path(tmp) / "state.json")),
            patch.object(astronote_manager, "TINYFISH_API_KEY", "test-key"),
            patch.object(astronote_manager, "_fetch_tinyfish",
                         side_effect=[incomplete, incomplete, complete]),
            patch.object(main, "fetch_astronote_detail") as detail,
        ):
            state = Path(tmp) / "state.json"
            main.run_astronotes_task()
            main.run_astronotes_task()
            self.assertEqual(json.loads(state.read_text())["last_id"], "")
            self.assertEqual(json.loads(state.read_text())["unresolved"][0]["seen_count"], 2)
            main.run_astronotes_task()
            self.assertEqual(json.loads(state.read_text())["last_id"], "2026-405")
            detail.assert_not_called()


if __name__ == "__main__":
    unittest.main()
