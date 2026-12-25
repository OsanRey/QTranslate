"""Pure helpers for translation popup geometry."""

from __future__ import annotations


def ocr_overlay_popup_width(anchor, maximum_width, minimum_width=260):
    """Keep an Alt-OCR result close to the width of its selected area."""
    try:
        left, _top, right, _bottom = anchor
        selection_width = abs(int(right) - int(left))
    except (TypeError, ValueError):
        selection_width = minimum_width
    return max(minimum_width, min(int(maximum_width), selection_width))
