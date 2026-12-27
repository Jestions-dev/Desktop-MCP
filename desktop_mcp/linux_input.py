# -*- coding: utf-8 -*-
"""
Linux 输入层

- X11 会话：xdotool（鼠标、键盘）、xclip（剪贴板）
- Wayland 会话：ydotool（经 /dev/uinput，可跨原生 Wayland 窗口）+ wl-clipboard
  滚轮：ydotool 1.0.4 没有 scroll 命令，直接开一个临时 uinput 设备发 REL_WHEEL /
  REL_HWHEEL。需要当前用户对 /dev/uinput 有写权限（root 或以 input 组成员登录）。

坐标约定与截图一致：**全屏物理像素**。Wayland 下 ydotool 的绝对坐标是 GNOME
逻辑坐标，所以输入前按显示器缩放比例换算（默认 1.0，GNOME 常见 1.25 / 1.333）。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from typing import Optional

_LAST_POS: Optional[tuple[int, int]] = None


def session_type() -> str:
    t = (os.environ.get("XDG_SESSION_TYPE") or "").strip().lower()
    if t in ("wayland", "x11"):
        return t
    return "wayland" if os.environ.get("WAYLAND_DISPLAY") else "x11"


def _is_wayland() -> bool:
    return session_type() == "wayland"


def _scale() -> float:
    try:
        from . import screen as S
        return float(S.wayland_scale() or 1.0)
    except Exception:
        return 1.0


def _run(cmd: list[str], timeout: float = 10.0, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)


def _ydotool(*args: str, timeout: float = 10.0, stdin_text: Optional[str] = None) -> None:
    if not shutil.which("ydotool"):
        raise RuntimeError(
            "Wayland 输入需要 ydotool：sudo apt install ydotool，"
            "并把当前用户加入 input 组后重新登录（systemctl --user restart ydotool）")
    r = _run(["ydotool", *args], timeout=timeout, input=stdin_text) if stdin_text is not None else _run(["ydotool", *args], timeout=timeout)
    if r.returncode != 0:
        msg = (r.stderr or r.stdout or "").strip()
        raise RuntimeError(
            "ydotool 执行失败：" + msg +
            "\n提示：确认 ydotoold 已运行（systemctl --user status ydotool），"
            "当前用户已加入 input 组（sudo usermod -aG input $USER）并重新登录。")
    return None


def _should_use_ydotool() -> bool:
    return _is_wayland()


def _xdo(*args: str, timeout: float = 10.0) -> subprocess.CompletedProcess:
    if not shutil.which("xdotool"):
        raise RuntimeError("X11 输入需要 xdotool：sudo apt install xdotool")
    return _run(["xdotool", *args], timeout=timeout)


def enable_dpi_awareness() -> str:
    return "non-windows"


# ── 坐标 ────────────────────────────────────────────────────────────────────

def _to_logical(x: int, y: int) -> tuple[int, int]:
    s = _scale()
    if s and abs(s - 1.0) > 0.001:
        return int(round(x / s)), int(round(y / s))
    return int(x), int(y)


def _center_pos() -> tuple[int, int]:
    try:
        from . import screen as S
        left, top, w, h = S.virtual_bounds()
        return left + w // 2, top + h // 2
    except Exception:
        return 0, 0


def cursor_pos() -> tuple[int, int]:
    """Wayland 没有读取指针位置的通用协议；返回本模块最后一次设置的位置。"""
    if _is_wayland():
        return _LAST_POS if _LAST_POS is not None else _center_pos()
    try:
        r = _xdo("getmouselocation", "--shell")
        vals = {}
        for line in r.stdout.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip()
        if "X" in vals and "Y" in vals:
            return int(vals["X"]), int(vals["Y"])
    except Exception:
        pass
    return _LAST_POS if _LAST_POS is not None else _center_pos()


def move_to(x: int, y: int) -> None:
    global _LAST_POS
    if _should_use_ydotool():
        lx, ly = _to_logical(int(x), int(y))
        _ydotool("mousemove", "--absolute", str(max(0, lx)), str(max(0, ly)))
    else:
        _xdo("mousemove", str(int(x)), str(int(y)))
    _LAST_POS = (int(x), int(y))


_BUTTON_X11 = {"left": "1", "middle": "2", "right": "3"}
_BUTTON_YD = {"left": "c0", "middle": "c2", "right": "c1"}
_BUTTON_YD_DOWN = {"left": "40", "middle": "42", "right": "41"}
_BUTTON_YD_UP = {"left": "80", "middle": "82", "right": "81"}


def click(x: Optional[int] = None, y: Optional[int] = None, button: str = "left",
          clicks: int = 1) -> tuple[int, int]:
    button = (button or "left").lower()
    clicks = max(1, int(clicks or 1))
    if x is not None and y is not None:
        move_to(int(x), int(y))
    if _should_use_ydotool():
        code = _BUTTON_YD.get(button, "c0")
        if clicks == 1:
            _ydotool("click", code)
        else:
            _ydotool("click", "-r", str(clicks), "-D", "60", code)
    else:
        code = _BUTTON_X11.get(button, "1")
        args = ["click", "--delay", "60"]
        if clicks > 1:
            args += ["--repeat", str(clicks)]
        args.append(code)
        _xdo(*args)
    return cursor_pos()


def drag(x1: int, y1: int, x2: int, y2: int, button: str = "left",
         duration: float = 0.35) -> None:
    global _LAST_POS
    button = (button or "left").lower()
    steps = max(2, min(40, int(max(0.05, float(duration or 0.35)) * 60)))
    try:
        if _should_use_ydotool():
            move_to(x1, y1)
            _ydotool("click", _BUTTON_YD_DOWN.get(button, "40"))
            try:
                for i in range(1, steps + 1):
                    t = i / steps
                    cx = int(round(x1 + (x2 - x1) * t))
                    cy = int(round(y1 + (y2 - y1) * t))
                    move_to(cx, cy)
                    time.sleep(max(0.005, float(duration or 0.35) / steps))
            finally:
                _ydotool("click", _BUTTON_YD_UP.get(button, "80"))
        else:
            code = _BUTTON_X11.get(button, "1")
            move_to(x1, y1)
            _xdo("mousedown", code)
            try:
                for i in range(1, steps + 1):
                    t = i / steps
                    cx = int(round(x1 + (x2 - x1) * t))
                    cy = int(round(y1 + (y2 - y1) * t))
                    _xdo("mousemove", str(cx), str(cy))
                    time.sleep(max(0.005, float(duration or 0.35) / steps))
            finally:
                _xdo("mouseup", code)
    finally:
        _LAST_POS = (int(x2), int(y2))


# ── 键盘 ────────────────────────────────────────────────────────────────────

# Linux evdev keycode 映射（KEY_*）
_YD_KEYS = {
    "ctrl": 29, "control": 29, "alt": 56, "shift": 42, "super": 125, "meta": 125,
    "win": 125, "enter": 28, "return": 28, "esc": 1, "escape": 1, "tab": 15,
    "space": 57, "backspace": 14, "delete": 111, "del": 111, "insert": 110,
    "home": 102, "end": 107, "pageup": 104, "pagedown": 109, "up": 103,
    "down": 108, "left": 105, "right": 106, "minus": 12, "equal": 13,
    "comma": 51, "period": 52, "slash": 53, "semicolon": 39, "apostrophe": 40,
    "bracketleft": 26, "bracketright": 27, "backslash": 43, "grave": 41,
    "capslock": 58, "print": 99, "pause": 119,
}
for _i, _c in enumerate("qwertyuiop"):
    _YD_KEYS[_c] = 16 + _i
for _i, _c in enumerate("asdfghjkl"):
    _YD_KEYS[_c] = 30 + _i
for _i, _c in enumerate("zxcvbnm"):
    _YD_KEYS[_c] = 44 + _i
for _i, _c in enumerate("1234567890"):
    _YD_KEYS[_c] = 2 + _i
for _i in range(1, 13):
    _YD_KEYS[f"f{_i}"] = 58 + _i - 1

_XDO_KEYS = {
    "ctrl": "ctrl", "control": "ctrl", "alt": "alt", "shift": "shift",
    "super": "super", "meta": "super", "win": "super",
    "enter": "Return", "return": "Return", "esc": "Escape", "escape": "Escape",
    "tab": "Tab", "space": "space", "backspace": "BackSpace", "delete": "Delete",
    "del": "Delete", "insert": "Insert", "home": "Home", "end": "End",
    "pageup": "Prior", "pagedown": "Next", "up": "Up", "down": "Down",
    "left": "Left", "right": "Right",
}


def _split_keys(keys) -> list[str]:
    if isinstance(keys, str):
        return [k.strip() for k in keys.split("+") if k.strip()]
    return [str(k).strip() for k in (keys or []) if str(k).strip()]


def _yd_keycode(name: str) -> int:
    n = name.strip().lower()
    if n in _YD_KEYS:
        return _YD_KEYS[n]
    if len(n) == 1:
        if n in _YD_KEYS:
            return _YD_KEYS[n]
    raise ValueError(f"不认识的按键：{name!r}")


def hotkey(keys, gap: float = 0.01) -> None:
    names = _split_keys(keys)
    if not names:
        raise ValueError("keys 不能为空")
    gap_ms = max(1, int(round(float(gap or 0.01) * 1000)))
    if _is_wayland():
        codes = [_yd_keycode(n) for n in names]
        seq = [f"{c}:1" for c in codes] + [f"{c}:0" for c in reversed(codes)]
        _ydotool("key", "-d", str(gap_ms), *seq)
    else:
        combo = "+".join(_XDO_KEYS.get(n.lower(), n) for n in names)
        r = _xdo("key", "--delay", str(gap_ms), combo)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout or "xdotool key 失败").strip())


def reject_screenshot_chord(keys: list[str]) -> None:
    """Windows 上屏蔽 PrintScreen 交给截图工具的钩子；Linux 不需要。"""
    return None


# ── 剪贴板 ──────────────────────────────────────────────────────────────────

def set_clipboard_text(text: str) -> None:
    """写剪贴板。wl-copy / xclip 默认会 fork 一个后台进程持有选择区，
    不能等它退出（否则会一直超时）。"""
    text = str(text)
    if _is_wayland():
        if not shutil.which("wl-copy"):
            raise RuntimeError("Wayland 剪贴板需要 wl-clipboard：sudo apt install wl-clipboard")
        cmd = ["wl-copy", "--type", "text/plain;charset=utf-8"]
    else:
        if not shutil.which("xclip"):
            raise RuntimeError("X11 剪贴板需要 xclip：sudo apt install xclip")
        cmd = ["xclip", "-selection", "clipboard", "-in"]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, text=True,
                         start_new_session=True)
    try:
        p.communicate(input=text, timeout=2.0)
    except subprocess.TimeoutExpired:
        # 父进程已 fork 出持权子进程时 communicate 可能等不到 EOF；别杀它
        try:
            p.stdin.close()
        except Exception:
            pass


def get_clipboard_text() -> str:
    if _is_wayland():
        if not shutil.which("wl-paste"):
            raise RuntimeError("Wayland 剪贴板需要 wl-clipboard：sudo apt install wl-clipboard")
        r = _run(["wl-paste", "--no-newline"], timeout=5.0)
        return r.stdout if r.returncode == 0 else ""
    if not shutil.which("xclip"):
        raise RuntimeError("X11 剪贴板需要 xclip：sudo apt install xclip")
    r = _run(["xclip", "-selection", "clipboard", "-o"], timeout=5.0)
    return r.stdout if r.returncode == 0 else ""


def describe_type_method(text: str) -> str:
    if _is_wayland():
        return "剪贴板粘贴" if any(ord(c) > 127 for c in str(text)) else "ydotool 键盘注入"
    return "xdotool 键盘注入"


def type_text(text: str, per_char: float = 0.0) -> None:
    text = str(text)
    if _is_wayland():
        # ydotool type 只能可靠打 ASCII；中文/Unicode 走剪贴板粘贴
        if any(ord(c) > 127 for c in text):
            set_clipboard_text(text)
            time.sleep(0.05)
            hotkey("ctrl+v")
            return
        delay = max(0, int(round(float(per_char or 0.0) * 1000)))
        _ydotool("type", "-d", str(delay), "-D", "0", "-f", "-", stdin_text=text)
    else:
        delay = max(0, int(round(float(per_char or 0.0) * 1000)))
        r = _xdo("type", "--delay", str(delay), "--", text)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or "xdotool type 失败").strip())
