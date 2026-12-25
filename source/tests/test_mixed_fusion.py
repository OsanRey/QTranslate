import unittest
from dataclasses import replace

from qtranslate.ctc_adapter import CTCToken, CTCTrace
from qtranslate.ppocr import Candidate, script_counts
from qtranslate.mixed_fusion import fuse_candidates


def candidate(name, chunks, confidence=.99, width=200, steps=100):
    """Chunks are (text, X of first token, step in pixels, confidence)."""
    tokens = []
    for text, x, advance, score in chunks:
        for char in text:
            tokens.append(CTCToken(char, 1, len(tokens), len(tokens) + 1,
                x, x + advance * .45, score, score, score, 0, 0, False, 1.0))
            x += advance
    text = ''.join(t.char for t in tokens)
    trace = CTCTrace(text, tuple(tokens), (), steps, width, width, width, name)
    return Candidate(text, confidence, name, script_counts(text), ctc_trace=trace)


class FusionTests(unittest.TestCase):
    def test_hangul_replaces_isolated_false_cjk_without_global_score_override(self):
        ko = candidate('korean', [('오늘은 좋아', 5, 8, .94), (' test', 80, 8, .7)], .75)
        v6 = candidate('v6', [('舍', 30, 8, .999), (' test', 80, 8, .99)], .99)
        cy = candidate('cyrillic', [(' test', 80, 8, .95)])
        result = fuse_candidates((v6, cy, ko), v6)
        self.assertTrue(result.applied)
        self.assertEqual(result.text, '오늘은 좋아 test')
        self.assertEqual(result.spans[0].source, 'korean')

    def test_three_authorities_and_shared_latin(self):
        ko = candidate('korean', [('안녕, ', 5, 6, .98), ('test ', 40, 6, .7)])
        v6 = candidate('v6', [('test ', 40, 6, .99), ('日本語 ', 80, 8, .99)])
        cy = candidate('cyrillic', [('test ', 40, 6, .95), ('привет', 125, 6, .99)])
        result = fuse_candidates((v6, cy, ko), v6)
        self.assertEqual(result.text, '안녕, test 日本語 привет')
        self.assertTrue(result.applied)

    def test_no_spaces_invented_from_blank_gaps(self):
        ko = candidate('korean', [('안녕', 5, 6, .99)])
        v6 = candidate('v6', [('English', 40, 6, .99)])
        result = fuse_candidates((v6, ko), v6)
        self.assertEqual(result.text, '안녕English')

    def test_authority_is_symmetric(self):
        ko = candidate('korean', [('가', 25, 6, .99)])
        v6 = candidate('v6', [('日本語です', 5, 6, .95)])
        result = fuse_candidates((v6, ko), ko)
        self.assertEqual(result.text, '日本語です')

    def test_comparable_native_overlap_falls_back(self):
        ko = candidate('korean', [('안녕해요', 5, 6, .98)])
        v6 = candidate('v6', [('日本語文', 6, 6, .99)])
        result = fuse_candidates((v6, ko), v6)
        self.assertFalse(result.applied)
        self.assertEqual(result.text, v6.text)
        self.assertIn('ambiguous', result.reason)

    def test_missing_trace_and_wrong_coordinate_frame_fall_back(self):
        v6 = candidate('v6', [('abc', 5, 6, .99)])
        ko = candidate('korean', [('안녕', 5, 6, .99)])
        for other in (replace(ko, ctc_trace=None),
                      replace(ko, ctc_trace=replace(ko.ctc_trace, crop_width=201))):
            self.assertEqual(fuse_candidates((v6, other), v6).text, 'abc')

    def test_pure_latin_preserves_baseline_exactly(self):
        v6 = candidate('v6', [('ABC  123!', 5, 6, .9)])
        cy = candidate('cyrillic', [('ABC 123!', 5, 6, .99)])
        result = fuse_candidates((v6, cy), v6)
        self.assertEqual(result.text, 'ABC  123!')
        self.assertFalse(result.applied)

    def test_padding_native_tokens_not_used(self):
        v6 = candidate('v6', [('abc', 5, 6, .9)])
        ko = candidate('korean', [('안녕', 5, 6, .99)])
        ko = replace(ko, ctc_trace=replace(ko.ctc_trace,
            tokens=tuple(replace(t, padding_only=True) for t in ko.ctc_trace.tokens)))
        self.assertEqual(fuse_candidates((v6, ko), v6).text, 'abc')

    def test_different_t_and_small_x_drift(self):
        ko = candidate('korean', [('안녕 ', 5, 6, .99)], steps=183)
        v6 = candidate('v6', [(' test', 19, 6, .99)], steps=182)
        result = fuse_candidates((v6, ko), v6)
        self.assertEqual(result.text, '안녕 test')

    def test_internal_homoglyph_not_corrected_or_split(self):
        cy = candidate('cyrillic', [('паpке ', 5, 6, .99), ('test', 50, 6, .99)])
        v6 = candidate('v6', [('napke ', 5, 6, .95), ('test', 50, 6, .99)])
        result = fuse_candidates((v6, cy), v6)
        self.assertEqual(result.text, 'паpке test')

    def test_shared_interval_uses_local_not_global_confidence(self):
        ko = candidate('korean', [('안녕 ', 5, 6, .99), ('good', 40, 6, .99)], .5)
        v6 = candidate('v6', [('bad', 40, 6, .6)], .99)
        result = fuse_candidates((v6, ko), v6)
        self.assertEqual(result.text, '안녕 good')

    def test_distant_punctuation_cannot_extend_native_ownership(self):
        v6 = candidate('v6', [('日本語。 ', 5, 6, .99), ('.', 170, 6, .99)])
        cy = candidate('cyrillic', [('Сегодня жарко.', 80, 6, .99)])
        result = fuse_candidates((v6, cy), v6)
        self.assertIn('日本語。 Сегодня жарко.', result.text)
        self.assertTrue(result.applied)

    def test_false_cjk_after_large_gap_does_not_absorb_hangul(self):
        v6 = candidate('v6', [('中文', 10, 12, .99), ('号 ', 60, 10, .55), ('test', 110, 8, .99)])
        ko = candidate('korean', [('한국어 ', 40, 12, .95), ('test', 110, 8, .8)])
        result = fuse_candidates((v6, ko), v6)
        self.assertIn('中文', result.text)
        self.assertIn('한국어', result.text)
        self.assertNotIn('号', result.text)

    def test_delimiter_starts_new_item_not_tail_of_cyrillic(self):
        cy = candidate('cyrillic', [('[Да] ', 5, 6, .99), ('[]', 70, 15, .9)])
        v6 = candidate('v6', [('[保存]', 72, 6, .99)])
        result = fuse_candidates((v6, cy), cy)
        self.assertIn('[保存]', result.text)
        self.assertNotIn('[[', result.text)

    def test_spurious_latin_in_margin_does_not_expand_good_baseline(self):
        ko = candidate('korean', [('나는', 12, 8, .99)])
        cy = candidate('cyrillic', [('L', 2, 4, .86)])
        result = fuse_candidates((ko, cy), ko)
        self.assertEqual(result.text, '나는')


if __name__ == '__main__':
    unittest.main()
