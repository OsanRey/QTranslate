import unittest
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np

from qtranslate.ctc_adapter import CTCAdapter, recognize_with_trace


VOCAB = ('blank', 'A', 'B', ' ', '오늘')


def probabilities(ids, scores=None):
    result = np.zeros((len(ids), len(VOCAB)), dtype=np.float32)
    for t, value in enumerate(ids):
        result[t, value] = scores[t] if scores else .9
    return result


def trace(ids, **kwargs):
    options = dict(recognizer='test', input_width=100, valid_width=100, crop_width=100)
    options.update(kwargs)
    return CTCAdapter.trace(probabilities(ids), VOCAB, **options)


class AdapterTests(unittest.TestCase):
    def test_collapse_runs_and_blanks(self):
        result = trace([0, 1, 1, 0, 2, 2, 2, 0])
        self.assertEqual(result.text, 'AB')
        a, b = result.tokens
        self.assertEqual((a.step_start, a.step_end), (1, 3))
        self.assertEqual((b.step_start, b.step_end), (4, 7))
        self.assertEqual((a.gap_before_steps, a.gap_after_steps), (1, 1))
        self.assertEqual((b.gap_before_steps, b.gap_after_steps), (1, 1))
        self.assertEqual(len(result.blanks), 3)

    def test_repeated_letter_with_blank_is_two_tokens(self):
        self.assertEqual(trace([1, 1, 0, 1]).text, 'AA')

    def test_explicit_spaces_preserved_no_space_invented_for_blank(self):
        self.assertEqual(trace([3, 0, 1, 0, 3, 0, 3, 2, 3]).text, ' A  B ')
        self.assertEqual(trace([1, 0, 0, 0, 2]).text, 'AB')

    def test_unicode_token_not_assumed_one_codepoint(self):
        self.assertEqual(trace([4, 4, 0, 4]).text, '오늘오늘')

    def test_blank_only(self):
        result = trace([0, 0, 0])
        self.assertEqual(result.text, '')
        self.assertEqual(result.tokens, ())
        self.assertEqual((result.blanks[0].step_start, result.blanks[0].step_end), (0, 3))

    def test_padding_kept_for_parity_but_not_content(self):
        result = trace([1, 0, 2, 0], valid_width=50, crop_width=200)
        self.assertEqual(result.text, 'AB')
        self.assertEqual(result.tokens[0].x_end, 100)
        self.assertTrue(result.tokens[1].padding_only)
        self.assertEqual(result.tokens[1].x_start, 200)
        self.assertEqual(result.tokens[1].x_end, 200)
        self.assertEqual(''.join(t.char for t in result.content_tokens), 'A')

    def test_partial_padding_run(self):
        result = trace([0, 1, 1, 0], valid_width=50)
        token = result.tokens[0]
        self.assertFalse(token.padding_only)
        self.assertAlmostEqual(token.valid_fraction, .5)
        self.assertEqual(token.x_end, 100)

    def test_different_t_same_x(self):
        a = trace([0, 1, 0, 0]).tokens[0]
        b = trace([0, 0, 1, 1, 0, 0, 0, 0]).tokens[0]
        self.assertEqual((a.x_start, a.x_end), (b.x_start, b.x_end))

    def test_peak_mean_and_decoder_first_probability(self):
        result = CTCAdapter.trace(probabilities([1, 1], [.7, .9]), VOCAB,
            recognizer='test', input_width=100, valid_width=100, crop_width=100)
        token = result.tokens[0]
        self.assertAlmostEqual(token.peak_confidence, .9, places=6)
        self.assertAlmostEqual(token.mean_confidence, .8, places=6)
        self.assertAlmostEqual(token.decoder_confidence, .7, places=6)

    def test_bad_geometry_and_shape(self):
        with self.assertRaises(ValueError):
            trace([1], valid_width=200)
        with self.assertRaises(ValueError):
            trace([])

    def test_tie_argmax_and_nonfinite(self):
        matrix = np.zeros((2, len(VOCAB)))
        matrix[0, 1:3] = .5
        result = CTCAdapter.trace(matrix, VOCAB, recognizer='test',
                                 input_width=100, valid_width=100, crop_width=100)
        self.assertEqual(result.text, 'A')
        matrix[0, 1] = float('nan')
        with self.assertRaises(ValueError):
            CTCAdapter.trace(matrix, VOCAB, recognizer='test',
                             input_width=100, valid_width=100, crop_width=100)

    def test_random_timelines_match_native_decoder(self):
        from rapidocr.ch_ppocr_rec.utils import CTCLabelDecode
        native = CTCLabelDecode(character=['A', 'B', '오늘'])
        rng = np.random.default_rng(20260920)
        for steps in (1, 2, 7, 31, 182, 184):
            for _ in range(20):
                matrix = rng.random((steps, len(native.character)), dtype=np.float32)
                matrix /= matrix.sum(axis=1, keepdims=True)
                decoded, _ = native(matrix[None, :, :], False)
                result = CTCAdapter.trace(matrix, native.character, recognizer='test',
                    input_width=997, valid_width=733, crop_width=357)
                self.assertEqual(result.text, decoded[0][0])
                for token in result.tokens:
                    self.assertLess(token.step_start, token.step_end)
                    self.assertLessEqual(token.x_start, token.x_end)
                    self.assertLessEqual(token.x_end, 357.000001)


