"""Local machine translation using optional CTranslate2 model packs."""

from __future__ import annotations

import os
import re
import threading
from pathlib import Path


_SENTENCE_ENDINGS = frozenset(".!?…。！？")
_CJK_SENTENCE_ENDINGS = frozenset("。！？")
_CLOSING_PUNCTUATION = frozenset("\"'»”’)]}」』】》〉")
_NON_TERMINAL_ABBREVIATIONS = frozenset({
    "e.g.", "i.e.", "mr.", "mrs.", "ms.", "dr.", "prof.", "vs.",
    "etc.", "т.е.", "т.д.", "т.п.", "т.к.", "г.", "ул.", "рис.",
    "им.",
})
_NO_INTER_SENTENCE_SPACE_LANGUAGES = frozenset({"ja", "zh"})


NLLB_LANGUAGE_CODES = {
    "af": "afr_Latn", "am": "amh_Ethi", "ar": "arb_Arab",
    "be": "bel_Cyrl", "bg": "bul_Cyrl", "bn": "ben_Beng",
    "ca": "cat_Latn", "cs": "ces_Latn", "cy": "cym_Latn",
    "da": "dan_Latn", "de": "deu_Latn", "el": "ell_Grek",
    "en": "eng_Latn", "es": "spa_Latn", "et": "est_Latn",
    "eu": "eus_Latn", "fa": "pes_Arab", "fi": "fin_Latn",
    "fr": "fra_Latn", "ga": "gle_Latn", "gl": "glg_Latn",
    "gu": "guj_Gujr", "he": "heb_Hebr", "hi": "hin_Deva",
    "hr": "hrv_Latn", "hu": "hun_Latn", "hy": "hye_Armn",
    "id": "ind_Latn", "is": "isl_Latn", "it": "ita_Latn",
    "ja": "jpn_Jpan", "ka": "kat_Geor", "kk": "kaz_Cyrl",
    "km": "khm_Khmr", "kn": "kan_Knda", "ko": "kor_Hang",
    "lt": "lit_Latn", "lv": "lvs_Latn", "mk": "mkd_Cyrl",
    "ml": "mal_Mlym", "mn": "khk_Cyrl", "mr": "mar_Deva",
    "ms": "zsm_Latn", "my": "mya_Mymr", "nb": "nob_Latn",
    "ne": "npi_Deva", "nl": "nld_Latn", "nn": "nno_Latn",
    "no": "nob_Latn", "pl": "pol_Latn", "pt": "por_Latn",
    "ro": "ron_Latn", "ru": "rus_Cyrl", "sk": "slk_Latn",
    "sl": "slv_Latn", "sq": "als_Latn", "sr": "srp_Cyrl",
    "sv": "swe_Latn", "sw": "swh_Latn", "ta": "tam_Taml",
    "te": "tel_Telu", "th": "tha_Thai", "tl": "tgl_Latn",
    "tr": "tur_Latn", "uk": "ukr_Cyrl", "ur": "urd_Arab",
    "vi": "vie_Latn", "zh": "zho_Hans",
}

M2M100_LANGUAGES = {
    "af", "am", "ar", "be", "bg", "bn", "ca", "cs", "cy", "da",
    "de", "el", "en", "es", "et", "fa", "fi", "fr", "ga", "gl",
    "gu", "he", "hi", "hr", "hu", "hy", "id", "is", "it", "ja",
    "ka", "kk", "km", "kn", "ko", "lt", "lv", "mk", "ml", "mn",
    "mr", "ms", "my", "ne", "nl", "no", "pl", "ps", "pt", "ro",
    "ru", "si", "sk", "sl", "sq", "sr", "sv", "sw", "ta", "th",
    "tl", "tr", "uk", "ur", "vi", "zh",
}


def _period_ends_sentence(text: str, period_index: int, segment_start: int) -> bool:
    if (
        period_index > 0
        and period_index + 1 < len(text)
        and text[period_index - 1].isdigit()
        and text[period_index + 1].isdigit()
    ):
        return False
    prefix = text[segment_start : period_index + 1].rstrip().casefold()
    token_match = re.search(r"(?:^|\s)([^\s]+\.)$", prefix)
    if not token_match:
        return True
    token = token_match.group(1).strip("\"'«“(")
    if token in _NON_TERMINAL_ABBREVIATIONS:
        return False
    if re.fullmatch(r"(?:[a-zа-яё]\.){2,}", token):
        return False
    if re.fullmatch(r"[a-zа-яё]\.", token):
        return False
    return True


