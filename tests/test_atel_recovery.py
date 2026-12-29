import importlib
import datetime
import json
import sys
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))


def _load_main_with_stubbed_dependencies():
    arxiv_manager = types.ModuleType("arxiv_manager")
    for name in (
        "get_new_arxiv_papers",
        "get_arxiv_papers_for_date",
        "keyword_pre_filter",
        "ai_relevance_check",
        "ai_summarize_short",
    ):
        setattr(arxiv_manager, name, Mock())

    atel_manager = types.ModuleType("atel_manager")
    for name in (
        "get_latest_atel_info_from_rss",
        "fetch_atel_detail",
        "ai_summarize_atel",
    ):
        setattr(atel_manager, name, Mock())

    astronote_manager = types.ModuleType("astronote_manager")
    for name in (
        "get_astronotes_index",
        "fetch_astronote_detail",
        "ai_summarize_astronote",
    ):
        setattr(astronote_manager, name, Mock())

    def _astronote_key(note_id):
        try:
            year, seq = str(note_id).split("-", 1)
            return (int(year), int(seq))
        except (ValueError, AttributeError):
            return (0, 0)

    astronote_manager.astronote_id_key = _astronote_key

    site_generator = types.ModuleType("site_generator")
    for name in (
        "generate_obsidian_note",
        "update_weekly_atel",
        "update_source_atel",
        "update_weekly_astronotes",
        "update_indexes",
    ):
        setattr(site_generator, name, Mock())

    stubs = {
        "arxiv_manager": arxiv_manager,
        "atel_manager": atel_manager,
        "astronote_manager": astronote_manager,
        "site_generator": site_generator,
    }
    with patch.dict(sys.modules, stubs):
        sys.modules.pop("main", None)
        return importlib.import_module("main")


def _detail(atel_id):
    return {
        "id": atel_id,
        "title": f"ATel {atel_id}",
        "date": "28 Jul 2026 UT",
        "content": "content",
        "link": f"https://example.test/{atel_id}",
    }


def _analysis(atel_id):
    return {
        "score": 8,
        "object_name": f"Source {atel_id}",
        "classification": "Other",
        "aliases": [],
        "summary_md": "summary",
    }


class ATelRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.main = _load_main_with_stubbed_dependencies()

    def test_failed_id_is_retried_without_reprocessing_later_successes(self):
        with TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            state_file.write_text('{"last_id": 10}', encoding="utf-8")

            fetch = Mock(side_effect=lambda aid: None if aid == 12 else _detail(aid))
            analyze = Mock(side_effect=lambda item: _analysis(item["id"]))

            with (
                patch.object(self.main, "STATE_FILE", str(state_file)),
                patch.object(self.main, "ATELS_DIR", tmp),
                patch.object(
                    self.main,
                    "get_latest_atel_info_from_rss",
                    return_value={11: object(), 12: object(), 13: object()},
                ),
                patch.object(self.main, "fetch_atel_detail", fetch),
                patch.object(self.main, "ai_summarize_atel", analyze),
                patch.object(self.main.time, "sleep"),
            ):
                self.main.run_atel_task()

            state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(state, {"last_id": 13, "pending_ids": [12]})
            written_ids = [
                item["obj"]["id"]
                for call in self.main.update_weekly_atel.call_args_list
                for item in call.args[0]
            ]
            self.assertEqual(written_ids, [11, 13])

            self.main.update_weekly_atel.reset_mock()
            fetch.reset_mock(side_effect=True)
            fetch.side_effect = lambda aid: _detail(aid)

            with (
                patch.object(self.main, "STATE_FILE", str(state_file)),
                patch.object(self.main, "ATELS_DIR", tmp),
                patch.object(
                    self.main,
                    "get_latest_atel_info_from_rss",
                    return_value={},
                ),
                patch.object(self.main, "fetch_atel_detail", fetch),
                patch.object(self.main, "ai_summarize_atel", analyze),
                patch.object(self.main.time, "sleep"),
            ):
                self.main.run_atel_task()

            state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(state, {"last_id": 13, "pending_ids": []})
            fetch.assert_called_once_with(12)

    def test_source_update_failure_does_not_lose_processed_atel(self):
        with TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            state_file.write_text('{"last_id": 10}', encoding="utf-8")
            notify_file = Path(tmp) / "notify.json"
            with (
                patch.object(self.main, "STATE_FILE", str(state_file)),
                patch.object(self.main, "ATELS_DIR", tmp),
                patch.dict("os.environ", {"ATEL_NOTIFY_FILE": str(notify_file)}),
                patch.object(
                    self.main,
                    "get_latest_atel_info_from_rss",
                    return_value={11: object(), 12: object()},
                ),
                patch.object(
                    self.main,
                    "fetch_atel_detail",
                    side_effect=lambda aid: _detail(aid),
                ),
                patch.object(
                    self.main,
                    "ai_summarize_atel",
                    side_effect=lambda item: _analysis(item["id"]),
                ),
                patch.object(
                    self.main,
                    "update_source_atel",
                    side_effect=RuntimeError("source failed"),
                ),
                patch.object(self.main, "update_indexes"),
                patch.object(self.main.time, "sleep"),
            ):
                self.main.run_atel_task()

            state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(state, {"last_id": 12, "pending_ids": []})
            self.assertEqual(self.main.update_weekly_atel.call_count, 2)
            payload = json.loads(notify_file.read_text(encoding="utf-8"))
            self.assertEqual([item["id"] for item in payload], [11, 12])

    def test_written_atel_skips_ai_processing(self):
        with TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            state_file.write_text('{"last_id": 10}', encoding="utf-8")
            (Path(tmp) / "2026-W31.md").write_text(
                "### [8] | ATel 11: [already](https://example.test/11)\n",
                encoding="utf-8",
            )
            fetch = Mock(side_effect=lambda aid: _detail(aid))
            analyze = Mock(side_effect=lambda item: _analysis(item["id"]))
            with (
                patch.object(self.main, "STATE_FILE", str(state_file)),
                patch.object(self.main, "ATELS_DIR", tmp),
                patch.object(
                    self.main,
                    "get_latest_atel_info_from_rss",
                    return_value={11: object(), 12: object()},
                ),
                patch.object(self.main, "fetch_atel_detail", fetch),
                patch.object(self.main, "ai_summarize_atel", analyze),
                patch.object(self.main, "update_indexes"),
                patch.object(self.main.time, "sleep"),
            ):
                self.main.run_atel_task()

            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(fetch.call_args.args[0], 12)
            self.assertEqual(analyze.call_count, 1)
            state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(state, {"last_id": 12, "pending_ids": []})

    def test_analysis_failure_is_kept_for_retry(self):
        with TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            state_file.write_text('{"last_id": 20}', encoding="utf-8")

            with (
                patch.object(self.main, "STATE_FILE", str(state_file)),
                patch.object(self.main, "ATELS_DIR", tmp),
                patch.object(
                    self.main,
                    "get_latest_atel_info_from_rss",
                    return_value={21: object()},
                ),
                patch.object(
                    self.main,
                    "fetch_atel_detail",
                    return_value=_detail(21),
                ),
                patch.object(self.main, "ai_summarize_atel", return_value=None),
                patch.object(self.main.time, "sleep"),
            ):
                self.main.run_atel_task()

            state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(state, {"last_id": 21, "pending_ids": [21]})
            self.main.update_weekly_atel.assert_not_called()


