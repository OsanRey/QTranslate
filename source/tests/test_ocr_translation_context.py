import unittest
from qtranslate.text_processing import ocr_text_for_translation, translate_ocr_units


class OCRContextTests(unittest.TestCase):
    def run_translation(self, text, preserve=True, translated=None):
        calls = []
        def provider(value, target_language=None):
            calls.append((value, target_language))
            return translated or value, 'en', 'ru', 'test'
        result = translate_ocr_units(ocr_text_for_translation(text, preserve), provider)
        return result[0], calls

    def test_user_pay_attention_phrase_keeps_context(self):
        source = "SO,\nARE YOU\nFINALLY\nGONNA PAY\nATTENTION WHEN\nI'M TALKING\nTO YOU,\nPOTTER?~"
        translation = 'Итак, ты наконец будешь обращать внимание, когда я с тобой разговариваю, Поттер?'
        for setting in (True, False):
            result, calls = self.run_translation(source, setting, translation)
            self.assertEqual(len(calls), 1)
            self.assertIn('GONNA PAY ATTENTION WHEN', calls[0][0])
            self.assertEqual(' '.join(result.split()), translation)
            self.assertEqual('\n' in result, setting)

    def test_sentences_share_paragraph_context(self):
        _, calls = self.run_translation('Hello.\nHow are\nyou?')
        self.assertEqual([x[0] for x in calls], ['Hello. How are you?'])

    def test_paragraphs_lists_labels_and_cells_remain_separate(self):
        _, calls = self.run_translation('First\nparagraph\n\n• One\n• Two\nLabel: value\nName\tValue\nLast\nparagraph')
        self.assertEqual([x[0] for x in calls], ['First paragraph','One','Two','Label: value','Name','Value','Last paragraph'])
        self.assertTrue(all(target == 'ru' for _, target in calls[1:]))

    def test_bracket_list_is_not_flattened(self):
        result, calls = self.run_translation('[First]\n[Second]')
        self.assertEqual(result, '[First]\n[Second]')
        self.assertEqual(len(calls), 2)

    def test_blank_lines_preserved(self):
        result, _ = self.run_translation('First\n\n\nSecond')
        self.assertEqual(result, 'First\n\n\nSecond')

    def test_long_word_not_cut_or_duplicated(self):
        result, _ = self.run_translation('a\nb\nc\nd', translated='Сверхдлинноеслово')
        self.assertEqual(result, 'Сверхдлинноеслово')

    def test_cjk_join_has_no_inserted_spaces(self):
        _, calls = self.run_translation('今日は\n暑いですね。')
        self.assertEqual(calls[0][0], '今日は暑いですね。')

    def test_marker_survives_strip(self):
        prepared = ocr_text_for_translation('a\nb', True).strip()
        calls = []
        def provider(text, target_language=None):
            calls.append(text)
            return text, 'en', 'ru', 'test'
        translate_ocr_units(prepared, provider)
        self.assertEqual(calls, ['a b'])

    def test_empty_and_failed_response_not_returned_as_partial(self):
        for result in ('', None):
            with self.assertRaises(RuntimeError):
                translate_ocr_units(ocr_text_for_translation('a\nb', True),
                                    lambda *args, **kw: (result,'en','ru','test'))
