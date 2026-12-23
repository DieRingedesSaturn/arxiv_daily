import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import feishu_notify


def _atel(atel_id, score=8):
    return {
        "id": atel_id,
        "title": f"Title {atel_id}",
        "link": f"https://example.test/{atel_id}",
        "date": "15 Dec 2026 UT",
        "score": score,
        "object_name": f"Source {atel_id}",
        "classification": "Other",
        "summary_md": f"Summary {atel_id}",
    }


class FeishuNotifyTests(unittest.TestCase):
    def test_build_card_sorts_by_score_and_contains_summary(self):
        card = feishu_notify.build_card(
            [_atel(1, 5), _atel(2, 9)],
            "https://example.test/site/",
        )
        content = card["elements"][0]["content"]
        self.assertLess(content.index("ATel 2"), content.index("ATel 1"))
        self.assertIn("Summary 2", content)
        self.assertIn("https://example.test/site/atels/", card["elements"][2]["content"])

    def test_build_card_uses_source_label(self):
        item = _atel(3)
        item["source"] = "TNS AstroNote"
        card = feishu_notify.build_card([item])
        self.assertIn("TNS AstroNote 3", card["elements"][0]["content"])

    def test_chunk_atels_splits_by_size(self):
        batches = feishu_notify.chunk_atels([_atel(i) for i in range(7)], size=5)
        self.assertEqual([len(batch) for batch in batches], [5, 2])

    def test_main_skips_when_not_configured(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(feishu_notify.main([]), 0)

    def test_main_sends_chunked_cards_with_auto_chat_id(self):
        with TemporaryDirectory() as tmp:
            notify_file = Path(tmp) / "notify.json"
            notify_file.write_text(
                json.dumps([_atel(i) for i in range(6)]),
                encoding="utf-8",
            )
            env = {
                "FEISHU_APP_ID": "app-id",
                "FEISHU_APP_SECRET": "app-secret",
            }
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(feishu_notify, "get_tenant_access_token", return_value="token") as token,
                patch.object(feishu_notify, "resolve_chat_id", return_value="auto-chat-id") as resolve,
                patch.object(feishu_notify, "send_card") as send_card,
            ):
                self.assertEqual(feishu_notify.main(["--file", str(notify_file)]), 0)

            token.assert_called_once_with("app-id", "app-secret")
            resolve.assert_called_once_with("token", "")
            self.assertEqual(send_card.call_count, 2)
            self.assertEqual(send_card.call_args_list[0].args[1], "auto-chat-id")

    def test_resolve_chat_id_uses_only_chat(self):
        with patch.object(
            feishu_notify,
            "list_bot_chats",
            return_value=[{"chat_id": "oc_1", "name": "group"}],
        ):
            self.assertEqual(feishu_notify.resolve_chat_id("token"), "oc_1")

    def test_resolve_chat_id_matches_chat_name(self):
        chats = [
            {"chat_id": "oc_1", "name": "group-a"},
            {"chat_id": "oc_2", "name": "group-b"},
        ]
        with patch.object(feishu_notify, "list_bot_chats", return_value=chats):
            self.assertEqual(feishu_notify.resolve_chat_id("token", "group-b"), "oc_2")
            with self.assertRaisesRegex(RuntimeError, "多个群"):
                feishu_notify.resolve_chat_id("token")

    def test_main_test_mode_does_not_need_notify_file(self):
        env = {
            "FEISHU_APP_ID": "app-id",
            "FEISHU_APP_SECRET": "app-secret",
            "FEISHU_CHAT_ID": "chat-id",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(feishu_notify, "get_tenant_access_token", return_value="token"),
            patch.object(feishu_notify, "send_card") as send_card,
        ):
            self.assertEqual(feishu_notify.main(["--test"]), 0)

        send_card.assert_called_once()
        self.assertIn("飞书机器人推送测试", str(send_card.call_args.args[2]))

    def test_main_rejects_incomplete_configuration(self):
        with TemporaryDirectory() as tmp:
            notify_file = Path(tmp) / "notify.json"
            notify_file.write_text("[]", encoding="utf-8")
            with (
                patch.dict(os.environ, {"FEISHU_APP_ID": "app-id"}, clear=True),
                self.assertRaisesRegex(RuntimeError, "配置不完整"),
            ):
                feishu_notify.main(["--file", str(notify_file)])


if __name__ == "__main__":
    unittest.main()
