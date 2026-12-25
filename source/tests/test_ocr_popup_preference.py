"""Exercise real UI entry-method preparation without starting Tk or hotkeys."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest

from qtranslate.ocr_layout import OCRText
from qtranslate.text_processing import ocr_text_for_translation


class PreparationReached(Exception):
    pass


class PopupPreferenceTests(unittest.TestCase):
    def test_regular_repeated_and_instant_translation_use_current_preference(self):
        tree = ast.parse((Path(__file__).resolve().parents[1] / 'main.pyw').read_text(encoding='utf-8'))
        methods = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
        original = OCRText('First.\nSecond.', True)
        for method_name in ('translate_popup_text', 'translate_ocr_to_russian'):
            for mode in ('ocr', 'ocr_translated'):
                for setting in (False, True):
                    with self.subTest(method=method_name, mode=mode, setting=setting):
                        calls = []
                        def prepare(text, preserve):
                            calls.append(ocr_text_for_translation(text, preserve))
                            raise PreparationReached()
                        namespace = {'ocr_text_for_translation': prepare}
                        module = ast.Module(body=[methods[method_name]], type_ignores=[])
                        exec(compile(module, 'main.pyw', 'exec'), namespace)
                        app = SimpleNamespace(popup_visible=True, popup_mode=mode,
                            current_translation='Previous translation', ocr_source_text=original,
                            ocr_preserve_lines=setting)
                        args = (app, original) if method_name == 'translate_ocr_to_russian' else (app,)
                        with self.assertRaises(PreparationReached):
                            namespace[method_name](*args)
                        self.assertEqual([str(original) if setting else 'First. Second.'], calls)
