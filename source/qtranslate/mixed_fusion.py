"""Conservative script-span fusion on rectified-crop CTC coordinates.

No detector, inference, spelling correction or image splitting here. Script
authority establishes ownership, not truth: overlapping native-script readings
still need evidence. Ambiguous competing spans retain the ordinary OCR result.
"""
from dataclasses import dataclass
import math
from statistics import median
import unicodedata
from .boundary_resolver import local_strength, repair_boundaries, record, space_splits_word


AUTHORITY = {'korean': 'HANGUL', 'cyrillic': 'CYRILLIC', 'v6': 'CJK'}


def token_script(text):
    scripts = set()
    for char in text:
        if not char.isalpha():
            continue
        name = unicodedata.name(char, '')
        if 'HANGUL' in name:
            scripts.add('HANGUL')
        elif 'CYRILLIC' in name:
            scripts.add('CYRILLIC')
        elif any(part in name for part in ('CJK', 'HIRAGANA', 'KATAKANA')):
            scripts.add('CJK')
        elif 'LATIN' in name:
            scripts.add('LATIN')
        else:
            scripts.add('OTHER')
    if len(scripts) == 1:
        return next(iter(scripts))
    return 'OTHER' if scripts or any(c.isdigit() for c in text) else 'NEUTRAL'


def _center(token):
    return (token.x_start + token.x_end) / 2


@dataclass(frozen=True)
class Span:
    script: str
    x1: float
    x2: float
    text: str
    source: str
    confidence: float
    native_count: int
    tokens: tuple


@dataclass(frozen=True)
class FusionResult:
    text: str
    applied: bool
    spans: tuple[Span, ...]
    reason: str


def _tokens(candidate):
    return tuple(t for t in candidate.ctc_trace.content_tokens if t.valid_fraction >= .5)