def split_translation_units(text: str) -> list[tuple[str, str]]:
    """Split text at reliable sentence/line boundaries and retain separators."""
    units: list[tuple[str, str]] = []
    segment_start = 0
    index = 0
    length = len(text)

    def append_unit(end: int, separator_end: int) -> None:
        nonlocal segment_start
        content = text[segment_start:end]
        separator = text[end:separator_end]
        if content.strip():
            units.append((content, separator))
        elif units:
            previous, previous_separator = units[-1]
            units[-1] = (previous, previous_separator + content + separator)
        segment_start = separator_end

    while index < length:
        character = text[index]
        if character in "\r\n":
            separator_end = index + 1
            if character == "\r" and separator_end < length and text[separator_end] == "\n":
                separator_end += 1
            while separator_end < length and text[separator_end] in "\r\n":
                separator_end += 1
            append_unit(index, separator_end)
            index = separator_end
            continue
        if character not in _SENTENCE_ENDINGS:
            index += 1
            continue
        if character == "." and not _period_ends_sentence(text, index, segment_start):
            index += 1
            continue

        ending = index + 1
        while ending < length and text[ending] in _SENTENCE_ENDINGS:
            ending += 1
        while ending < length and text[ending] in _CLOSING_PUNCTUATION:
            ending += 1

        separator_end = ending
        while separator_end < length and text[separator_end].isspace():
            separator_end += 1
        has_boundary = (
            character in _CJK_SENTENCE_ENDINGS
            or ending == length
            or separator_end > ending
        )
        if has_boundary:
            append_unit(ending, separator_end)
            index = separator_end
        else:
            index = ending

    if segment_start < length:
        append_unit(length, length)
    if not units and text:
        units.append((text, ""))
    return units


def translated_unit_separator(
    original_separator: str,
    target_language: str,
    has_next_unit: bool,
) -> str:
    """Adapt CJK sentence adjacency to the typography of the target."""
    if original_separator or not has_next_unit:
        return original_separator
    if target_language in _NO_INTER_SENTENCE_SPACE_LANGUAGES:
        return ""
    return " "


def detect_language_local(text: str) -> str:
    lowered = text.casefold()
    if re.search(r"[\u3040-\u30ff]", text):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", text):
        return "ko"
    if re.search(r"[\u4e00-\u9fff]", text):
        return "zh"
    if re.search(r"[іїєґ]", lowered):
        return "uk"
    try:
        import langid

        language, _confidence = langid.classify(text)
    except Exception:
        language = ""
    if language:
        return language
    if re.search(r"[а-яё]", lowered):
        return "ru"
    if re.search(r"[a-z]", lowered):
        return "en"
    return "en"


