import ast
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from qtranslate import yandex_web
from qtranslate.text_processing import ocr_text_for_translation, translate_ocr_units


class WebTranslationTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "main.pyw"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {"perform_translation", "text_for_translation_service"}
        tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
        self.app = SimpleNamespace(target_language="ru", translator_engine="Yandex")
        self.api = Mock(return_value="Через API")
        scope = dict(app=self.app, re=re, yandex_web=yandex_web, yandex_translate=self.api,
                     resolve_translation_direction=lambda text, target: ("en", target),
                     yandex_detect_language=lambda text: "en")
        exec(compile(tree, str(path), "exec"), scope)
        self.translate = scope["perform_translation"]

    def test_site_receives_original_selection(self):
        for text in ("2cats, garden, trees. A sentence.,", "green_eyes", "word " * 600):
            with patch.object(yandex_web, "translate", return_value="С сайта") as site:
                self.assertEqual(self.translate(text), ("С сайта", "en", "ru", "Yandex · сайт"))
                site.assert_called_once_with(text, "en", "ru")
        self.api.assert_not_called()

    def test_api_fallback_is_visible_and_fast_mode_skips_browser(self):
        with patch.object(yandex_web, "translate", side_effect=yandex_web.SiteUnavailable) as site:
            self.assertEqual(self.translate("text")[-1], "Yandex · резерв API")
            self.app.translator_engine = "Yandex API"
            self.assertEqual(self.translate("text")[-1], "Yandex · API")
            site.assert_called_once()
        self.assertEqual(self.api.call_count, 2)

    def test_ocr_blocks_reach_website_for_both_directions_of_control(self):
        for preserve in (False, True):
            for target in (None, "ru"):
                prepared = ocr_text_for_translation("The train arrives\nin the morning.", preserve)
                with patch.object(yandex_web, "translate", return_value="Поезд прибывает утром.") as site:
                    result = translate_ocr_units(prepared, self.translate, target)
                    site.assert_called_once_with("The train arrives in the morning.", "en", "ru")
                    self.assertEqual(" ".join(result[0].split()), "Поезд прибывает утром.")
                    self.assertEqual(result[-1], "Yandex · сайт")

    def test_wait_for_matching_input_and_stable_visible_output(self):
        page = Mock(url=yandex_web.page_url("a & b", "en", "ru"))
        original, translated = Mock(), Mock()
        page.locator.side_effect = [original, translated]
        original.first.inner_text.side_effect = ["other", "a & b", "a & b", "a & b"]
        translated.first.inner_text.side_effect = ["", "а и б", "а и б"]
        self.assertEqual(yandex_web._read_page(page, "a & b", "en", "ru"), "а и б")
        query = parse_qs(urlsplit(page.goto.call_args.args[0]).query)
        self.assertEqual(query, {"source_lang": ["en"], "target_lang": ["ru"], "text": ["a & b"]})

    def test_no_result_from_verification_page(self):
        page = Mock(url="https://yandex.ru/showcaptcha")
        with patch.object(yandex_web, "monotonic", side_effect=[0, 1, 11]):
            with self.assertRaises(yandex_web.SiteUnavailable):
                yandex_web._read_page(page, "test", "en", "ru")
        page.locator.return_value.first.inner_text.assert_not_called()

    def test_reuse_waits_for_empty_output_before_typing(self):
        page = Mock(url=yandex_web.page_url("old", "en", "ru"))
        original, translated = Mock(), Mock()
        page.locator.side_effect = [original, translated]
        page.get_by_role.return_value.count.return_value = 0
        original.first.inner_text.side_effect = ["old", "", "", "new", "new"]
        translated.first.inner_text.side_effect = ["старый", "", "новый", "новый"]
        result = yandex_web._read_page(page, "new", "en", "ru", reuse=True)
        self.assertEqual(result, "новый")
        page.keyboard.insert_text.assert_called_once_with("new")
        page.goto.assert_not_called()

    def test_reuse_refuses_unexpected_destination(self):
        for url in ("https://yandex.ru/showcaptcha", yandex_web.page_url("old", "ru", "en")):
            page = Mock(url=url)
            with self.assertRaises(yandex_web.SiteUnavailable):
                yandex_web._read_page(page, "new", "en", "ru", reuse=True)
            page.keyboard.insert_text.assert_not_called()

    def test_stuck_previous_translation_is_not_returned(self):
        page = Mock(url=yandex_web.page_url("old", "en", "ru"))
        page.locator.return_value.first.inner_text.return_value = "old"
        with patch.object(yandex_web, "monotonic", side_effect=[0, 2]):
            with self.assertRaises(yandex_web.SiteUnavailable):
                yandex_web._read_page(page, "new", "en", "ru", reuse=True)
        page.keyboard.insert_text.assert_not_called()

    def test_long_text_does_not_get_truncated_by_site(self):
        with self.assertRaises(yandex_web.SiteUnavailable):
            yandex_web.translate("x" * 10001, "en", "ru")

    def test_worker_reuses_only_matching_pairs_and_reloads_failed_page(self):
        browser = Mock()
        first, reverse, replacement = Mock(), Mock(), Mock()
        browser.new_page.side_effect = [first, reverse, replacement]
        with patch.object(yandex_web, "_launch", return_value=browser), patch.object(
            yandex_web, "_read_page",
            side_effect=["", "один", "two", RuntimeError("page closed"), "три"],
        ) as read:
            try:
                yandex_web.warm_up("ru")
                self.assertEqual(yandex_web.translate("one", "en", "ru"), "один")
                self.assertEqual(yandex_web.translate("два", "ru", "en"), "two")
                self.assertEqual(yandex_web.translate("three", "en", "ru"), "три")
            finally:
                yandex_web.close()
        self.assertEqual([call.args[0] for call in read.call_args_list],
                         [first, first, reverse, first, replacement])
        self.assertEqual([call.kwargs.get("reuse", False) for call in read.call_args_list],
                         [False, True, False, True, False])
        first.close.assert_called_once()
