import hashlib
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from qtranslate.model_packs import (
    ModelPackManager,
    models_storage_has_data,
    move_models_storage,
)
from qtranslate.offline_translator import (
    OfflineTranslator,
    detect_language_local,
    split_translation_units,
    translated_unit_separator,
)
from qtranslate.popup_layout import ocr_overlay_popup_width
from qtranslate.text_processing import ocr_text_for_translation


class FakeResponse:
    def __init__(self, payload, status_code):
        self.payload = payload
        self.status_code = status_code

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    def iter_content(self, chunk_size):
        for offset in range(0, len(self.payload), chunk_size):
            yield self.payload[offset : offset + chunk_size]


class ModelPackTests(unittest.TestCase):
    def test_alt_ocr_popup_uses_selection_width(self):
        self.assertEqual(
            320,
            ocr_overlay_popup_width((100, 50, 420, 300), 900),
        )
        self.assertEqual(
            260,
            ocr_overlay_popup_width((100, 50, 220, 300), 900),
        )
        self.assertEqual(
            900,
            ocr_overlay_popup_width((0, 0, 1600, 800), 900),
        )

    def test_ocr_visual_lines_are_joined_for_translation(self):
        self.assertEqual(
            "WHEW, DON'T THIS CHILL JUST HIT THE SPOT?",
            ocr_text_for_translation(
                "WHEW,\nDON'T\nTHIS\nCHILL\nJUST HIT\nTHE\nSPOT?"
            ),
        )

    def test_ocr_translation_preserves_paragraphs_lists_and_cjk(self):
        self.assertEqual(
            "宇宙被造以前\n\n1. First item\n2. Second item",
            ocr_text_for_translation(
                "宇宙被造\n以前\n\n1. First item\n2. Second item"
            ),
        )

    def test_production_manifest_is_consistent(self):
        manager = ModelPackManager(models_root=tempfile.mkdtemp())
        definitions = manager.definitions("translate")
        self.assertEqual(4, len(definitions))
        self.assertEqual(
            [
                "m2m100_418m_int8",
                "nllb_200_600m_int8",
                "nllb_200_1_3b_int8",
                "nllb_200_3_3b_int8",
            ],
            [pack_id for pack_id, _pack in definitions],
        )
        self.assertEqual(
            "nllb",
            manager.definition("nllb_200_1_3b_int8")["engine"],
        )
        self.assertEqual(
            [
                "Компактная · 473 МБ",
                "Сбалансированная · 601 МБ",
                "Высокое качество · 1,32 ГБ",
                "Максимальное качество · 3,37 ГБ",
            ],
            [pack["menu_label"] for _pack_id, pack in definitions],
        )
        for _pack_id, pack in manager.definitions("translate"):
            self.assertEqual(
                pack["total_bytes"],
                sum(item["size"] for item in pack["files"]),
            )
            for item in pack["files"]:
                self.assertEqual(64, len(item["sha256"]))
                self.assertGreaterEqual(len(item["sources"]), 2)

    def test_resumes_part_file_and_writes_marker(self):
        payload = b"a resumable model pack"
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as temporary_directory:
            manager = ModelPackManager(models_root=temporary_directory)
            manager.packs = {
                "test": {
                    "category": "translate",
                    "display_name": "Test",
                    "engine": "test",
                    "version": "1",
                    "total_bytes": len(payload),
                    "files": [{
                        "path": "model.bin",
                        "size": len(payload),
                        "sha256": digest,
                        "sources": ["https://example.invalid/model.bin"],
                    }],
                }
            }
            part_path = manager.pack_directory("test") / "model.bin.part"
            part_path.parent.mkdir(parents=True)
            part_path.write_bytes(payload[:5])

            def fake_get(_url, headers, **_kwargs):
                self.assertEqual("bytes=5-", headers.get("Range"))
                return FakeResponse(payload[5:], 206)

            updates = []
            with patch("qtranslate.model_packs.requests.get", fake_get):
                manager.download(
                    "test",
                    lambda downloaded, total, status: updates.append(
                        (downloaded, total, status)
                    ),
                    threading.Event(),
                )

            self.assertTrue(manager.is_installed("test"))
            self.assertEqual(
                payload,
                (manager.pack_directory("test") / "model.bin").read_bytes(),
            )
            self.assertEqual(len(payload), updates[-1][0])

    def test_model_storage_can_be_moved(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "source"
            target = root / "target"
            pack_file = source / "translate" / "test" / "model.bin"
            pack_file.parent.mkdir(parents=True)
            pack_file.write_bytes(b"model")
            move_models_storage(source, target)
            self.assertFalse(pack_file.exists())
            self.assertEqual(
                b"model",
                (target / "translate" / "test" / "model.bin").read_bytes(),
            )

    def test_model_storage_rejects_nested_destination(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            source = Path(temporary_directory) / "models"
            source.mkdir()
            with self.assertRaises(Exception):
                move_models_storage(source, source / "nested")

    def test_model_storage_detection_ignores_unrelated_files(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / "unrelated.bin").write_bytes(b"data")
            self.assertFalse(models_storage_has_data(root))
            model = root / "translate" / "pack" / "model.bin"
            model.parent.mkdir(parents=True)
            model.write_bytes(b"model")
            self.assertTrue(models_storage_has_data(root))

    def test_local_language_detection_for_main_scripts(self):
        self.assertEqual("ru", detect_language_local("Привет, как дела?"))
        self.assertEqual("uk", detect_language_local("Привіт, як твої справи?"))
        self.assertEqual("en", detect_language_local("The settings were saved."))
        self.assertEqual("zh", detect_language_local("宇宙被造以前"))
        self.assertEqual("ja", detect_language_local("これはテストです"))

    def test_offline_translation_is_split_without_losing_separators(self):
        text = (
            "Да, справедливо. Я зря привязался к «по умолчанию». "
            "Тут логичнее дать три варианта:\n\nСледующая строка"
        )
        self.assertEqual(
            [
                ("Да, справедливо.", " "),
                ("Я зря привязался к «по умолчанию».", " "),
                ("Тут логичнее дать три варианта:", "\n\n"),
                ("Следующая строка", ""),
            ],
            split_translation_units(text),
        )

    def test_offline_translation_keeps_decimal_and_abbreviation_together(self):
        text = "Версия 1.3 работает, т.е. всё нормально. Продолжаем."
        self.assertEqual(
            [
                ("Версия 1.3 работает, т.е. всё нормально.", " "),
                ("Продолжаем.", ""),
            ],
            split_translation_units(text),
        )

    def test_cjk_sentence_adjacency_uses_target_typography(self):
        self.assertEqual(
            " ",
            translated_unit_separator("", "ru", has_next_unit=True),
        )
        self.assertEqual(
            "",
            translated_unit_separator("", "ja", has_next_unit=True),
        )
        self.assertEqual(
            "\n",
            translated_unit_separator("\n", "ru", has_next_unit=True),
        )
        self.assertEqual(
            "",
            translated_unit_separator("", "ru", has_next_unit=False),
        )

    def test_offline_model_is_unloaded_after_idle_timeout(self):
        class FakeTranslator:
            def __init__(self):
                self.unloaded = threading.Event()

            def unload_model(self):
                self.unloaded.set()

        fake = FakeTranslator()
        offline = OfflineTranslator(None, idle_timeout_seconds=0.02)
        offline._instances["test"] = (fake, object())
        with offline._lock:
            offline._schedule_idle_unload_locked()
        self.assertTrue(fake.unloaded.wait(0.5))
        self.assertEqual((), offline.loaded_pack_ids())

    def test_offline_model_can_be_unloaded_immediately(self):
        class FakeTranslator:
            def __init__(self):
                self.unloaded = False

            def unload_model(self):
                self.unloaded = True

        fake = FakeTranslator()
        offline = OfflineTranslator(None)
        offline._instances["test"] = (fake, object())
        offline.unload()
        self.assertTrue(fake.unloaded)
        self.assertEqual((), offline.loaded_pack_ids())


if __name__ == "__main__":
    unittest.main()
