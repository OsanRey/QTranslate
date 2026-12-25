"""Conservative boundary repair; consumes existing CTC tokens only.

No inference, image segmentation, blank-to-space conversion or spelling fixes.
Diagnostics are opt-in, context-local and contain no recognized text.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace


_diagnostics = ContextVar('boundary_diagnostics', default=None)


@contextmanager
def capture_boundaries():
    events = []
    handle = _diagnostics.set(events)
    try:
        yield events
    finally:
        _diagnostics.reset(handle)


def record(action, left, right, source, target, reason, **evidence):
    events = _diagnostics.get()
    if events is not None:
        events.append(dict(action=action, x=(round(left, 3), round(right, 3)),
                           source=source, target=target, reason=reason, **evidence))


def center(token):
    return (token.x_start + token.x_end) / 2


def confidence(tokens):
    return sum(t.peak_confidence for t in tokens) / len(tokens) if tokens else 0.0


def category(text, script):
    if text.isspace():
        return 'SPACE'
    if not any(char.isalpha() for char in text):
        return 'NEUTRAL'
    return script(text)


def _agreed_edges(word, candidates, source, tolerance):
    """Expand only with a matching TWO-token prefix/suffix and matching X.

    A lone repeated letter is not enough to delete a neighbour's character.
    This handles CTC drift without a generic letter de-dup heuristic.
    """
    left, right = word[0].x_start, word[-1].x_end
    for candidate in candidates:
        if candidate.recognizer == source:
            continue
        tokens = tuple(t for t in candidate.ctc_trace.content_tokens if t.valid_fraction >= .5)
        for a, b in zip(tokens, tokens[1:]):
            for edge, pair in (('left', word[:2]), ('right', word[-2:])):
                if (len(pair) == 2 and (a.char, b.char) == (pair[0].char, pair[1].char)
                        and abs(center(a) - center(pair[0])) <= tolerance
                        and abs(center(b) - center(pair[1])) <= tolerance):
                    if edge == 'left':
                        left = min(left, a.x_start)
                    else:
                        right = max(right, b.x_end)
    return left, right


def local_strength(span, left, right, tolerance, script):
    # A bounded neighbourhood supports a short run vs. an isolated false glyph;
    # distant characters must never vote on this particular intersection.
    tokens = [t for t in span.tokens if left - tolerance * 2 <= center(t)
              <= right + tolerance * 2 and script(t.char) == span.script]
    return sum(t.peak_confidence for t in tokens)


def _words(tokens, script):
    """Exact letter runs. Long Latin/script switches remain separate words.

    A bounded Latin run (up to four glyphs) adjacent to Cyrillic may be an OCR
    homoglyph run. Keep it verbatim, never transliterate it. This is a boundary
    guard, not evidence that the word is linguistically correct.
    """
    runs, current = [], []
    for token in tokens:
        kind = category(token.char, script)
        if kind not in ('LATIN', 'CYRILLIC', 'HANGUL', 'CJK'):
            if current:
                runs.append(current)
                current = []
            runs.append([token])
        elif current and script(current[-1].char) != kind:
            runs.append(current)
            current = [token]
        else:
            current.append(token)
    if current:
        runs.append(current)
    i = 0
    while i < len(runs):
        run = runs[i]
        kind = script(run[0].char)
        if kind == 'LATIN' and len(run) <= 4 and i + 1 < len(runs) and script(runs[i + 1][0].char) == 'CYRILLIC':
            run = run + runs[i + 1]
            kind = 'CYRILLIC'
            i += 1
        if kind == 'CYRILLIC':
            while i + 1 < len(runs) and script(runs[i + 1][0].char) == 'LATIN' and len(runs[i + 1]) <= 4:
                run = run + runs[i + 1]
                i += 1
                if i + 1 < len(runs) and script(runs[i + 1][0].char) == 'CYRILLIC':
                    run = run + runs[i + 1]
                    i += 1
        if kind in ('LATIN', 'CYRILLIC', 'HANGUL', 'CJK'):
            yield tuple(run), kind
        i += 1


def repair_boundaries(pieces, candidates, tolerance, script, authority):
    """Make already selected words atomic; never introduce a new script owner.

    A repair can displace shared/neutral tokens, not another model's native
    letters. Conflicting repairs are rejected rather than resolved by length.
    """
    pieces = list(pieces)
    proposals = []
    for candidate in candidates:
        tokens = tuple(t for t in candidate.ctc_trace.content_tokens if t.valid_fraction >= .5)
        owned = [(p, {id(t) for t in p.tokens}) for p in pieces if p.source == candidate.recognizer]
        selected = set().union(*(ids for _, ids in owned))
        for word, kind in _words(tokens, script):
            present = [t for t in word if id(t) in selected]
            if not present or len(word) < 2:
                continue
            if kind != 'LATIN' and not any(id(t) in selected and script(t.char) == authority.get(candidate.recognizer) for t in word):
                continue
            # Already intact: no reason to reconsider ownership or spacing.
            if len(present) == len(word) and any(all(id(t) in ids for t in word) for _, ids in owned):
                continue
            left, right = _agreed_edges(word, candidates, candidate.recognizer, tolerance)
            old = [(p, t) for p in pieces for t in p.tokens if left <= center(t) <= right]
            foreign_native = [(p, t) for p, t in old if p.source != candidate.recognizer
                              and script(t.char) == authority.get(p.source)]
            # Extending across a native letter is not a safe boundary repair.
            if foreign_native:
                record('reject', left, right, tuple(sorted({p.source for p, t in foreign_native})), candidate.recognizer, 'would_split_word', word_boundary=False)
                continue
            if confidence(word) < .8:
                record('reject', left, right, None, candidate.recognizer, 'weak_local_evidence', word_boundary=False)
                continue
            other = [t for p, t in old if p.source != candidate.recognizer and not t.char.isspace()]
            if kind == 'LATIN' and other and confidence(word) < confidence(other) + .02:
                record('reject', left, right, None, candidate.recognizer, 'ambiguous_local_evidence', word_boundary=False)
                continue
            template = next(p for p, ids in owned if any(id(t) in ids for t in word))
            sources = tuple(sorted({p.source for p, t in old if p.source != candidate.recognizer}))
            proposals.append((left, right, candidate.recognizer, word, template, confidence(other), sources))
    for index, (left, right, source, word, template, old_conf, sources) in enumerate(proposals):
        if any(j != index and other[2] != source and min(right, other[1]) > max(left, other[0]) for j, other in enumerate(proposals)):
            record('reject', left, right, None, source, 'conflicting_word_repairs', word_boundary=False)
            continue
        updated = []
        for piece in pieces:
            before = tuple(t for t in piece.tokens if center(t) < left)
            after = tuple(t for t in piece.tokens if center(t) > right)
            for kept in (before, after):
                if kept:
                    updated.append(replace(piece, tokens=kept, text=''.join(t.char for t in kept),
                                           x1=kept[0].x_start, x2=kept[-1].x_end))
        updated.append(replace(template, tokens=word, text=''.join(t.char for t in word),
                               x1=left, x2=right, confidence=confidence(word)))
        pieces = sorted(updated, key=lambda p: center(p.tokens[0]))
        record('switch', left, right, sources, source, 'preserve_candidate_word',
               local_conf_from=old_conf, local_conf_to=confidence(word), word_boundary=True)
    return tuple(pieces)


def space_splits_word(previous, following, candidates, tolerance, script):
    """Reject seam-space if an endpoint's source reads both letters adjacently.

    Requires matching glyphs and positions, not just a blank interval or a
    plausible word. Explicit spaces already inside a selected piece stay intact.
    """
    a, b = previous.tokens[-1], following.tokens[0]
    if not a.char.isalpha() or not b.char.isalpha():
        return False
    for candidate in candidates:
        if candidate.recognizer not in (previous.source, following.source):
            continue
        tokens = tuple(t for t in candidate.ctc_trace.content_tokens if t.valid_fraction >= .5)
        for word, _ in _words(tokens, script):
            for x, y in zip(word, word[1:]):
                if (x.char == a.char and y.char == b.char
                        and abs(center(x) - center(a)) <= tolerance
                        and abs(center(y) - center(b)) <= tolerance):
                    return True
    return False
