"""Keep tag separators and parenthesized identifiers out of Yandex's prose."""
import re


_IDENTIFIER = re.compile(
    r"\\?\((?=[\w-]*[0-9])(?=[\w-]*[A-Za-z])([\w-]+)\\?\)"
)
_TAG = re.compile(r"[\w' -]+(?:\\?\([\w' -]+\\?\))?")
_RU_TAGS = {
    "aged down": "персонаж в более юном возрасте",
    "aged up": "персонаж в более старшем возрасте",
    "oversized shirt": "свободная рубашка",
}


def translate_prefix(text, request, en_ru):
    """Return translated labels and the untouched or clarified caption."""
    prefix = re.match(r"\s*([^.!?\r\n]{1,1500})(?=[.!?\r\n]|\Z)", text)
    if not prefix or "," not in prefix[1]:
        return "", text
    fields = re.split(r"([ \t]*,[ \t]*)", prefix[1])
    tags = fields[::2]
    if not tags[-1]:
        tags.pop()
    # Require a tag-specific signal so a sentence with commas stays intact.
    if len(tags) < 3 or not (
        re.fullmatch(r"\d+[A-Za-z]{3,}", tags[0])
        or _IDENTIFIER.search(tags[0])
        or r"\(" in prefix[1]
        or any(tag.lower() in ("aged down", "aged up") for tag in tags)
    ):
        return "", text
    if not all(_TAG.fullmatch(tag) and 1 <= len(tag.split()) <= 5 for tag in tags):
        return "", text

    pending = []
    for i, tag in enumerate(tags):
        if _IDENTIFIER.search(tag):
            # Keep the original spelling of a qualified name.
            fields[2 * i] = _IDENTIFIER.sub(r"(\1)", tag)
        elif en_ru and tag.lower() in _RU_TAGS:
            fields[2 * i] = _RU_TAGS[tag.lower()]
        else:
            pending.append(i)
    for start in range(0, len(pending), 32):
        indices = pending[start:start + 32]
        values = request([tags[i] for i in indices])
        for i, value in zip(indices, values):
            fields[2*i] = value

    end = prefix.end()
    if text[end:end + 1] in (".", "!", "?"):
        end += 1
    caption = text[end:]
    if en_ru:
        caption = re.sub(r"(?i)\ban aged[- ]down child\b",
                         "a child portrayed at a younger age", caption)
        caption = re.sub(r"(?i)\baged[- ]down\b", "younger-looking", caption)
        caption = re.sub(r"(?i)\boversized shirt\b", "loose-fitting shirt", caption)
    return text[:prefix.start(1)] + "".join(fields) + text[prefix.end():end], caption


def translate_caption(body, request):
    """Keep the whole sentence together, checking that every marker survived."""
    identifiers = _IDENTIFIER.findall(body)
    if not identifiers:
        return request(body)[0]
    key = "QTX"
    while key in body.upper():
        key += "X"
    markers = {f"({key}{i:04d})": f"({name})" for i, name in enumerate(identifiers)}
    replacements = iter(markers)
    protected = _IDENTIFIER.sub(lambda _: next(replacements), body)
    result = request(protected)[0]
    pattern = re.compile(r"\(" + key + r"\d+\)")
    if sorted(pattern.findall(result)) == sorted(markers):
        return pattern.sub(lambda m: markers[m[0]], result)

    # If the provider dropped or edited a marker, translate around the IDs.
    pieces = _IDENTIFIER.split(body)
    indices = [i for i in range(0, len(pieces), 2) if re.search(r"\w", pieces[i])]
    if indices:
        values = request([pieces[i].strip() for i in indices])
        for i, value in zip(indices, values):
            part = pieces[i]
            pieces[i] = part.replace(part.strip(), value, 1)
    return "".join(f"({part})" if i % 2 else part for i, part in enumerate(pieces))
