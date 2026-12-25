import ast
from pathlib import Path
import re
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs, urlencode, urlsplit


class YandexTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "main.pyw"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {"split_yandex_text", "yandex_translate", "yandex_web_url"}
        tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                     and node.name in names]
        self.http = Mock()
        scope = dict(requests=self.http, re=re, urlencode=urlencode)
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