def fake_recognizer():
    # Real RapidOCR batching, preprocessing and decoder, fake ONNX inference.
    from rapidocr import LangRec
    from rapidocr.ch_ppocr_rec import TextRecognizer
    from rapidocr.ch_ppocr_rec.utils import CTCLabelDecode
    rec = TextRecognizer.__new__(TextRecognizer)
    rec.rec_batch_num = 2
    rec.rec_image_shape = [3, 48, 320]
    rec.cfg = SimpleNamespace(lang_type=LangRec.EN, font_path=None)
    rec.RTL_LANGS = set()
    rec.postprocess_op = CTCLabelDecode(character=['A', 'B', ' ', '오늘'])
    # RapidOCR appends a space even if a supplied dictionary already has one.
    classes = len(rec.postprocess_op.character)
    rec.calls = 0
    def session(batch):
        rec.calls += 1
        # Different T across inference batches; repeated class, blanks, spaces.
        ids = [0, 1, 1, 0, 3, 2, 0] + [0] * rec.calls
        matrix = np.pad(probabilities(ids), ((0, 0), (0, classes - len(VOCAB))))
        return np.stack([matrix for _ in batch])
    rec.session = session
    return rec


class CaptureTests(unittest.TestCase):
    def args(self):
        from rapidocr.ch_ppocr_rec import TextRecInput
        # Deliberately shuffled widths, equal ratios, mixed sizes and padding.
        return TextRecInput(img=[np.ones((24, w, 3), dtype=np.uint8) * 100
                                for w in (311, 31, 150, 31, 700)], return_word_box=True)

    def test_batch_reorder_geometry_and_exact_text_confidence(self):
        rec = fake_recognizer()
        args = self.args()
        native = fake_recognizer()(args)
        decoder = rec.postprocess_op
        output, traces, errors = recognize_with_trace(rec, args, 'test')
        self.assertEqual(rec.calls, 3)  # five crops, batch_size=2; no extra call
        self.assertEqual(errors, (None,) * 5)
        self.assertEqual(output.txts, native.txts)
        self.assertEqual(output.scores, native.scores)
        self.assertEqual([t.text for t in traces], list(output.txts))
        self.assertEqual([t.crop_width for t in traces], [311, 31, 150, 31, 700])
        self.assertEqual([t.valid_width for t in traces], [622, 62, 300, 62, 1400])
        self.assertGreater(traces[1].input_width, traces[1].valid_width)
        self.assertIs(rec.postprocess_op, decoder)
        self.assertNotIn('resize_norm_img', rec.__dict__)

    def test_trace_failure_does_not_change_ocr(self):
        rec = fake_recognizer()
        native = fake_recognizer()(self.args())
        with patch.object(CTCAdapter, 'trace', side_effect=ValueError('broken trace')):
            output, traces, errors = recognize_with_trace(rec, self.args(), 'test')
        self.assertEqual(output.txts, native.txts)
        self.assertEqual(output.scores, native.scores)
        self.assertEqual(traces, (None,) * 5)
        self.assertTrue(all(errors))
        self.assertEqual(rec.calls, 3)

    def test_inference_exception_restores_hooks(self):
        rec = fake_recognizer()
        decoder = rec.postprocess_op
        def fail(batch):
            raise RuntimeError('inference failed')
        rec.session = fail
        with self.assertRaisesRegex(RuntimeError, 'inference failed'):
            recognize_with_trace(rec, self.args(), 'test')
        self.assertIs(rec.postprocess_op, decoder)
        self.assertNotIn('resize_norm_img', rec.__dict__)

    def test_text_mismatch_discards_trace_not_native_output(self):
        from dataclasses import replace
        original_trace = CTCAdapter.trace
        def wrong(*args, **kwargs):
            return replace(original_trace(*args, **kwargs), text='wrong')
        rec = fake_recognizer()
        native = fake_recognizer()(self.args())
        with patch.object(CTCAdapter, 'trace', side_effect=wrong):
            output, traces, errors = recognize_with_trace(rec, self.args(), 'test')
        self.assertEqual(output.txts, native.txts)
        self.assertEqual(traces, (None,) * 5)
        self.assertTrue(all(errors))


if __name__ == '__main__':
    unittest.main()