class OfflineTranslator:
    def __init__(self, manager, idle_timeout_seconds: float = 180.0):
        self.manager = manager
        self._instances = {}
        self._lock = threading.RLock()
        self._idle_timeout_seconds = idle_timeout_seconds
        self._unload_timer = None

    def _cancel_idle_unload_locked(self):
        timer = self._unload_timer
        self._unload_timer = None
        if timer is not None:
            timer.cancel()

    def _schedule_idle_unload_locked(self):
        self._cancel_idle_unload_locked()
        if self._idle_timeout_seconds <= 0 or not self._instances:
            return
        timer = threading.Timer(self._idle_timeout_seconds, self.unload)
        timer.daemon = True
        self._unload_timer = timer
        timer.start()

    def unload(self):
        """Unload native model weights and cancel pending idle cleanup."""
        with self._lock:
            self._cancel_idle_unload_locked()
            instances = list(self._instances.values())
            self._instances.clear()
            for translator, _tokenizer in instances:
                try:
                    translator.unload_model()
                except (AttributeError, RuntimeError):
                    pass

    def loaded_pack_ids(self):
        with self._lock:
            return tuple(self._instances)

    def _load(self, pack_id: str):
        with self._lock:
            if pack_id in self._instances:
                return self._instances[pack_id]
            if not self.manager.is_installed(pack_id):
                raise RuntimeError("Офлайн-модель ещё не установлена")
            try:
                import ctranslate2
                import sentencepiece as spm
            except ImportError as error:
                raise RuntimeError(
                    "В сборке отсутствует модуль офлайн-перевода"
                ) from error
            model_dir = self.manager.pack_directory(pack_id)
            translator = ctranslate2.Translator(
                str(model_dir),
                device="cpu",
                compute_type="int8",
                inter_threads=1,
                intra_threads=max(1, min(4, os.cpu_count() or 1)),
            )
            tokenizer = spm.SentencePieceProcessor(
                model_file=str(model_dir / "sentencepiece.bpe.model")
            )
            instance = (translator, tokenizer)
            self._instances[pack_id] = instance
            return instance

    def translate(
        self,
        text: str,
        source_language: str,
        target_language: str,
        pack_id: str,
    ) -> str:
        pack = self.manager.definition(pack_id)
        engine = pack["engine"]
        source_language = source_language.split("-")[0].casefold()
        target_language = target_language.split("-")[0].casefold()
        if engine == "nllb":
            source_token = NLLB_LANGUAGE_CODES.get(source_language)
            target_token = NLLB_LANGUAGE_CODES.get(target_language)
        elif engine == "m2m100":
            source_token = (
                f"__{source_language}__"
                if source_language in M2M100_LANGUAGES else None
            )
            target_token = (
                f"__{target_language}__"
                if target_language in M2M100_LANGUAGES else None
            )
        else:
            raise RuntimeError(f"Неизвестный движок офлайн-модели: {engine}")
        if not source_token:
            raise RuntimeError(f"Модель не поддерживает язык: {source_language}")
        if not target_token:
            raise RuntimeError(f"Модель не поддерживает язык: {target_language}")

        with self._lock:
            self._cancel_idle_unload_locked()
            translator, tokenizer = self._load(pack_id)
            try:
                units = split_translation_units(text)
                source_batches = []
                preserved = []
                for content, separator in units:
                    leading_length = len(content) - len(content.lstrip())
                    trailing_length = len(content) - len(content.rstrip())
                    leading = content[:leading_length]
                    trailing = (
                        content[len(content) - trailing_length :]
                        if trailing_length else ""
                    )
                    core_end = (
                        len(content) - trailing_length
                        if trailing_length else len(content)
                    )
                    core = content[leading_length:core_end]
                    if not core:
                        continue
                    source_tokens = [source_token]
                    source_tokens.extend(tokenizer.encode(core, out_type=str))
                    source_tokens.append("</s>")
                    source_batches.append(source_tokens)
                    preserved.append((leading, trailing, separator))
                if not source_batches:
                    raise RuntimeError("Нет текста для офлайн-перевода")

                results = translator.translate_batch(
                    source_batches,
                    target_prefix=[
                        [target_token] for _tokens in source_batches
                    ],
                    beam_size=4,
                    max_decoding_length=512,
                )
                if len(results) != len(preserved):
                    raise RuntimeError(
                        "Офлайн-модель вернула неполный пакет перевода"
                    )
                translated_units = []
                for unit_index, (result, preserved_unit) in enumerate(
                    zip(results, preserved)
                ):
                    leading, trailing, separator = preserved_unit
                    tokens = list(result.hypotheses[0])
                    if tokens and tokens[0] == target_token:
                        tokens = tokens[1:]
                    translated_unit = tokenizer.decode(tokens).strip()
                    if not translated_unit:
                        raise RuntimeError(
                            "Офлайн-модель вернула пустой перевод"
                        )
                    translated_units.append(
                        leading
                        + translated_unit
                        + trailing
                        + translated_unit_separator(
                            separator,
                            target_language,
                            unit_index + 1 < len(preserved),
                        )
                    )
                translated = "".join(translated_units).strip()
                if not translated:
                    raise RuntimeError("Офлайн-модель вернула пустой перевод")
                return translated
            finally:
                self._schedule_idle_unload_locked()
