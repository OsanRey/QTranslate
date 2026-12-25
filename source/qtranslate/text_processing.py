"""Text normalization shared by OCR and translation providers."""

from __future__ import annotations

import re
import textwrap


class PreparedOCRText(str):
    """Keep display-line preference separate from translation request units."""
    def strip(self, chars=None):
        return PreparedOCRText(super().strip(chars))


def _reflow_translation(translated, source_lines):
    # These are display breaks, not source/target word alignment. Never split
    # words or invent text to force exactly the source's number of lines.
    if len(source_lines) < 2:
        return translated
    width = max(1, (len(translated) + len(source_lines) - 1) // len(source_lines))
    return '\n'.join(textwrap.wrap(translated, width=width,
        break_long_words=False, break_on_hyphens=False))


_CJK_AT_END = re.compile(r"[぀-ヿ㐀-鿿][。！？…」』】]*$")
_CJK_AT_START = re.compile(r"^[぀-ヿ㐀-鿿]")
_LIST_ITEM = re.compile(r"^(?:[•·∙⋅‧・●▪◦*+–—-]|\d+[.)、]|[A-Za-zА-Яа-я][.)](?=\s+\S)|[一二三四五六七八九十]+[、.)]|[☐☑✓✔])\s*")
_BRACKET_START = re.compile(r"^[\[【［]")
_SENTENCE_END = re.compile(r"[.!?。！？·•][\]\)】」』\"”’]*$")
_ABBREVIATION = re.compile(r"(?:\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|vs|etc|рис|стр|им|ул|г|т|д)|\b[A-ZА-Я]|e\.g|i\.e)\.$", re.I)
_LABEL = re.compile(r"^[^:：\n]{1,60}[:：](?!//)")


def _ends_sentence(line):
    return bool(_SENTENCE_END.search(line) and not _ABBREVIATION.search(line))


def _structural_line(line):
    return bool(_LIST_ITEM.match(line) or _BRACKET_START.match(line)
                or _LABEL.match(line) or "\t" in line or "|" in line
                or re.match(r"^#{1,6}\s", line))


def is_bracket_list(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    # A missing closing bracket is a common OCR error; repeated openings
    # still identify separate UI entries without treating dialogue as a list.
    return len(lines) >= 2 and all(_BRACKET_START.match(line) for line in lines)


def restore_ocr_structure(source, translated):
    """Restore explicit bracket-list entries if a provider removed newlines."""
    if not is_bracket_list(source):
        return translated
    starts = list(re.finditer(r"[\[【［]", translated))
    expected = len([line for line in source.splitlines() if line.strip()])
    if len(starts) != expected or translated[:starts[0].start()].strip():
        return translated
    ends = [match.start() for match in starts[1:]] + [len(translated)]
    return "\n".join(translated[start.start():end].strip()
                     for start, end in zip(starts, ends))


def _join_wrapped_lines(lines):
    result = ""
    for line in lines:
        line = re.sub(r"\s+", " ", line).strip()
        if not line:
            continue
        if not result:
            result = line
            continue
        if result.endswith("\u00ad"):
            result = result[:-1] + line
        elif result.endswith("-"):
            # A visible hyphen may be part of a compound; do not delete it.
            result += line
        elif _CJK_AT_END.search(result) and _CJK_AT_START.match(line):
            result += line
        else:
            result += " " + line
    return result


def ocr_text_for_translation(text, preserve_lines=None):
    """Prepare OCR for translation; an explicit user choice overrides hints.

    True keeps display wrapping while translating prose with full context.
    False reflows prose (including sentence endings) without display breaks.
    None retains automatic layout hints for callers without a user preference.
    Explicit lists, cells and paragraph separators are preserved in every mode.
    """
    automatic = preserve_lines is None
    if automatic:
        preserve_lines = getattr(text, 'preserve_lines', False)
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    normalized = normalized.replace("\u2028", "\n").replace("\u2029", "\n\n")
    if preserve_lines:
        value = normalized.strip("\n")
        return value if automatic else PreparedOCRText(value)
    paragraphs = re.split(r"\n\s*\n", normalized.strip())
    prepared_paragraphs = []
    for paragraph in paragraphs:
        raw_lines = [line for line in paragraph.split("\n") if line.strip()]
        lines = [line.strip() for line in raw_lines]
        if not lines:
            continue
        if is_bracket_list("\n".join(lines)):
            prepared_paragraphs.append("\n".join(lines))
            continue
        blocks = []
        prose = []
        for index, line in enumerate(lines):
            if _structural_line(line):
                if prose:
                    blocks.append(_join_wrapped_lines(prose))
                    prose = []
                blocks.append(raw_lines[index].rstrip())
            elif (blocks and _LIST_ITEM.match(blocks[-1].lstrip())
                  and raw_lines[index][:1].isspace()):
                indent = blocks[-1][:len(blocks[-1]) - len(blocks[-1].lstrip())]
                blocks[-1] = indent + _join_wrapped_lines((blocks[-1], line))
            else:
                prose.append(line)
                if automatic and _ends_sentence(line):
                    blocks.append(_join_wrapped_lines(prose))
                    prose = []
        if prose:
            blocks.append(_join_wrapped_lines(prose))
        prepared_paragraphs.append("\n".join(block for block in blocks if block))
    return "\n\n".join(prepared_paragraphs).strip()


def translate_ocr_units(prepared_text, translate, target_language=None):
    """Translate semantic blocks separately; providers cannot erase boundaries.

    Input is already normalized by ocr_text_for_translation. Freeze the target
    after the first block so short/mixed-language entries do not reverse it.
    """
    output = []
    providers = []
    source_language = ""
    resolved_target = target_language
    cache = {}

    def translate_cell(cell):
        nonlocal source_language, resolved_target
        if not cell.strip():
            return cell
        indent = cell[:len(cell) - len(cell.lstrip())]
        trailing = cell[len(cell.rstrip()):]
        text = cell.strip()
        prefix, suffix = "", ""
        marker = _LIST_ITEM.match(text)
        if marker:
            prefix, text = marker.group(), text[marker.end():]
        elif text[:1] in ("[", "【", "［"):
            closing = {"[": "]", "【": "】", "［": "］"}[text[0]]
            prefix, text = text[0], text[1:]
            if text.endswith(closing):
                text, suffix = text[:-1], closing
        if not text.strip() or not re.search(r"[^\W\d_]", text, re.UNICODE):
            return cell
        key = (text, resolved_target)
        if key not in cache:
            result, source, target, provider = translate(text, target_language=resolved_target)
            if not isinstance(result, str) or not result.strip():
                raise RuntimeError("Переводчик вернул пустой перевод одного из пунктов")
            if not source_language:
                source_language = source
            if resolved_target is None:
                resolved_target = target
            if provider not in providers:
                providers.append(provider)
            cache[(text, resolved_target)] = result
        else:
            result = cache[key]
        # Explicit line/cell boundaries belong to the app, not the provider.
        return indent + prefix + re.sub(r"\s+", " ", result).strip() + suffix + trailing

    context_lines = []

    def flush_context():
        if context_lines:
            translated = translate_cell(_join_wrapped_lines(context_lines))
            output.append(_reflow_translation(translated, context_lines))
            context_lines.clear()

    for line in prepared_text.split("\n"):
        if isinstance(prepared_text, PreparedOCRText) and line.strip() and not _structural_line(line.strip()):
            context_lines.append(line)
            continue
        flush_context()
        if not line.strip():
            output.append("")
            continue
        pieces = re.split(r"(\t|\|)", line)
        output.append("".join(piece if index % 2 else translate_cell(piece)
                              for index, piece in enumerate(pieces)))
    flush_context()
    return "\n".join(output), source_language, resolved_target, " / ".join(providers)
