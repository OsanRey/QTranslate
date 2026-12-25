"""Passive CTC timeline, independent of scripts, model choice and fusion.

Step intervals are half-open. X is approximate on the rectified crop, not on
the screenshot. Blank gaps are NOT inferred spaces. Explicit space tokens stay.
The full decoded text includes padding predictions for parity with RapidOCR;
padding_only tokens must never be used as image-content evidence.
"""
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class CTCToken:
    char: str
    class_id: int
    step_start: int
    step_end: int
    x_start: float
    x_end: float
    peak_confidence: float
    mean_confidence: float
    decoder_confidence: float
    gap_before_steps: int
    gap_after_steps: int
    padding_only: bool
    valid_fraction: float


@dataclass(frozen=True)
class CTCBlank:
    step_start: int
    step_end: int
    x_start: float
    x_end: float
    padding_only: bool


@dataclass(frozen=True)
class CTCTrace:
    text: str
    tokens: tuple[CTCToken, ...]
    blanks: tuple[CTCBlank, ...]
    steps: int
    input_width: int  # actual padded tensor width, not crop width
    valid_width: int  # resized content width before right padding
    crop_width: int
    recognizer: str

    @property
    def content_tokens(self):
        return tuple(token for token in self.tokens if not token.padding_only)


class CTCAdapter:
    @staticmethod
    def trace(probabilities, vocabulary, *, recognizer, input_width, valid_width,
              crop_width, blank_ids=(0,)):
        import numpy as np
        if probabilities.ndim != 2 or probabilities.shape[1] != len(vocabulary):
            raise ValueError('CTC shape/vocabulary mismatch')
        if not (0 < valid_width <= input_width and crop_width > 0):
            raise ValueError('Invalid CTC resize geometry')
        steps = probabilities.shape[0]
        if steps == 0:
            raise ValueError('Empty CTC timeline')
        ids = probabilities.argmax(axis=1)
        scores = probabilities[np.arange(steps), ids]
        if not np.isfinite(scores).all():
            raise ValueError('Non-finite CTC scores')
        starts = np.r_[0, np.flatnonzero(ids[1:] != ids[:-1]) + 1]
        ends = np.r_[starts[1:], steps]
        runs = [(int(start), int(end), int(ids[start])) for start, end in zip(starts, ends)]
        ignored = frozenset(blank_ids)
        unit = input_width / steps  # padded tensor pixels per CTC step
        resize_scale = valid_width / crop_width

        def coordinates(start, end):
            left, right = start * unit, end * unit
            valid = max(0.0, min(right, valid_width) - min(left, valid_width))
            return (min(left, valid_width) / resize_scale,
                    min(right, valid_width) / resize_scale,
                    left >= valid_width, valid / (right - left))

        tokens, blanks = [], []
        for index, (start, end, class_id) in enumerate(runs):
            x_start, x_end, padding_only, fraction = coordinates(start, end)
            if class_id in ignored:
                blanks.append(CTCBlank(start, end, x_start, x_end, padding_only))
                continue
            before = after = 0
            j = index - 1
            while j >= 0 and runs[j][2] in ignored:
                before += runs[j][1] - runs[j][0]
                j -= 1
            j = index + 1
            while j < len(runs) and runs[j][2] in ignored:
                after += runs[j][1] - runs[j][0]
                j += 1
            tokens.append(CTCToken(
                str(vocabulary[class_id]), class_id, start, end, x_start, x_end,
                float(scores[start:end].max()), float(scores[start:end].mean()),
                float(scores[start]), before, after, padding_only, fraction,
            ))
        return CTCTrace(''.join(token.char for token in tokens), tuple(tokens), tuple(blanks),
                        steps, input_width, valid_width, crop_width, recognizer)


def recognize_with_trace(recognizer, args, name):
    """Observe RapidOCR 3.9.2 resize/decode inside ONE normal recognition call.

    Caller must hold the registry lock: hooks are per-instance and temporary.
    No library patch, extra inference, raw-matrix cache, or changes to decoding.
    Trace failures are fail-open: ordinary output survives, error accompanies
    the affected candidate. Native inference/decoder failures still propagate.
    """
    import numpy as np
    crops = [args.img] if isinstance(args.img, np.ndarray) else args.img
    if not crops:
        raise ValueError('No crops to recognize')
    count = len(crops)
    traces, errors = [None] * count, [None] * count
    try:
        resize = recognizer.resize_norm_img
        decode = recognizer.postprocess_op
        vocabulary = tuple(decode.character)
        blank_ids = tuple(decode.get_ignored_tokens())
        order = np.argsort(np.array([img.shape[1] / float(img.shape[0]) for img in crops]))
    except Exception as error:
        output = recognizer(args)
        return output, tuple(traces), (f'CTC unavailable: {type(error).__name__}',) * count

    missing = object()
    saved_resize = recognizer.__dict__.get('resize_norm_img', missing)
    saved_decode = recognizer.__dict__.get('postprocess_op', missing)
    pending = []
    offset = 0

    def observe_resize(image, max_wh_ratio):
        result = resize(image, max_wh_ratio)
        # Exact RapidOCR 3.9.2 resize_norm_img rounding, using REAL tensor H/W.
        # A content pixel may itself be zero: do not guess padding from pixels.
        try:
            height, width = image.shape[:2]
            input_width = int(result.shape[2])
            valid_width = min(input_width, math.ceil(int(result.shape[1]) * width / height))
            pending.append((input_width, valid_width, int(width)))
        except Exception:
            pending.append(None)
        return result

    def observe_decode(preds, *positional, **keywords):
        nonlocal offset
        output = decode(preds, *positional, **keywords)  # unchanged native decode
        batch_size = len(output[0])
        try:
            if len(pending) != batch_size or preds.shape[0] != batch_size:
                raise ValueError('CTC batch/resize mismatch')
            for row in range(batch_size):
                destination = int(order[offset + row])
                try:
                    input_width, valid_width, crop_width = pending[row]
                    trace = CTCAdapter.trace(preds[row], vocabulary, recognizer=name,
                        input_width=input_width, valid_width=valid_width,
                        crop_width=crop_width, blank_ids=blank_ids)
                    if trace.text != output[0][row][0]:
                        raise ValueError('CTC/native text mismatch')
                    traces[destination] = trace
                except Exception as error:
                    errors[destination] = f'CTC capture failed: {type(error).__name__}'
        except Exception as error:
            for destination in order[offset:offset + batch_size]:
                errors[int(destination)] = f'CTC batch failed: {type(error).__name__}'
        finally:
            offset += batch_size
            pending.clear()
        return output

    try:
        recognizer.resize_norm_img = observe_resize
        recognizer.postprocess_op = observe_decode
        output = recognizer(args)
    finally:
        for attribute, saved in (('resize_norm_img', saved_resize), ('postprocess_op', saved_decode)):
            if saved is missing:
                recognizer.__dict__.pop(attribute, None)
            else:
                setattr(recognizer, attribute, saved)
    # Also check parity AFTER RapidOCR's batch reorder/postprocessing.
    texts = output.txts if output.txts is not None else ()
    for index in range(count):
        if traces[index] is None or index >= len(texts) or traces[index].text != texts[index]:
            traces[index] = None
            errors[index] = errors[index] or 'CTC missing or final text mismatch'
    return output, tuple(traces), tuple(errors)
