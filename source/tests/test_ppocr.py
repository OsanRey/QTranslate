import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from qtranslate.ppocr import Candidate, RecognizerRegistry, evaluate_candidates, script_counts


def candidate(text, score, model):
    return Candidate(text, score, model, script_counts(text))


class CandidateTests(unittest.TestCase):
    def test_scripts_include_hangul_kana_extended_cyrillic_and_accents(self):
        counts = script_counts('안녕 ᄀ ㄱ 日本語 カナ привет ґ café 123 []')
        self.assertEqual(counts['HANGUL'], 4)
        self.assertEqual(counts['CJK'], 5)
        self.assertEqual(counts['CYRILLIC'], 7)
        self.assertEqual(counts['LATIN'], 4)

    def test_cjk_does_not_automatically_win(self):
        rows = (candidate('中', .15, 'v6'), candidate('Привет', .98, 'cyrillic'),
                candidate('가', .2, 'korean'))
        result = evaluate_candidates(rows)
        self.assertEqual(result.selected.recognizer, 'cyrillic')
        self.assertEqual(result.candidates, rows)

    def test_korean_can_win_without_special_script_override(self):
        result = evaluate_candidates((candidate('古', .4, 'v6'),
                                      candidate('안녕하세요', .98, 'korean')))
        self.assertEqual(result.selected.text, '안녕하세요')

    def test_disagreement_is_unknown_not_proven_mixed(self):
        result = evaluate_candidates((candidate('日本語', .96, 'v6'),
                                      candidate('привет', .95, 'cyrillic')))
        self.assertEqual(result.state, 'UNKNOWN')

    def test_mixed_is_hint_and_never_splices(self):
        rows = (candidate('日本語 test', .95, 'v6'), candidate('привет test', .90, 'cyrillic'))
        result = evaluate_candidates(rows)
        self.assertEqual(result.state, 'MIXED')
        self.assertIn(result.selected, rows)

    def test_agreement_does_not_duplicate_text(self):
        rows = tuple(candidate('Save 123', .96, model) for model in ('v6', 'cyrillic', 'korean'))
        result = evaluate_candidates(rows)
        self.assertEqual(result.state, 'CLEAR')
        self.assertEqual(result.selected.text, 'Save 123')

    def test_blank_and_invalid_confidence(self):
        result = evaluate_candidates((candidate('', 1., 'v6'), candidate('x', float('nan'), 'korean')))
        self.assertEqual(result.selected.text, 'x')
        self.assertEqual(result.state, 'UNKNOWN')
        with self.assertRaises(ValueError):
            evaluate_candidates(())

    def test_brackets_and_numbers_are_not_noise(self):
        result = evaluate_candidates((candidate('[123.45%]', .99, 'v6'), candidate('123', .96, 'cyrillic')))
        self.assertEqual(result.selected.text, '[123.45%]')

    def test_uncorroborated_latin_transliteration_does_not_beat_native_word(self):
        result = evaluate_candidates((candidate('', 0, 'v6'),
                                      candidate('мир', .73927, 'cyrillic'),
                                      candidate('Mup', .86364, 'korean')))
        self.assertEqual(result.selected.text, 'мир')
        self.assertEqual(result.state, 'UNKNOWN')

    def test_agreed_latin_not_overridden_by_native_hallucination(self):
        result = evaluate_candidates((candidate('Save', .99, 'v6'),
                                      candidate('Саве', .97, 'cyrillic'),
                                      candidate('Save', .99, 'korean')))
        self.assertEqual(result.selected.text, 'Save')


class RegistryTests(unittest.TestCase):
    def test_lazy_batch_sessions_and_alignment_preserved(self):
        word = SimpleNamespace(words=[['a']], word_cols=[[3]], line_txt_len=10, confs=[.9])
        rec = Mock(return_value=SimpleNamespace(txts=('a', 'b'), scores=(.9, .8),
                                               word_results=(word, None)))
        factory = Mock(return_value=rec)
        registry = RecognizerRegistry({'v6': factory})
        factory.assert_not_called()
        self.assertEqual(registry.recognize([]), ())
        crops = [object(), object()]
        first = registry.recognize(crops)
        registry.recognize(crops)
        factory.assert_called_once()
        self.assertEqual(rec.call_count, 2)
        self.assertIs(rec.call_args.args[0].img, crops)
        self.assertTrue(rec.call_args.args[0].return_word_box)
        self.assertEqual(first[0].selected.alignment.columns, ((3,),))
        self.assertIsNone(first[1].selected.alignment)

    def test_missing_result_fails_instead_of_shifting_regions(self):
        rec = Mock(return_value=SimpleNamespace(txts=('a',), scores=(.9,), word_results=()))
        registry = RecognizerRegistry({'v6': lambda: rec})
        with self.assertRaisesRegex(RuntimeError, 'count mismatch'):
            registry.recognize([object(), object()])


if __name__ == '__main__':
    unittest.main()