class AstroNoteTaskTests(unittest.TestCase):
    def setUp(self):
        self.main = _load_main_with_stubbed_dependencies()

    def test_baseline_then_process_new_astronote(self):
        with TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "astronotes_state.json"
            notify_file = Path(tmp) / "notify.json"
            latest = {
                "id": "2026-100",
                "title": "Latest note",
                "link": "https://example.test/2026-100",
                "released": "2026-12-23 09:30:39",
            }
            with (
                patch.object(self.main, "ASTRONOTES_STATE_FILE", str(state_file)),
                patch.object(self.main, "ATELS_DIR", tmp),
                patch.object(self.main, "get_astronotes_index", return_value=[latest]),
                patch.object(self.main, "update_indexes"),
            ):
                self.main.run_astronotes_task()

            state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(state["last_id"], "2026-100")
            self.main.update_weekly_astronotes.assert_not_called()

            new_index = [
                {"id": "2026-101", "title": "New note", "released": "2026-12-24 08:00:00"},
                latest,
            ]
            detail = {
                "id": "2026-101",
                "title": "New note",
                "link": "https://example.test/2026-101",
                "date": "24 Dec 2026 08:00 UTC",
                "released": "2026-12-24 08:00:00",
                "note_type": "Object/s-Data/Analysis",
            }
            analysis = {
                "score": 7,
                "object_name": "MAXI J1820+070",
                "classification": "BHXRB",
                "summary_md": "**简报要点**: new\n**观测短评**: test",
            }
            with (
                patch.object(self.main, "ASTRONOTES_STATE_FILE", str(state_file)),
                patch.object(self.main, "ATELS_DIR", tmp),
                patch.dict("os.environ", {"ATEL_NOTIFY_FILE": str(notify_file)}),
                patch.object(self.main, "get_astronotes_index", return_value=new_index),
                patch.object(self.main, "fetch_astronote_detail", return_value=detail),
                patch.object(self.main, "ai_summarize_astronote", return_value=analysis),
                patch.object(self.main, "update_indexes"),
            ):
                self.main.run_astronotes_task()

            state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(state, {"last_id": "2026-101", "pending_ids": []})
            written = self.main.update_weekly_astronotes.call_args.args[0]
            self.assertEqual(written[0]["obj"]["id"], "2026-101")
            payload = json.loads(notify_file.read_text(encoding="utf-8"))
            self.assertEqual(payload[0]["source"], "TNS AstroNote")
            self.assertEqual(payload[0]["id"], "2026-101")

    def test_unresolved_astronote_is_recorded_without_advancing_last_id(self):
        with TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "astronotes_state.json"
            state_file.write_text(
                '{"last_id": "2026-410", "pending_ids": []}',
                encoding="utf-8",
            )

            def fake_index(max_pages=5, stop_at_id="", unresolved_out=None):
                unresolved_out.append({
                    "fingerprint": "abc123",
                    "title": "AstroNote BAD",
                    "released": "",
                    "raw_url": "",
                    "reason": "no_astronote_id",
                })
                return []

            with (
                patch.object(self.main, "ASTRONOTES_STATE_FILE", str(state_file)),
                patch.object(self.main, "ATELS_DIR", tmp),
                patch.object(self.main, "get_astronotes_index", side_effect=fake_index),
                patch.object(self.main, "update_indexes"),
            ):
                self.main.run_astronotes_task()

            state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(state["last_id"], "2026-410")
            self.assertEqual(len(state["unresolved"]), 1)
            self.assertEqual(state["unresolved"][0]["fingerprint"], "abc123")
            self.assertEqual(state["unresolved"][0]["seen_count"], 1)

    def test_partial_astronote_failure_keeps_success_and_retries_only_failed(self):
        with TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "astronotes_state.json"
            state_file.write_text(
                '{"last_id": "2026-100", "pending_ids": []}',
                encoding="utf-8",
            )
            notify_file = Path(tmp) / "notify.json"
            index = [
                {"id": "2026-102", "title": "Fail first"},
                {"id": "2026-101", "title": "Good"},
                {"id": "2026-100", "title": "Baseline"},
            ]
            detail = {
                "id": "2026-101",
                "title": "Good",
                "link": "https://example.test/2026-101",
                "date": "24 Dec 2026 08:00 UTC",
                "released": "2026-12-24 08:00:00",
                "note_type": "Object/s-Data/Analysis",
            }
            analysis = {
                "score": 7,
                "object_name": "MAXI J1820+070",
                "classification": "BHXRB",
                "summary_md": "**简报要点**: good\n**观测短评**: test",
            }
            fetch = Mock(side_effect=lambda nid: detail if nid == "2026-101" else None)
            summarize = Mock(return_value=analysis)
            with (
                patch.object(self.main, "ASTRONOTES_STATE_FILE", str(state_file)),
                patch.object(self.main, "ATELS_DIR", tmp),
                patch.dict("os.environ", {"ATEL_NOTIFY_FILE": str(notify_file)}),
                patch.object(self.main, "get_astronotes_index", return_value=index),
                patch.object(self.main, "fetch_astronote_detail", fetch),
                patch.object(self.main, "ai_summarize_astronote", summarize),
                patch.object(self.main, "update_indexes"),
            ):
                self.main.run_astronotes_task()

            state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(state["last_id"], "2026-102")
            self.assertEqual(state["pending_ids"], ["2026-102"])
            self.assertEqual(summarize.call_count, 1)
            payload = json.loads(notify_file.read_text(encoding="utf-8"))
            self.assertEqual([item["id"] for item in payload], ["2026-101"])

            # 第二次只重试失败项，不再对成功项调用 AI
            fetch.reset_mock()
            fetch.side_effect = lambda nid: {
                "id": "2026-102",
                "title": "Failed before",
                "link": "https://example.test/2026-102",
                "date": "24 Dec 2026 08:00 UTC",
                "released": "2026-12-24 08:00:00",
                "note_type": "Object/s-Data/Analysis",
            }
            summarize.reset_mock()
            summarize.return_value = analysis
            self.main.update_weekly_astronotes.reset_mock()
            with (
                patch.object(self.main, "ASTRONOTES_STATE_FILE", str(state_file)),
                patch.object(self.main, "ATELS_DIR", tmp),
                patch.dict("os.environ", {"ATEL_NOTIFY_FILE": str(notify_file)}),
                patch.object(self.main, "get_astronotes_index", return_value=index),
                patch.object(self.main, "fetch_astronote_detail", fetch),
                patch.object(self.main, "ai_summarize_astronote", summarize),
                patch.object(self.main, "update_indexes"),
            ):
                self.main.run_astronotes_task()

            self.assertEqual(fetch.call_args.args[0], "2026-102")
            self.assertEqual(summarize.call_count, 1)
            state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(state["pending_ids"], [])


