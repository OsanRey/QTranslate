import ast
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock
import zipfile

from qtranslate.model_packs import ModelPackManager
from qtranslate.vl_ocr import PaddleVLOCR, VL_PACK_ID, parse_ocr_response, prepare_runtime


class VLOCRTests(unittest.TestCase):
    def test_manifest_pinned_sizes_hashes(self):
        pack = ModelPackManager().definition(VL_PACK_ID)
        self.assertEqual('ocr', pack['category'])
        self.assertEqual(pack['total_bytes'], sum(f['size'] for f in pack['files']))
        for f in pack['files']:
            self.assertEqual(64, len(f['sha256']))
            self.assertTrue(all('/main/' not in u and '/latest/' not in u for u in f['sources']))

    def test_response_retains_korean_and_line_breaks(self):
        text = '나는 네가 좋아\n私は君がいい\nHello'
        out = parse_ocr_response({'choices': [{'finish_reason': 'stop', 'message': {'content': text}}]})
        self.assertEqual(text, out)
        self.assertTrue(out.strip().preserve_lines)

    def test_truncated_or_invalid_response_not_silently_accepted(self):
        for payload in ({}, {'choices': []}, {'choices': [{'finish_reason': 'length', 'message': {'content': 'partial'}}]},
                        {'choices': [{'finish_reason': 'stop', 'message': {'content': None}}]}):
            with self.subTest(payload=payload), self.assertRaises(RuntimeError):
                parse_ocr_response(payload)

    def test_only_complete_fence_removed(self):
        def response(text):
            return parse_ocr_response({'choices': [{'finish_reason': 'stop', 'message': {'content': text}}]})
        self.assertEqual('text', response('```text\ntext\n```'))
        self.assertEqual('```text\ntext', response('```text\ntext'))

    def test_runtime_rejects_zip_slip(self):
        for name in ('../bad.exe', '/bad.exe', 'C:/bad.exe', '..\\bad.exe'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                with zipfile.ZipFile(root / 'runtime.zip', 'w') as z:
                    z.writestr(name, b'test')
                with self.assertRaises(RuntimeError):
                    prepare_runtime(root)

    def test_runtime_repairs_modified_binary_from_verified_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with zipfile.ZipFile(root / 'runtime.zip', 'w') as z:
                z.writestr('bin/llama-server.exe', b'original')
                z.writestr('bin/test.dll', b'dll')
            exe = prepare_runtime(root)
            exe.write_bytes(b'changed!')
            self.assertEqual(b'original', prepare_runtime(root).read_bytes())

    def test_stop_does_not_wait_for_operation_lock(self):
        engine = PaddleVLOCR(Mock())
        process = Mock()
        process.poll.return_value = None
        job = Mock()
        engine._process, engine._job = process, job
        with engine._operation:
            engine.stop()
        process.terminate.assert_called_once()
        job.close.assert_called_once()
        self.assertTrue(engine._cancel.is_set())
        self.assertIsNone(engine._process)

    def test_cancel_before_start_does_not_launch_process(self):
        engine = PaddleVLOCR(Mock())
        cancelled = threading.Event()
        cancelled.set()
        with patch('qtranslate.vl_ocr.subprocess.Popen') as popen:
            with self.assertRaises(RuntimeError):
                engine.recognize('unused.png', cancelled)
            popen.assert_not_called()
        self.assertFalse(engine._operation.locked())

    def test_old_timer_cannot_kill_new_request(self):
        engine = PaddleVLOCR(Mock())
        old = engine._cancel
        engine._cancel = threading.Event()
        engine._stop_if_current(old)
        self.assertFalse(engine._cancel.is_set())

    def test_download_cancel_waits_for_worker(self):
        # Exercise production method without opening Tk or touching real files.
        from qtranslate.download_window import ModelDownloadWindow
        stub = SimpleNamespace(cancel_event=threading.Event(), worker=Mock(),
                               action_button=Mock(), status_label=Mock(), _cancelled=Mock())
        stub.worker.is_alive.return_value = True
        ModelDownloadWindow.cancel(stub)
        self.assertTrue(stub.cancel_event.is_set())
        stub._cancelled.assert_not_called()
        stub.worker.is_alive.return_value = False
        ModelDownloadWindow.cancel(stub)
        stub._cancelled.assert_called_once()

    def test_main_settings_save_ocr_choice(self):
        tree = ast.parse(Path(__file__).parents[1].joinpath('main.pyw').read_text(encoding='utf-8'))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'SimpleQTranslate')
        save = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == 'save_settings')
        load = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == 'load_settings')
        self.assertIn('ocr_engine', ast.unparse(save))
        self.assertIn('ocr_engine', ast.unparse(load))

    def test_bad_install_marker_does_not_crash_menu(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = ModelPackManager(temp)
            marker = manager.marker_path(VL_PACK_ID)
            marker.parent.mkdir(parents=True)
            for value in ([], None, 42, 'bad'):
                marker.write_text(json.dumps(value), encoding='utf-8')
                self.assertFalse(manager.is_installed(VL_PACK_ID))

    def test_stale_ocr_result_ignored_after_switch(self):
        import queue
        tree = ast.parse(Path(__file__).parents[1].joinpath('main.pyw').read_text(encoding='utf-8'))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'SimpleQTranslate')
        method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == 'check_events')
        ns = {}
        exec(compile(ast.Module(body=[method], type_ignores=[]), '<main>', 'exec'), ns)
        commands = queue.SimpleQueue()
        commands.put(('ocr_result', 'old text', '', 3))
        app = SimpleNamespace(results=queue.SimpleQueue(), commands=commands, ocr_request_id=4,
                              apply_ocr_result=Mock(), after=Mock(), check_events=Mock())
        ns['check_events'](app)
        app.apply_ocr_result.assert_not_called()
        app.after.assert_called_once()


if __name__ == '__main__':
    unittest.main()
