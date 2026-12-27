# -*- coding: utf-8 -*-
"""Linux 后端的基础检查（不移动鼠标/键盘，不写剪贴板）。"""
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


class LinuxBackend(unittest.TestCase):
    def test_modules_import(self):
        from desktop_mcp import linux_input, linux_window, linux_uia, screen
        self.assertTrue(hasattr(linux_input, "move_to"))
        self.assertTrue(hasattr(linux_window, "list_windows"))
        self.assertTrue(hasattr(linux_uia, "snapshot"))
        self.assertTrue(hasattr(screen, "wayland_scale"))

    def test_ydotool_key_mapping(self):
        from desktop_mcp import linux_input as I
        self.assertEqual(I._yd_keycode("ctrl"), 29)
        self.assertEqual(I._yd_keycode("shift"), 42)
        self.assertEqual(I._yd_keycode("a"), 30)
        self.assertEqual(I._yd_keycode("Enter"), 28)
        self.assertEqual(I._split_keys("ctrl+shift+s"), ["ctrl", "shift", "s"])
        self.assertEqual(I._split_keys(["alt", "tab"]), ["alt", "tab"])

    def test_type_method_description(self):
        from desktop_mcp import linux_input as I
        self.assertIn(I.describe_type_method("hello"),
                      ("xdotool 键盘注入", "ydotool 键盘注入"))
        self.assertIn(I.describe_type_method("你好"),
                      ("xdotool 键盘注入", "ydotool 键盘注入", "剪贴板粘贴"))

    @unittest.skipUnless(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"),
                         "没有图形会话")
    def test_window_list_does_not_crash(self):
        from desktop_mcp import linux_window as W
        ws = W.list_windows(limit=5)
        self.assertIsInstance(ws, list)
        for w in ws:
            self.assertTrue(hasattr(w, "title") and hasattr(w, "rect"))

    def test_atspi_available_when_gi_installed(self):
        try:
            import gi  # noqa: F401
        except Exception:
            self.skipTest("python3-gi 未安装")
        from desktop_mcp import linux_uia as UA
        ok, why = UA.available()
        self.assertTrue(ok, why)


if __name__ == "__main__":
    unittest.main(verbosity=2)
