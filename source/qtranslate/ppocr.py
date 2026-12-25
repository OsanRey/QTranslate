"""Shared-detector OCR, inspectable candidates and independent span fusion.

Script/state estimates below are routing hints, not language identification or
calibrated probabilities. Unresolved overlap falls back to a complete candidate.
"""
from dataclasses import dataclass
from copy import deepcopy
from pathlib import Path
import math
import threading
import unicodedata
from .ctc_adapter import CTCTrace, recognize_with_trace
from .mixed_fusion import FusionResult, fuse_candidates


def script_counts(text):
    counts = dict.fromkeys(('LATIN', 'CYRILLIC', 'CJK', 'HANGUL', 'OTHER'), 0)
    for char in text:
        if not char.isalpha():
            continue
        name = unicodedata.name(char, '')
        if 'LATIN' in name:
            key = 'LATIN'
        elif 'CYRILLIC' in name:
            key = 'CYRILLIC'
        elif 'HANGUL' in name:
            key = 'HANGUL'
        elif any(part in name for part in ('CJK', 'HIRAGANA', 'KATAKANA')):
            key = 'CJK'
        else:
            key = 'OTHER'
        counts[key] += 1
    return counts


@dataclass(frozen=True)
class Alignment:
    # Native CTC columns on the rectified crop, NOT original-image boxes.
    groups: tuple
    columns: tuple
    effective_steps: float
    confidences: tuple


@dataclass(frozen=True)
class Candidate:
    text: str
    confidence: float
    recognizer: str
    scripts: dict
    alignment: Alignment | None = None
    ctc_trace: CTCTrace | None = None
    ctc_error: str | None = None


@dataclass(frozen=True)
class Evaluation:
    candidates: tuple
    selected: Candidate
    state: str
    reason: str
    fusion: FusionResult | None = None

    @property
    def text(self):
        return self.fusion.text if self.fusion is not None else self.selected.text


@dataclass(frozen=True)
class Region:
    region_id: int
    box: tuple
    crop_shape: tuple
    evaluation: Evaluation
    original_shape: tuple
    preprocessing: dict
    # Layout grouping happens downstream; do not invent paragraph/line IDs.
    line_id: int | None = None
    paragraph_id: int | None = None


def _normalized(text):
    return ' '.join(unicodedata.normalize('NFC', text).casefold().split())


def evaluate_candidates(candidates):
    """Conservative whole-region baseline, preserving ALL evidence.

    Scores across models are not calibrated. Small agreement/noise corrections
    are explicit heuristics, not a MIXED arbiter. Never splice strings here.
    """
    candidates = tuple(candidates)
    if not candidates:
        raise ValueError('No OCR candidates')
    native_scripts = {'v6': 'CJK', 'cyrillic': 'CYRILLIC', 'korean': 'HANGUL'}
    native_evidence = any(
        c.confidence >= 0.65 and c.scripts.get(native_scripts.get(c.recognizer), 0)
        for c in candidates
    )
    def rank(candidate):
        text = candidate.text.strip()
        if not text:
            return -1.0
        confidence = candidate.confidence
        if not math.isfinite(confidence):
            confidence = 0.0
        agreement = sum(
            bool(other.text.strip()) and _normalized(other.text) == _normalized(text)
            for other in candidates if other is not candidate
        )
        # Punctuation is legitimate OCR content; do not penalize brackets/math.
        invalid = sum(char == '\ufffd' or unicodedata.category(char) == 'Cc'
                      and not char.isspace() for char in text)
        letters = {key for key, count in candidate.scripts.items() if count}
        # Out-of-alphabet text can be confidently transliterated (мир -> Mup).
        # Only an UNCORROBORATED Latin reading gets a bounded penalty when a
        # specialist has credible native-script evidence. Never an override.
        unsupported_latin = 0.15 if letters == {'LATIN'} and not agreement and native_evidence else 0.0
        return (max(0.0, min(1.0, confidence)) + 0.025 * agreement
                - invalid / len(text) - unsupported_latin)

    selected = max(candidates, key=rank)  # stable registry order resolves ties
    letters = {key for key, count in selected.scripts.items() if count}
    viable = [c for c in candidates if c.text.strip() and c.confidence >= 0.65
              and rank(c) >= rank(selected) - 0.08]
    disputed = (len({_normalized(c.text) for c in viable}) > 1 or
                native_evidence and any(c.confidence >= 0.65 and c.scripts.get('LATIN')
                    and _normalized(c.text) != _normalized(selected.text) for c in candidates))
    if (not selected.text.strip() or not math.isfinite(selected.confidence)
            or selected.confidence < 0.65 or 'OTHER' in letters):
        state, reason = 'UNKNOWN', 'empty, weak or unsupported evidence'
    elif len(letters) > 1:
        state, reason = 'MIXED', 'multiple scripts in selected candidate; not verified'
    elif disputed:
        state, reason = 'UNKNOWN', 'recognizers disagree; mixed content is possible'
    else:
        state, reason = 'CLEAR', 'whole candidate accepted provisionally'
    try:
        fusion = fuse_candidates(candidates, selected)
    except Exception as error:
        # A fusion bug must not discard otherwise successful native OCR.
        fusion = FusionResult(selected.text.strip(), False, (),
                              f'fusion unavailable: {type(error).__name__}')
    if fusion.applied:
        state, reason = 'MIXED', 'script-span fusion applied'
    return Evaluation(candidates, selected, state, reason, fusion)