def _native_spans(candidate, tolerance):
    tokens = _tokens(candidate)
    authority = AUTHORITY.get(candidate.recognizer)
    if not authority:
        return []
    scripts = [token_script(t.char) for t in tokens]
    native_centers = [_center(t) for t, script in zip(tokens, scripts) if script == authority]
    advances = sorted(b - a for a, b in zip(native_centers, native_centers[1:]) if b > a)
    # Lower half avoids allowing a distant punctuation/false glyph to bridge a
    # large unrecognized area. Splitting spans does not split/re-OCR the image.
    pitch = median(advances[:max(1, (len(advances) + 1) // 2)]) if advances else tolerance * 2
    max_gap = max(tolerance * 2, pitch * 1.8)
    spans = []
    i = 0
    while i < len(tokens):
        if scripts[i] != authority:
            i += 1
            continue
        start = i
        native = []
        while i < len(tokens):
            if i > start and _center(tokens[i]) - _center(tokens[i - 1]) > max_gap:
                break
            script = scripts[i]
            if i > start and tokens[i].char in '[({【「『':
                break  # start of another UI item, not trailing punctuation
            # Keep an internal Latin homoglyph in a Cyrillic word unchanged.
            # This preserves паpке, it does NOT invent/correct the missing р.
            bridge = (authority == 'CYRILLIC' and script == 'LATIN' and i > start
                      and i + 1 < len(tokens) and scripts[i - 1] == authority
                      and scripts[i + 1] == authority)
            if script != authority and script != 'NEUTRAL' and not bridge:
                break
            if script == authority:
                native.append(tokens[i])
            i += 1
        confidence = sum(t.peak_confidence for t in native) / len(native)
        # Weak isolated native glyphs are not enough to claim an interval.
        if confidence < .65 or len(native) == 1 and confidence < .9:
            continue
        # Keep an adjacent opening delimiter with its native-script span.
        if start and tokens[start - 1].char in '[({【「『' and (
                _center(tokens[start]) - _center(tokens[start - 1]) <= max_gap):
            start -= 1
        chosen = tokens[start:i]
        # A few blank timesteps of tolerance, clamped against neighbouring
        # content in the SAME recognizer to avoid swallowing adjacent words.
        left = max(0.0, chosen[0].x_start - tolerance)
        right = min(candidate.ctc_trace.crop_width, chosen[-1].x_end + tolerance)
        if start:
            left = max(left, (_center(tokens[start - 1]) + _center(chosen[0])) / 2)
        if i < len(tokens):
            right = min(right, (_center(chosen[-1]) + _center(tokens[i])) / 2)
        spans.append(Span(authority, left, right, ''.join(t.char for t in chosen),
                          candidate.recognizer, confidence, len(native), chosen))
    return spans


def _resolve(spans, tolerance=0):
    """Prefer sustained native evidence over an isolated false glyph.

    Neither Hangul nor CJK always wins a genuine overlap. Comparable conflicting
    evidence or crossing (rather than contained) spans are left unresolved.
    """
    ordered = sorted(spans, key=lambda s: (s.x1, s.source))
    kept = []
    for span in ordered:
        rejected = False
        displaced = []
        for other in kept:
            overlap = max(0.0, min(span.x2, other.x2) - max(span.x1, other.x1))
            if overlap <= 0:
                continue
            fraction = overlap / max(1.0, min(span.x2 - span.x1, other.x2 - other.x1))
            if fraction < .15:  # harmless boundary drift, partitioned below
                continue
            left, right = max(span.x1, other.x1), min(span.x2, other.x2)
            strength = local_strength(span, left, right, tolerance, token_script)
            other_strength = local_strength(other, left, right, tolerance, token_script)
            if max(strength, other_strength) == 0 or fraction < .7 or min(strength, other_strength) > max(strength, other_strength) * .6:
                record('reject', left, right, other.source, span.source,
                       'ambiguous_local_overlap', overlap=fraction, word_boundary=False)
                return None
            if strength > other_strength:
                if other.x1 < span.x1 and other.x2 > span.x2:
                    return None  # do not erase a long span's undisputed remainder
                displaced.append(other)
            else:
                if span.x1 < other.x1 and span.x2 > other.x2:
                    return None
                rejected = True
                break
        if not rejected:
            kept = [s for s in kept if s not in displaced]
            kept.append(span)
    return sorted(kept, key=lambda s: s.x1)


def _slice(candidate, left, right):
    return tuple(t for t in _tokens(candidate) if left <= _center(t) < right)


def _gap(candidates, baseline, left, right):
    options = [(candidate, _slice(candidate, left, right)) for candidate in candidates]
    options = [(candidate, tokens) for candidate, tokens in options if tokens]
    if not options:
        return None
    def text(tokens):
        return ''.join(t.char for t in tokens)
    def confidence(tokens):
        return sum(t.peak_confidence for t in tokens) / len(tokens)
    def agreement(tokens):
        value = ' '.join(text(tokens).casefold().split())
        return sum(' '.join(text(other).casefold().split()) == value for _, other in options) - 1
    # Score the interval, never the confidence of an unrelated whole line.
    def rank(option):
        candidate, tokens = option
        visible = sum(not t.char.isspace() for t in tokens)
        if not visible:
            return -1.0
        return confidence(tokens) + .035 * agreement(tokens) + (
            .015 if candidate.recognizer == baseline.recognizer else 0.0)
    candidate, tokens = max(options, key=rank)
    fallback = next((o for o in options if o[0].recognizer == baseline.recognizer
                     and any(not t.char.isspace() for t in o[1])), None)
    # A partial alternative often invents one Latin glyph in the blank margin
    # before a valid native span. Do not add such unsupported new edge content.
    if fallback is None and agreement(tokens) == 0 and (
            sum(t.char.isalnum() for t in tokens) < 2 or confidence(tokens) < .9):
        return None
    # No strong local evidence: preserve the baseline interval, not a guess.
    if confidence(tokens) < .8 and agreement(tokens) == 0:
        if fallback is not None:
            candidate, tokens = fallback
    return Span('SHARED', left, right, text(tokens), candidate.recognizer,
                confidence(tokens), 0, tokens)


def _join(spans, candidates, tolerance):
    output = ''
    previous = None
    for span in spans:
        text = span.text
        if not text:
            continue
        if previous is not None and previous.source != span.source:
            deduplicated = False
            if (output and output[-1].isspace() and text[0].isspace()
                    and abs(_center(previous.tokens[-1]) - _center(span.tokens[0])) <= tolerance):
                text = text.lstrip(' ')  # same seam-space observed twice
            # A punctuation prediction can drift across the partition. Remove
            # only coincident punctuation, never repeated letters/words.
            if (text and output and output[-1] == text[0] and not text[0].isalnum()
                    and not text[0].isspace()
                    and abs(_center(previous.tokens[-1]) - _center(span.tokens[0])) <= tolerance):
                text = text[1:]
                deduplicated = True
            if (not deduplicated and text and output and not output[-1].isspace()
                    and not text[0].isspace()):
                left = previous.tokens[-1].x_end - tolerance
                right = span.tokens[0].x_start + tolerance
                # Reuse explicit space evidence only. Blank gaps are not spaces.
                space = any(t.char.isspace() and t.peak_confidence >= .5
                            and left <= _center(t) <= right
                            for c in candidates for t in _tokens(c))
                if space and not space_splits_word(previous, span, candidates, tolerance, token_script):
                    output += ' '
        output += text
        previous = span
    return output.strip()


def fuse_candidates(candidates, baseline):
    """Pure, inspectable, fail-closed arbitration; baseline is never mutated."""
    fallback = baseline.text.strip()
    candidates = tuple(candidates)
    if any(c.ctc_trace is None or c.ctc_error for c in candidates):
        return FusionResult(fallback, False, (), 'missing CTC trace')
    widths = {c.ctc_trace.crop_width for c in candidates}
    if len(widths) != 1:
        return FusionResult(fallback, False, (), 'incompatible crop coordinates')
    if any(not math.isfinite(t.peak_confidence) for c in candidates for t in _tokens(c)):
        return FusionResult(fallback, False, (), 'invalid token confidence')
    width = next(iter(widths))
    units = [c.ctc_trace.input_width / c.ctc_trace.steps
             * c.ctc_trace.crop_width / c.ctc_trace.valid_width for c in candidates]
    tolerance = max(units) * 1.5
    anchors = _resolve([span for c in candidates for span in _native_spans(c, tolerance)], tolerance)
    if anchors is None:
        return FusionResult(fallback, False, (), 'ambiguous native-script overlap')
    if not anchors:
        return FusionResult(fallback, False, (), 'no native-script anchors')
    if all(anchor.source == baseline.recognizer for anchor in anchors):
        # No native region needs a different owner. Preserve the ordinary
        # reading rather than importing foreign fragments into its margins.
        return FusionResult(fallback, False, tuple(anchors), 'native owner already baseline')
    pieces = []
    cursor = 0.0
    for index, anchor in enumerate(anchors):
        left = max(cursor, anchor.x1)
        right = anchor.x2
        if index + 1 < len(anchors) and right > anchors[index + 1].x1:
            right = (right + anchors[index + 1].x1) / 2
        if left > cursor:
            gap = _gap(candidates, baseline, cursor, left)
            if gap:
                pieces.append(gap)
        owner = next(c for c in candidates if c.recognizer == anchor.source)
        tokens = _slice(owner, left, right)
        pieces.append(Span(anchor.script, left, right, ''.join(t.char for t in tokens),
                           anchor.source, anchor.confidence, anchor.native_count, tokens))
        cursor = right
    if cursor < width:
        gap = _gap(candidates, baseline, cursor, width)
        if gap:
            pieces.append(gap)
    pieces = tuple(piece for piece in pieces if piece.tokens)
    pieces = repair_boundaries(pieces, candidates, tolerance, token_script, AUTHORITY)
    result = _join(pieces, candidates, tolerance)
    if not result:
        return FusionResult(fallback, False, pieces, 'empty fusion')
    return FusionResult(result, result != fallback, pieces, 'script-span arbitration')
