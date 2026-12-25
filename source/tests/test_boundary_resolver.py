import unittest
from dataclasses import replace

from test_mixed_fusion import candidate
from qtranslate.boundary_resolver import (capture_boundaries, category,
    local_strength, repair_boundaries, record, space_splits_word)
from qtranslate.mixed_fusion import Span, AUTHORITY, token_script, fuse_candidates


def piece(c, start=0, end=None):
    tokens = c.ctc_trace.tokens[start:end]
    return Span('SHARED', tokens[0].x_start, tokens[-1].x_end,
                ''.join(t.char for t in tokens), c.recognizer, .99, 0, tokens)


def repair(pieces, candidates, tolerance=3):
    return repair_boundaries(pieces, candidates, tolerance, token_script, AUTHORITY)


class BoundaryTests(unittest.TestCase):
    def test_categories(self):
        self.assertEqual(category(' ', token_script), 'SPACE')
        for text in ('$','¥','₩','₽','-','_','123'):
            self.assertEqual(category(text, token_script), 'NEUTRAL')

    def test_internal_latin_run_preserved_verbatim_without_space(self):
        cy = candidate('cyrillic', [('тekст', 10, 6, .95)])
        ko = candidate('korean', [('tekt', 10, 6, .96)])
        pieces = (piece(cy, 0, 1), piece(ko, 1, 3), piece(cy, 3))
        result = repair(pieces, (cy, ko))
        self.assertEqual(''.join(p.text for p in result), 'тekст')
        self.assertEqual(len(result), 1)

    def test_short_cyrillic_word_not_sacrificed_to_long_latin(self):
        cy = candidate('cyrillic', [('вcё', 10, 6, .95)])
        ko = candidate('korean', [('vceEnglish', 10, 6, .99)])
        result = repair((piece(cy, 0, 1), piece(ko, 1, 3), piece(ko, 3)), (cy, ko))
        self.assertEqual(''.join(p.text for p in result), 'вcёEnglish')

    def test_first_and_last_letter_clipping(self):
        c = candidate('cyrillic', [('теперь', 0, 6, .99)])
        for start, end in ((1, None), (0, -1), (1, -1)):
            self.assertEqual(''.join(p.text for p in repair((piece(c, start, end),), (c,))), 'теперь')

    def test_restore_shared_word_start(self):
        c = candidate('korean', [('danach', 5, 6, .99)])
        self.assertEqual(''.join(p.text for p in repair((piece(c, 1),), (c,))), 'danach')

    def test_native_conflict_not_overwritten(self):
        c = candidate('korean', [('danach', 5, 6, .99)])
        v = candidate('v6', [('日', 5, 6, .99)])
        pieces = (piece(v), piece(c, 1))
        with capture_boundaries() as decisions:
            self.assertEqual(repair(pieces, (c, v)), pieces)
        self.assertEqual(decisions[0]['reason'], 'would_split_word')

    def test_double_letters_not_deduplicated_on_one_character(self):
        c = candidate('cyrillic', [('тест', 0, 6, .99)])
        k = candidate('korean', [('t', 23, 6, .99)])
        result = repair((piece(c, 1), piece(k)), (c, k))
        self.assertEqual(''.join(p.text for p in result), 'тестt')

    def test_matching_two_token_suffix_handles_ctc_drift(self):
        c = candidate('cyrillic', [('оpened', 0, 6, .99)])
        k = candidate('korean', [('opened', 2, 6, .99)])
        # 5 Latin letters are NOT treated as a Cyrillic homoglyph suffix.
        # A pure Latin source can still preserve its own already selected word.
        v = candidate('v6', [('opened', 0, 6, .99)])
        result = repair((piece(v, 0, 5), piece(k, 5)), (v, k, c))
        self.assertEqual(''.join(p.text for p in result), 'opened')

    def test_blank_does_not_create_space_or_currency(self):
        ko = candidate('korean', [('안녕', 0, 6, .99)])
        v6 = candidate('v6', [('#123', 50, 6, .99)])
        self.assertEqual(fuse_candidates((ko, v6), v6).text, '안녕#123')

    def test_distant_native_letters_do_not_vote(self):
        cy = candidate('cyrillic', [('я', 0, 6, .9), ('длинный', 100, 6, .99)])
        s = replace(piece(cy), script='CYRILLIC')
        self.assertAlmostEqual(local_strength(s, 0, 10, 3, token_script), .9)

    def test_seam_space_cannot_split_explicit_adjacent_letters(self):
        cy = candidate('cyrillic', [('тekст', 0, 6, .7)])
        ko = candidate('korean', [('tekct', 0, 6, .99)])
        self.assertTrue(space_splits_word(piece(cy, 0, 1), piece(ko, 1), (cy, ko), 3, token_script))

    def test_explicit_word_space_survives(self):
        c = candidate('korean', [('비가 와요', 0, 6, .99)])
        self.assertEqual(''.join(p.text for p in repair((piece(c),), (c,))), c.text)

    def test_no_word_across_numeric_or_neutral_separator(self):
        c = candidate('cyrillic', [('тест_123-$слово', 0, 6, .99)])
        result = repair((piece(c, 1),), (c,))
        self.assertEqual(''.join(p.text for p in result), c.text)

    def test_large_intact_line_and_repeated_calls_are_stable(self):
        c = candidate('cyrillic', [('слово ' * 300, 0, 1, .99)], width=2000)
        pieces = (piece(c),)
        for _ in range(3):
            self.assertEqual(repair(pieces, (c,)), pieces)

    def test_diagnostics_opt_in_nested_and_no_text(self):
        record('reject', 1, 2, 'v6', 'korean', 'test')
        with capture_boundaries() as outer:
            record('switch', 1, 2, 'v6', 'korean', 'test')
            with capture_boundaries() as inner:
                record('reject', 3, 4, 'v6', 'korean', 'test')
            record('reject', 5, 6, 'v6', 'korean', 'test')
        self.assertEqual(len(outer), 2)
        self.assertEqual(len(inner), 1)
        self.assertNotIn('text', outer[0])


if __name__ == '__main__':
    unittest.main()
