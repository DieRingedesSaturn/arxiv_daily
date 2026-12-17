import importlib.util
import sys
import tempfile
import types
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))


def _load_module_with_stubs(module_name: str, filename: str, stubs: dict):
    spec = importlib.util.spec_from_file_location(module_name, SCRIPTS_DIR / filename)
    module = importlib.util.module_from_spec(spec)
    full_stubs = {module_name: module, **stubs}
    with patch.dict(sys.modules, full_stubs):
        spec.loader.exec_module(module)
    return module


def _make_common_stubs(posts_dir: str = "", atels_dir: str = ""):
    fake_logger = types.SimpleNamespace(
        info=lambda *a, **kw: None,
        warning=lambda *a, **kw: None,
        error=lambda *a, **kw: None,
    )
    fake_utils = types.ModuleType("utils")
    fake_utils.logger = fake_logger
    fake_utils.get_iso_week = lambda d: "2026-W51"
    fake_utils.get_canonical_name = lambda raw, aliases, smap: raw
    fake_utils.init_source_map_from_files = lambda d: {}

    fake_config = types.ModuleType("config")
    fake_config.API_PROVIDER = "openai"
    fake_config.GOOGLE_API_KEY = "test-google-key"
    fake_config.OPENAI_API_KEY = "test-openai-key"
    fake_config.OPENAI_BASE_URL = ""
    fake_config.POSTS_DIR = posts_dir
    fake_config.ATELS_DIR = atels_dir
    fake_config.SOURCE_MAP_FILE = ""
    fake_config.ARXIV_CATEGORIES = ["astro-ph.HE"]
    fake_config.SOURCE_CATEGORIES = ["XRB", "Other"]

    return fake_config, fake_utils


class LlmSchemaValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fake_config, fake_utils = _make_common_stubs()
        cls.schemas = _load_module_with_stubs(
            "schemas_under_test",
            "schemas.py",
            {"config": fake_config},
        )
        cls.llm_api = _load_module_with_stubs(
            "llm_api_under_test",
            "llm_api.py",
            {"config": fake_config, "utils": fake_utils},
        )

    def test_missing_required_schema_field_retries_and_succeeds(self):
        responses = iter([
            '{"one_sentence_summary": "缺少分数字段", "target_objects": []}',
            '{"score": 4, "one_sentence_summary": "补充了分数字段", "target_objects": ["Sco X-1"]}',
        ])
        with (
            patch.object(
                self.llm_api,
                "_call_openai_compatible",
                side_effect=lambda **kwargs: next(responses),
            ) as mock_call,
            patch.object(self.llm_api.time, "sleep"),
        ):
            result = self.llm_api.generate_content_with_retry(
                model="test-model",
                contents="prompt",
                schema=self.schemas.PaperEvaluation,
                max_retries=2,
                base_delay=0,
                provider="openai",
            )

        self.assertEqual(mock_call.call_count, 2)
        self.assertEqual(
            result,
            {
                "score": 4,
                "one_sentence_summary": "补充了分数字段",
                "target_objects": ["Sco X-1"],
            },
        )

    def test_persistent_missing_schema_field_raises_validation_error(self):
        with (
            patch.object(
                self.llm_api,
                "_call_openai_compatible",
                return_value='{"one_sentence_summary": "一直缺 score", "target_objects": []}',
            ) as mock_call,
            patch.object(self.llm_api.time, "sleep"),
        ):
            with self.assertRaises(ValidationError):
                self.llm_api.generate_content_with_retry(
                    model="test-model",
                    contents="prompt",
                    schema=self.schemas.PaperEvaluation,
                    max_retries=2,
                    base_delay=0,
                    provider="openai",
                )

        self.assertEqual(mock_call.call_count, 2)


class SiteGeneratorFallbackTests(unittest.TestCase):
    def test_generate_obsidian_note_handles_missing_score_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            posts_dir = str(Path(tmp_dir) / "posts")
            atels_dir = str(Path(tmp_dir) / "atels")
            fake_config, fake_utils = _make_common_stubs(posts_dir=posts_dir, atels_dir=atels_dir)
            site_gen = _load_module_with_stubs(
                "site_generator_under_test",
                "site_generator.py",
                {"config": fake_config, "utils": fake_utils},
            )

            paper_a = types.SimpleNamespace(
                title="Low Score Paper A",
                entry_id="https://arxiv.org/abs/2612.00001",
                authors=[types.SimpleNamespace(name="Alice")],
            )
            paper_b = types.SimpleNamespace(
                title="Low Score Paper B",
                entry_id="https://arxiv.org/abs/2612.00002",
                authors=[types.SimpleNamespace(name="Bob")],
            )
            low_score = [
                {"paper": paper_a, "analysis": {"one_sentence_summary": "缺 score"}},
                {"paper": paper_b, "analysis": {"score": 3}},
            ]

            note_path = site_gen.generate_obsidian_note([], low_score, date(2026, 12, 16))
            self.assertIsNotNone(note_path)
            content = Path(note_path).read_text(encoding="utf-8")
            self.assertIn("**[3]** [Low Score Paper B]", content)
            self.assertIn("**[0]** [Low Score Paper A]", content)


if __name__ == "__main__":
    unittest.main()
