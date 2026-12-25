import unittest
from qtranslate.text_processing import ocr_text_for_translation, restore_ocr_structure, translate_ocr_units


class OCRStructureTests(unittest.TestCase):
    def test_sentences_remain_separate_even_with_ocr_middle_dots(self):
        source = '定制供应链已激活·\n首批食材已送达·\n请查收。'
        prepared = ocr_text_for_translation(source)
        self.assertEqual(source, prepared)
        calls = []
        def translate(text, target_language=None):
            calls.append((text, target_language))
            return ('Пункт ' + str(len(calls)), 'zh', 'ru', 'Yandex')
        result = translate_ocr_units(prepared, translate)
        self.assertEqual('Пункт 1\nПункт 2\nПункт 3', result[0])
        self.assertEqual([None, 'ru', 'ru'], [target for _, target in calls])

    def test_wrapped_sentence_and_paragraph_boundary(self):
        self.assertEqual('The first sentence.\nThe second sentence.\n\nNext paragraph',
            ocr_text_for_translation('The first\nsentence.\nThe second sentence.\n\nNext\nparagraph'))

    def test_empty_block_translation_is_reported(self):
        with self.assertRaises(RuntimeError):
            translate_ocr_units('First.\nSecond.', lambda *args, **kwargs: ('', 'en', 'ru', 'Yandex'))

    def test_ui_list_with_missing_closing_bracket(self):
        source = "【检测对象】\n【营养摄入不足】\n【轻度贫血\n【肠胃功能偏弱】"
        self.assertEqual(source, ocr_text_for_translation(source))
        translated = "[Объект] [Недостаток питания] [Анемия] [Слабая функция ЖКТ]"
        self.assertEqual("[Объект]\n[Недостаток питания]\n[Анемия]\n[Слабая функция ЖКТ]",
                         restore_ocr_structure(source, translated))

    def test_dialogue_stays_joined(self):
        self.assertEqual("WHEW, DON'T THIS CHILL JUST HIT THE SPOT?",
                         ocr_text_for_translation("WHEW,\nDON'T\nTHIS\nCHILL\nJUST HIT\nTHE\nSPOT?"))

    def test_ambiguous_result_is_not_rewritten(self):
        self.assertEqual("Без скобок", restore_ocr_structure("[A]\n[B]", "Без скобок"))
