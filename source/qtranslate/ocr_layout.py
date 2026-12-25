"""Keep strong geometric separators while reassembling detector fragments."""

class OCRText(str):
    """Text plus a conservative layout hint, without invisible text markers."""
    def __new__(cls, text, preserve_lines=False):
        instance = super().__new__(cls, text)
        instance.preserve_lines = preserve_lines
        return instance

    def strip(self, chars=None):
        return OCRText(super().strip(chars), self.preserve_lines)


def centered_message_layout(groups):
    """Keep a centered stack of unequal-width rows independent of punctuation.

    Left-aligned paragraphs remain eligible for joining. Centered layouts are
    ambiguous, so prefer retaining their already detected row boundaries.
    """
    if len(groups) < 3:
        return False
    rows = []
    for group in groups:
        items = group['items']
        left = min(item['left'] for item in items)
        right = max(item['right'] for item in items)
        text = ''.join(item['text'] for item in sorted(items, key=lambda item: item['left']))
        rows.append((left, right, max(item['height'] for item in items), text))
    height = sum(row[2] for row in rows) / len(rows)
    centers = [(left + right) / 2 for left, right, _, _ in rows]
    lefts = [row[0] for row in rows]
    return (max(centers) - min(centers) <= height * 0.5
            and max(lefts) - min(lefts) >= height * 0.75)


def assemble_ocr_groups(groups, merge_fragments):
    lines = []
    previous = None
    for group in groups:
        row = sorted(group['items'], key=lambda item: item['left'])
        top = min(item['top'] for item in row)
        bottom = max(item['bottom'] for item in row)
        height = max(item['height'] for item in row)
        if previous is not None:
            prev_bottom, prev_height = previous
            if top - prev_bottom > max(height, prev_height) * 1.25:
                lines.append('')
        cells, fragments = [], []
        last_right = None
        for item in row:
            if last_right is not None and item['left'] - last_right > height * 3:
                cells.append(merge_fragments(fragments))
                fragments = []
            fragments.append((item['text'], item['left'], item['right']))
            last_right = item['right']
        if fragments:
            cells.append(merge_fragments(fragments))
        lines.append('\t'.join(cells))
        previous = bottom, height
    return OCRText('\n'.join(lines).strip(), centered_message_layout(groups))
