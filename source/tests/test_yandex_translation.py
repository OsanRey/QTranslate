import ast
from pathlib import Path
import re
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from qtranslate import yandex_tags, yandex_web


class YandexTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "main.pyw"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {"split_yandex_text", "yandex_translate", "yandex_web_url"}
        tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                     and node.name in names]
        self.http = Mock()
        scope = dict(requests=self.http, re=re, yandex_web=yandex_web, yandex_tags=yandex_tags)
        exec(compile(tree, str(path), "exec"), scope)
        self.translate = scope["yandex_translate"]
        self.url = scope["yandex_web_url"]
        self.split = scope["split_yandex_text"]

    def test_long_selection_preserves_tail_and_whitespace(self):
        self.http.post.side_effect = lambda *args, **kw: Mock(
            json=lambda: {"code": 200, "text": [kw["data"]["text"].upper()]})
        text = "  " + ("A complete sentence. \r\nAnother sentence.  " * 300) + "End."
        self.assertEqual(self.translate(text, "ru", "en"), text.upper())
        self.assertTrue(all(len(part) <= 1500 for part in self.split(text)))
        self.assertEqual("".join(self.split("a" * 10500)), "a" * 10500)

    def test_sentence_boundary_preferred(self):
        sentence = "Some words " * 85 + "here. "
        self.assertEqual(list(self.split(sentence * 2)), [sentence, sentence])

    def test_terminal_separator_only(self):
        self.http.post.return_value.json.return_value = {"code": 200, "text": ["Ответ."]}
        self.assertEqual(self.translate("First., second.,", "ru", "en"), "Ответ.")
        self.assertEqual(self.http.post.call_args.kwargs["data"]["text"], "First., second.")

    def test_empty_result_is_an_error(self):
        self.http.post.return_value.json.return_value = {"code": 200, "text": [" "]}
        with self.assertRaises(RuntimeError):
            self.translate("Text", "ru", "en")

    def test_tag_prefix_keeps_separators_and_caption_context(self):
        self.http.post.side_effect = [
            Mock(json=lambda: {"code": 200, "text": ["1 девушка", "Тога Химико", "форма"]}),
            Mock(json=lambda: {"code": 200, "text": ["Утром, когда рассвело, пошёл дождь."]}),
        ]
        text = "  1girl, toga himiko,  uniform. In the morning, at dawn, it rained.,"
        self.assertEqual(self.translate(text, "ru", "en"),
                         "  1 девушка, Тога Химико,  форма. Утром, когда рассвело, пошёл дождь.")
        self.assertEqual([call.kwargs["data"]["text"] for call in self.http.post.call_args_list],
                         [["1girl", "toga himiko", "uniform"], "In the morning, at dawn, it rained."])

    def test_tag_batch_and_trailing_comma(self):
        self.http.post.side_effect = lambda *args, **kw: Mock(
            json=lambda: {"code": 200, "text": kw["data"]["text"]})
        text = "2cats," + " white fur,\t" * 32
        self.assertEqual(self.translate(text, "ru", "en"), text)
        self.assertEqual(self.http.post.call_count, 2)

    def test_incomplete_tag_batch_is_not_displayed(self):
        self.http.post.return_value.json.return_value = {"code": 200, "text": ["Кошки"]}
        with self.assertRaises(RuntimeError):
            self.translate("2cats, garden, spring", "ru", "en")

    def test_prose_with_commas_is_one_request(self):
        text = "At noon, after lunch, we left, tired but happy."
        self.http.post.return_value.json.return_value = {"code": 200, "text": ["Ответ."]}
        self.assertEqual(self.translate(text, "ru", "en"), "Ответ.")
        self.assertEqual(self.http.post.call_args.kwargs["data"]["text"], text)

    def test_web_link_round_trip(self):
        text = "Текст & #1 + 2.,"
        url = urlsplit(self.url(text, "ru", "en"))
        self.assertEqual(url.netloc, "translate.yandex.ru")
        self.assertEqual(parse_qs(url.query), {
            "source_lang": ["ru"], "target_lang": ["en"], "text": [text]})
        self.assertFalse(self.url(text * 300, "ru", "en"))

    def test_qualified_name_and_repeated_identifier_in_caption(self):
        text = (r"misty \(73fox\), garden, child, aged down, oversized shirt. "
                "Misty (73fox), an aged down child, wears an oversized shirt. "
                "They see Misty (73fox).")
        self.http.post.side_effect = [
            Mock(json=lambda: {"code": 200, "text": ["сад", "ребёнок"]}),
            Mock(json=lambda: {"code": 200, "text": ["Мисти (QTX0000) и Мисти (QTX0001)."]}),
        ]
        result = self.translate(text, "ru", "en")
        self.assertEqual(result, "misty (73fox), сад, ребёнок, персонаж в более "
                         "юном возрасте, свободная рубашка. Мисти (73fox) и Мисти (73fox).")
        caption = self.http.post.call_args.kwargs["data"]["text"]
        self.assertIn("a child portrayed at a younger age", caption)
        self.assertIn("loose-fitting shirt", caption)
        self.assertNotIn("73fox", caption)

    def test_corrupt_marker_retries_without_identifier(self):
        self.http.post.side_effect = [
            Mock(json=lambda: {"code": 200, "text": ["Ошибка (73 года)"]}),
            Mock(json=lambda: {"code": 200, "text": ["Автор", "вернулся."]}),
        ]
        result = self.translate("Author (73fox) returned.", "ru", "en")
        self.assertEqual(result, "Автор (73fox) вернулся.")

    def test_no_ru_glossary_for_other_targets(self):
        self.http.post.return_value.json.return_value = {"code": 200, "text": ["jung", "Garten"]}
        self.assertEqual(self.translate("Misty (73fox), aged down, garden", "de", "en"),
                         "Misty (73fox), jung, Garten")

    def test_ordinary_parentheses_and_prose_are_untouched(self):
        text = "A child (age 10) wears an oversized shirt in the play (2025)."
        self.http.post.return_value.json.return_value = {"code": 200, "text": ["Ответ."]}
        self.translate(text, "ru", "en")
        self.assertEqual(self.http.post.call_args.kwargs["data"]["text"], text)