class ArxivFailureIsolationTests(unittest.TestCase):
    def setUp(self):
        self.main = _load_main_with_stubbed_dependencies()

    def test_scoring_exception_does_not_abort_other_papers(self):
        with TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            state_file.write_text('{"processed_ids": []}', encoding="utf-8")
            posts_dir = Path(tmp) / "posts"
            posts_dir.mkdir()
            bad = types.SimpleNamespace(
                title="Bad paper",
                entry_id="https://arxiv.org/abs/2612.00001",
                announcement_date=datetime.date(2026, 12, 23),
            )
            good = types.SimpleNamespace(
                title="Good paper",
                entry_id="https://arxiv.org/abs/2612.00002",
                announcement_date=datetime.date(2026, 12, 23),
            )
            score = Mock(side_effect=[
                RuntimeError("scoring boom"),
                {"score": 3, "one_sentence_summary": "ok", "target_objects": []},
            ])
            with (
                patch.object(self.main, "ARXIV_STATE_FILE", str(state_file)),
                patch.object(self.main, "POSTS_DIR", str(posts_dir)),
                patch.object(self.main, "get_new_arxiv_papers", return_value=[bad, good]),
                patch.object(self.main, "keyword_pre_filter", return_value=[bad, good]),
                patch.object(self.main, "ai_relevance_check", score),
                patch.object(self.main, "generate_obsidian_note") as note,
                patch.object(self.main, "update_indexes"),
                patch.object(self.main.time, "sleep"),
            ):
                self.main.run_arxiv_task()

            self.assertEqual(note.call_count, 1)
            low = note.call_args.args[1]
            self.assertEqual([item["paper"].entry_id for item in low], [good.entry_id])
            state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(state["processed_ids"], [good.entry_id])