class RecognizerRegistry:
    """Lazy sessions; all active recognizers see exactly the same crop batch."""
    def __init__(self, factories):
        self._factories = dict(factories)
        self._instances = {}
        self._lock = threading.RLock()

    def get(self, name):
        with self._lock:
            if name not in self._instances:
                self._instances[name] = self._factories[name]()
            return self._instances[name]

    def recognize(self, crops):
        if not crops:
            return ()
        from rapidocr.ch_ppocr_rec import TextRecInput
        rows = [[] for _ in crops]
        with self._lock:
            for name in self._factories:
                output, traces, trace_errors = recognize_with_trace(
                    self.get(name), TextRecInput(img=crops, return_word_box=True), name)
                texts = output.txts if output.txts is not None else ()
                scores = output.scores if output.scores is not None else ()
                if len(texts) != len(crops) or len(scores) != len(crops):
                    raise RuntimeError(f'OCR {name}: crop/result count mismatch')
                words = output.word_results
                for index, (text, confidence) in enumerate(zip(texts, scores)):
                    alignment = None
                    word = words[index] if words is not None and index < len(words) else None
                    if word is not None and getattr(word, 'line_txt_len', 0) > 0:
                        alignment = Alignment(
                            tuple(''.join(group) for group in word.words),
                            tuple(tuple(int(col) for col in group) for group in word.word_cols),
                            float(word.line_txt_len), tuple(float(c) for c in word.confs),
                        )
                    text = str(text or '')  # keep whitespace for alignment indexing
                    rows[index].append(Candidate(text, float(confidence), name,
                                                 script_counts(text), alignment,
                                                 traces[index], trace_errors[index]))
        return tuple(evaluate_candidates(row) for row in rows)


class PPOCR:
    def __init__(self, models_dir, assemble):
        self.models_dir = Path(models_dir)
        self.assemble = assemble
        self._lock = threading.RLock()
        self._engine = None
        self.registry = None

    def _initialize(self):
        if self._engine is not None:
            return
        from rapidocr import EngineType, LangDet, LangRec, ModelType, OCRVersion, RapidOCR
        from rapidocr.ch_ppocr_rec import TextRecognizer
        names = ('PP-OCRv6_det_small.onnx', 'PP-OCRv6_rec_small.onnx',
                 'cyrillic_PP-OCRv5_rec_mobile.onnx', 'korean_PP-OCRv5_rec_mobile.onnx',
                 'ch_ppocr_mobile_v2.0_cls_mobile.onnx')
        for name in names:
            if not (self.models_dir / name).is_file():
                raise FileNotFoundError(f'Отсутствует OCR-модель: {name}')
        engine = RapidOCR(params={
            'Global.use_cls': False, 'Global.text_score': 0.30, 'Global.log_level': 'error',
            'Det.engine_type': EngineType.ONNXRUNTIME, 'Det.lang_type': LangDet.MULTI,
            'Det.model_type': ModelType.SMALL, 'Det.ocr_version': OCRVersion.PPOCRV6,
            'Det.model_path': str(self.models_dir / names[0]),
            'Cls.engine_type': EngineType.ONNXRUNTIME,
            'Cls.model_path': str(self.models_dir / names[4]),
            'Rec.engine_type': EngineType.ONNXRUNTIME, 'Rec.lang_type': LangRec.CYRILLIC,
            'Rec.model_type': ModelType.MOBILE, 'Rec.ocr_version': OCRVersion.PPOCRV5,
            'Rec.model_path': str(self.models_dir / names[2]),
        })
        def recognizer(lang, model_type, version, filename):
            cfg = engine.cfg.Rec.copy()
            cfg.lang_type, cfg.model_type, cfg.ocr_version = lang, model_type, version
            cfg.model_path = str(self.models_dir / filename)
            return TextRecognizer(cfg)
        self.registry = RecognizerRegistry({
            'v6': lambda: recognizer(LangRec.CH, ModelType.SMALL, OCRVersion.PPOCRV6, names[1]),
            'cyrillic': lambda: engine.text_rec,
            'korean': lambda: recognizer(LangRec.KOREAN, ModelType.MOBILE, OCRVersion.PPOCRV5, names[3]),
        })
        self._engine = engine

    def recognize_regions(self, image):
        from rapidocr.main import RapidOCRError
        with self._lock:
            self._initialize()
            original = self._engine.load_img(image)
            processed, operations = self._engine.preprocess_img(original)
            try:
                crops, detected = self._engine.detect_and_crop(processed, operations)
            except RapidOCRError as error:
                if str(error) == 'The text detection result is empty':
                    return ()
                raise
            evaluations = self.registry.recognize(crops)
            if len(detected.boxes) != len(evaluations):
                raise RuntimeError('OCR detector/candidate count mismatch')
            # Retain detector-coordinate polygons exactly; layout uses same frame
            # as before. CTC positions belong to perspective-rectified crops.
            return tuple(Region(index, tuple(tuple(float(v) for v in point) for point in box),
                                tuple(crop.shape), evaluation, tuple(original.shape), deepcopy(operations))
                         for index, (box, crop, evaluation) in enumerate(
                             zip(detected.boxes, crops, evaluations)))

    def recognize(self, image):
        regions = self.recognize_regions(image)
        return self.assemble([r.evaluation.text.strip() for r in regions],
                             [r.box for r in regions])
