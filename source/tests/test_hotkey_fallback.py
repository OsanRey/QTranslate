import unittest
from unittest.mock import patch
from qtranslate.win32_hotkeys import instant_hotkey_is_down, instant_hotkey_to_win32
from qtranslate.win32_hotkeys import HotkeyPressGate, chord_is_down, MOD_CONTROL, MOD_NOREPEAT


class HotkeyFallbackTests(unittest.TestCase):
    def test_instant_key_supports_modifier_and_key_combinations(self):
        class Keys:
            pressed = set()
            def GetAsyncKeyState(self, key):
                return 0x8000 if key in self.pressed else 0
        keys = Keys()
        with patch('qtranslate.win32_hotkeys.ctypes.windll.user32', keys):
            keys.pressed = {0x12}
            self.assertTrue(instant_hotkey_is_down('alt'))
            self.assertFalse(instant_hotkey_is_down('ctrl'))
            self.assertFalse(instant_hotkey_is_down('ctrl+alt'))
            keys.pressed = {0x11, 0x12}
            self.assertTrue(instant_hotkey_is_down('ctrl+alt'))
            keys.pressed = {0x11, ord('Q')}
            self.assertTrue(instant_hotkey_is_down('ctrl+q'))
            keys.pressed = {ord('Q')}
            self.assertFalse(instant_hotkey_is_down('ctrl+q'))
            self.assertTrue(instant_hotkey_is_down('q'))
            with self.assertRaises(ValueError):
                instant_hotkey_to_win32('')

    def test_poll_and_native_message_fire_once_in_either_order(self):
        for native_first in (True, False):
            gate = HotkeyPressGate()
            self.assertTrue(gate.update(True, native_first, now=1))
            self.assertFalse(gate.update(True, not native_first, now=1.02))
            self.assertFalse(gate.update(True, True, now=5))
            self.assertFalse(gate.update(False, now=5.1))
            self.assertTrue(gate.update(True, now=5.2))

    def test_rebind_while_held_waits_for_release(self):
        gate = HotkeyPressGate(initially_down=True)
        self.assertFalse(gate.update(True, True, now=1))
        self.assertFalse(gate.update(False, now=2))
        self.assertTrue(gate.update(True, now=3))

    def test_late_message_and_fast_native_press(self):
        gate = HotkeyPressGate()
        self.assertTrue(gate.update(True, now=1))
        self.assertFalse(gate.update(False, now=1.05))
        self.assertFalse(gate.update(False, True, now=1.1))
        self.assertTrue(gate.update(False, True, now=2))

    def test_extra_modifiers_do_not_trigger_ocr(self):
        class Keys:
            pressed = {0x11, 0xC0}
            def GetAsyncKeyState(self, key):
                return 0x8000 if key in self.pressed else 0
        keys = Keys()
        self.assertTrue(chord_is_down(keys, MOD_CONTROL | MOD_NOREPEAT, 0xC0))
        keys.pressed.add(0x10)
        self.assertFalse(chord_is_down(keys, MOD_CONTROL | MOD_NOREPEAT, 0xC0))