class ArxivDateTests(unittest.TestCase):
    def setUp(self):
        self.main = _load_main_with_stubbed_dependencies()

    def test_feed_announcement_date_is_used_by_default(self):
        papers = [
            types.SimpleNamespace(
                announcement_date=datetime.date(2026, 8, 10),
            ),
            types.SimpleNamespace(
                announcement_date=datetime.date(2026, 8, 10),
            ),
        ]
        self.assertEqual(
            self.main._resolve_arxiv_target_date(papers),
            datetime.date(2026, 8, 10),
        )

    def test_explicit_date_overrides_feed_date(self):
        requested = datetime.date(2026, 8, 9)
        papers = [
            types.SimpleNamespace(
                announcement_date=datetime.date(2026, 8, 10),
            )
        ]
        self.assertEqual(
            self.main._resolve_arxiv_target_date(papers, requested),
            requested,
        )

    def test_mixed_feed_dates_are_rejected(self):
        papers = [
            types.SimpleNamespace(
                announcement_date=datetime.date(2026, 8, 9),
            ),
            types.SimpleNamespace(
                announcement_date=datetime.date(2026, 8, 10),
            ),
        ]
        with self.assertRaisesRegex(ValueError, "多个公告日期"):
            self.main._resolve_arxiv_target_date(papers)

    def test_backfill_range_is_inclusive(self):
        self.assertEqual(
            list(
                self.main._iter_date_range(
                    datetime.date(2026, 8, 2),
                    datetime.date(2026, 8, 4),
                )
            ),
            [
                datetime.date(2026, 8, 2),
                datetime.date(2026, 8, 3),
                datetime.date(2026, 8, 4),
            ],
        )

    def test_backfill_skips_existing_daily_file(self):
        with TemporaryDirectory() as tmp:
            existing = Path(tmp) / "Arxiv_Summary_2026-08-02.md"
            existing.write_text("manual", encoding="utf-8")
            with (
                patch.object(self.main, "POSTS_DIR", tmp),
                patch.object(self.main, "run_arxiv_task") as run,
                patch.object(self.main.time, "sleep") as sleep,
            ):
                self.main.run_arxiv_backfill(
                    datetime.date(2026, 8, 2),
                    datetime.date(2026, 8, 4),
                )

            self.assertEqual(
                run.call_args_list,
                [
                    unittest.mock.call(
                        target_date=datetime.date(2026, 8, 3),
                        backfill_date=datetime.date(2026, 8, 3),
                    ),
                    unittest.mock.call(
                        target_date=datetime.date(2026, 8, 4),
                        backfill_date=datetime.date(2026, 8, 4),
                    ),
                ],
            )
            sleep.assert_called_once_with(60)


class ATelIdempotencyTests(unittest.TestCase):
    def test_weekly_file_does_not_duplicate_an_existing_atel(self):
        import site_generator

        item = {"obj": _detail(30), "analysis": _analysis(30)}
        with TemporaryDirectory() as tmp, patch.object(
            site_generator, "ATELS_DIR", tmp
        ):
            site_generator.update_weekly_atel([item])
            site_generator.update_weekly_atel([item])

            weekly = Path(tmp) / "2026-W31.md"
            content = weekly.read_text(encoding="utf-8")
            self.assertEqual(content.count("ATel 30:"), 1)

    def test_source_file_does_not_duplicate_an_existing_atel(self):
        import site_generator

        item = {"obj": _detail(31), "analysis": _analysis(31)}
        with TemporaryDirectory() as tmp:
            atels_dir = Path(tmp)
            source_map = atels_dir / "source_aliases.json"
            with (
                patch.object(site_generator, "ATELS_DIR", str(atels_dir)),
                patch.object(
                    site_generator,
                    "SOURCE_MAP_FILE",
                    str(source_map),
                ),
                patch.object(
                    site_generator,
                    "get_canonical_name",
                    return_value="Source_31",
                ),
            ):
                site_generator.update_source_atel([item])
                site_generator.update_source_atel([item])

            source_file = atels_dir / "sources" / "Source_31.md"
            content = source_file.read_text(encoding="utf-8")
            self.assertEqual(content.count("ATel 31:"), 1)


if __name__ == "__main__":
    unittest.main()
