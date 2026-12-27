# -*- coding: utf-8 -*-
"""
截屏层：拿屏幕图像，并支持"标记观察区域"

用 mss（已在环境里）抓屏。返回 PNG 字节或 PIL 图像。
坐标系：全屏物理像素，原点在主屏左上角（overlay/win32_input 同约定）。
"""
from __future__ import annotations

import ctypes
import io
import os
import sys
import time
import urllib.parse
from ctypes import wintypes
from dataclasses import dataclass
from typing import Optional

IS_WINDOWS = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")


def _ensure_dpi_aware() -> None:
    """
    任何截图/量窗口的代码路径都要先保证 DPI 感知。

    ⚠ 这个坑我踩了四次（观察框位置、录制器窗口、光标落点、截图尺寸），
    每次现象不同、根因相同：**验证的进程不感知 DPI，读到虚拟化坐标**
    （150% 屏上是真实值的 2/3）。典型症状是"明明该对却差 1.5 倍"。

    正常情况走 win32_input 的 import 副作用就够了（它会设一次）；
    这里是兜底 —— 有些脚本只 import 本模块，不碰 win32_input。
    """
    if not IS_WINDOWS:
        return
    try:
        from .win32_input import _DPI_LEVEL  # noqa: F401  已被 import 侧设过
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


_ensure_dpi_aware()


@dataclass
class Monitor:
    index: int
    left: int
    top: int
    width: int
    height: int
    is_primary: bool



# ---------------------------------------------------------------- Linux/Wayland
def is_wayland() -> bool:
    t = (os.environ.get("XDG_SESSION_TYPE") or "").strip().lower()
    if t == "wayland":
        return True
    if t == "x11":
        return False
    return bool(os.environ.get("WAYLAND_DISPLAY"))


def _display_config():
    """GNOME Mutter DisplayConfig：返回 (monitors, logical_monitors)。"""
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    res = bus.call_sync(
        "org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
        "org.gnome.Mutter.DisplayConfig", "GetCurrentState", None, None,
        Gio.DBusCallFlags.NONE, 2000, None)
    serial, monitors, logical, props = res.unpack()
    return monitors, logical


def wayland_scale() -> float:
    """主显示器缩放比例（物理像素 / 逻辑像素）。"""
    if not (IS_LINUX and is_wayland()):
        return 1.0
    try:
        monitors, logical = _display_config()
        for lm in logical:
            if len(lm) >= 5 and lm[4]:
                return float(lm[2] or 1.0)
        if logical:
            return float(logical[0][2] or 1.0)
    except Exception:
        pass
    return 1.0


def _wayland_monitors() -> list["Monitor"]:
    monitors, logical = _display_config()
    current = {}
    for m in monitors:
        try:
            conn = m[0][0]
            modes = m[1]
            for mode in modes:
                props = mode[6] if len(mode) > 6 else {}
                if props.get("is-current"):
                    current[conn] = (int(mode[1]), int(mode[2]))
                    break
        except Exception:
            continue
    out = []
    minx = miny = 0
    maxx = maxy = 0
    for i, lm in enumerate(logical):
        try:
            lx, ly, scale, transform = int(lm[0]), int(lm[1]), float(lm[2]), int(lm[3])
            primary = bool(lm[4])
            specs = lm[5] or []
            conn = specs[0][0] if specs else ""
            w, h = current.get(conn, (0, 0))
            if transform in (1, 3):
                w, h = h, w
            x = int(round(lx * scale))
            y = int(round(ly * scale))
            if not w or not h:
                w = int(round(1920 * scale))
                h = int(round(1080 * scale))
            out.append(Monitor(i + 1, x, y, w, h, primary))
            minx = min(minx, x)
            miny = min(miny, y)
            maxx = max(maxx, x + w)
            maxy = max(maxy, y + h)
        except Exception:
            continue
    left, top = minx, miny
    width, height = max(1, maxx - minx), max(1, maxy - miny)
    return [Monitor(0, left, top, width, height, True)] + out


def _portal_screenshot_path(timeout: float = 10.0) -> str:
    """调用 xdg-desktop-portal Screenshot（非交互），返回保存的图片路径。"""
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    unique = bus.get_unique_name()[1:].replace(".", "_")
    token = "dmcp" + str(int(time.time() * 1000))
    req = f"/org/freedesktop/portal/desktop/request/{unique}/{token}"
    loop = GLib.MainLoop()
    out = {}

    def on_sig(conn, sender, obj, iface, signame, params):
        code, results = params.unpack()
        out.update(code=code, results=results)
        loop.quit()

    sub = bus.signal_subscribe(
        "org.freedesktop.portal.Desktop", "org.freedesktop.portal.Request",
        "Response", req, None, Gio.DBusSignalFlags.NONE, on_sig)
    opts = {"handle_token": GLib.Variant("s", token),
            "interactive": GLib.Variant("b", False)}
    params = GLib.Variant("(sa{sv})", ("", opts))
    try:
        bus.call_sync(
            "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
            "org.freedesktop.portal.Screenshot", "Screenshot", params,
            GLib.VariantType("(o)"), Gio.DBusCallFlags.NONE, 5000, None)
        GLib.timeout_add_seconds(int(max(1, timeout)), lambda: (loop.quit(), False)[1])
        loop.run()
    finally:
        bus.signal_unsubscribe(sub)
    if out.get("code") != 0:
        raise RuntimeError(f"portal 截图失败（code={out.get('code')}）")
    uri = (out.get("results") or {}).get("uri")
    if not uri:
        raise RuntimeError("portal 截图没有返回 uri")
    path = urllib.parse.unquote(urllib.parse.urlparse(uri).path)
    if not os.path.exists(path):
        raise RuntimeError(f"portal 截图文件不存在：{path}")
    return path


def _grab_wayland(monitor: int = 0, region=None):
    """Wayland/GNOME：用 portal 截整屏，再按区域裁剪。"""
    from PIL import Image
    path = _portal_screenshot_path()
    try:
        img = Image.open(path).convert("RGB")
        img.load()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    if region is not None:
        left, top, w, h = (int(v) for v in region)
        w = max(1, w)
        h = max(1, h)
        # 区域坐标是虚拟桌面物理坐标，转换为图像内坐标
        try:
            bounds = virtual_bounds()
            ox, oy = bounds[0], bounds[1]
        except Exception:
            ox = oy = 0
        img = img.crop((left - ox, top - oy, left - ox + w, top - oy + h))
        return img
    mons = _wayland_monitors()
    if monitor == 0:
        return img
    if monitor < 0 or monitor >= len(mons):
        raise ValueError(f"monitor 越界：{monitor}（共 {len(mons)} 个，0=整个桌面）")
    m = mons[monitor]
    try:
        bounds = mons[0]
        ox, oy = bounds.left, bounds.top
    except Exception:
        ox = oy = 0
    return img.crop((m.left - ox, m.top - oy, m.left - ox + m.width, m.top - oy + m.height))


def _sct():
    import mss
    return mss.mss()


def monitors() -> list[Monitor]:
    """列出所有显示器（索引 0 是"整个虚拟桌面"，1..n 是各个屏幕）"""
    if IS_LINUX and is_wayland():
        try:
            return _wayland_monitors()
        except Exception:
            pass
    with _sct() as s:
        out = []
        for i, m in enumerate(s.monitors):
            out.append(Monitor(i, m["left"], m["top"], m["width"], m["height"], i == 1))
        return out


def virtual_bounds() -> tuple[int, int, int, int]:
    """整个虚拟桌面的 (left, top, width, height)"""
    if IS_LINUX and is_wayland():
        try:
            mons = _wayland_monitors()
            m = mons[0]
            return m.left, m.top, m.width, m.height
        except Exception:
            pass
    with _sct() as s:
        m = s.monitors[0]
        return m["left"], m["top"], m["width"], m["height"]


def _cloak_frame(region: Optional[tuple[int, int, int, int]]) -> None:
    """
    截图前的"斗篷"—— 曾经用来把观察框挪出画面，免得 agent 看见自己的框。

    **现在不需要了**：观察框由 Electron 渲染，带 setContentProtection(true)
    （等价 WDA_EXCLUDEFROMCAPTURE），我截图本来就拍不到它。
    保留这个空函数是为了不动调用点，也留个位置说明这件事的来龙去脉 ——
    Tk 时代必须手动挪（Tk 没有采集排除），换 Electron 之后这条自动消失。
    """
    return


def grab(monitor: int = 0, region: Optional[tuple[int, int, int, int]] = None,
         hide_frame: bool = True):
    """
    截屏，返回 PIL.Image（RGB）。

    monitor: 0 = 整个虚拟桌面；1..n = 单个显示器
    region:  可选 (left, top, width, height)，全屏物理像素；给了就优先用它
    hide_frame: 截图前把观察框移出画面（只在它会入画时才动）
    """
    if IS_LINUX and is_wayland():
        return _grab_wayland(monitor, region)

    from PIL import Image

    if hide_frame:
        area = region
        if area is None:
            try:
                with _sct() as s:
                    m = s.monitors[monitor]
                    area = (m["left"], m["top"], m["width"], m["height"])
            except Exception:
                area = None
        _cloak_frame(area)

    try:
        with _sct() as s:
            if region is not None:
                left, top, w, h = region
                area = {"left": int(left), "top": int(top),
                        "width": max(1, int(w)), "height": max(1, int(h))}
            else:
                idx = int(monitor)
                if idx < 0 or idx >= len(s.monitors):
                    raise ValueError(f"monitor 越界：{idx}（共 {len(s.monitors)} 个，0=整个桌面）")
                area = s.monitors[idx]
            shot = s.grab(area)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    finally:
        # 观察框不用再"放回去"了：Electron 版带采集排除，截图拍不到它，
        # 也就不需要先挪开（Tk 时代那套 cloak/resume 已随 overlay.py 一起退休）
        pass
    return img


def to_png_bytes(img, max_width: int = 0, quality_scale: float = 1.0) -> bytes:
    """
    转成 PNG 字节。max_width > 0 时按比例缩小（省 token）。

    图像走 MCP 的 image content 返回给模型，所以尺寸直接决定成本：
    2560×1600 的原图会让上下文吃紧，缩到 1280 宽足够看清界面结构。
    """
    if max_width and img.width > max_width:
        ratio = max_width / img.width
        img = img.resize((max_width, max(1, int(img.height * ratio))), 1)   # LANCZOS
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def content_stats(img) -> dict:
    """
    粗略判断截图里有没有"真内容"。

    为什么需要：最小化的窗口用 PrintWindow 只能截到标题栏一条（几百字节、
    近乎纯色），agent 看到会误判成"窗口里什么都没有"，然后去点不存在的控件。
    PNG 体积不可靠 —— 一张纯色 2560×1600 也能压到几 KB，所以要看像素统计。
    """
    try:
        from PIL import ImageStat
        st = ImageStat.Stat(img.convert("L"))
        mean = st.mean[0]
        stddev = st.stddev[0]
        return {"mean": round(mean, 1), "stddev": round(stddev, 1),
                "blank": stddev < 3.0}
    except Exception:
        return {"mean": -1, "stddev": -1, "blank": False}


def scale_note():
    """DPI 缩放说明（写进工具输出，帮模型换算坐标）"""
    if IS_LINUX and is_wayland():
        try:
            sc = wayland_scale()
            if abs(sc - 1.0) > 0.001:
                return f"（GNOME 缩放 {sc:.4g}；截图与坐标均为物理像素）"
        except Exception:
            pass
        return ""
    if not IS_WINDOWS:
        return ""
    import ctypes
    u = ctypes.windll.user32
    dpi = u.GetDpiForSystem() if hasattr(u, "GetDpiForSystem") else 96
    if dpi and dpi != 96:
        return f"（系统 DPI {dpi}，缩放 {dpi / 96:.0%}；截图为物理像素）"
    return ""


# ---------------------------------------------------------------- 窗口截图
PW_RENDERFULLCONTENT = 0x00000002      # 让窗口把完整内容（含 DirectComposition）画进来
BI_RGB = 0
DIB_RGB_COLORS = 0


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def _gdi():
    import ctypes
    u = ctypes.WinDLL("user32", use_last_error=True)
    g = ctypes.WinDLL("gdi32", use_last_error=True)
    g.CreateCompatibleDC.argtypes = [wintypes.HDC]
    g.CreateCompatibleDC.restype = wintypes.HDC
    g.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
                                   ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD]
    g.CreateDIBSection.restype = wintypes.HBITMAP
    g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    g.SelectObject.restype = wintypes.HGDIOBJ
    g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    g.DeleteDC.argtypes = [wintypes.HDC]
    u.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    u.PrintWindow.restype = wintypes.BOOL
    return u, g


def grab_window(hwnd: int, crop_client: bool = False):
    """
    截取指定窗口。

    走 `PrintWindow(PW_RENDERFULLCONTENT)`：让窗口**自己重绘**到内存 DC。
    所以即使窗口被别的窗口挡住、或一部分在屏幕外，也能拿到完整内容 ——
    普通抓屏做不到，而 agent 操作窗口时恰恰需要这个。

    crop_client=True 时按客户区裁掉标题栏和边框（点控件时坐标对得上）。
    少数老程序不支持 PrintWindow，会抛 OSError，由调用方决定是否退回屏幕截图。
    """
    if IS_LINUX:
        from PIL import Image
        from . import linux_window as LW
        w = LW.info(int(hwnd))
        if w.minimized:
            raise OSError("窗口已最小化，画面不可用；先 desktop_focus_window 还原")
        x1, y1, x2, y2 = w.rect
        img = grab(monitor=0)
        left, top, _, _ = virtual_bounds()
        ix1, iy1 = x1 - left, y1 - top
        ix2, iy2 = x2 - left, y2 - top
        ix1 = max(0, min(img.width, ix1))
        iy1 = max(0, min(img.height, iy1))
        ix2 = max(0, min(img.width, ix2))
        iy2 = max(0, min(img.height, iy2))
        if ix2 <= ix1 or iy2 <= iy1:
            raise OSError("窗口不在当前可见屏幕范围内")
        return img.crop((ix1, iy1, ix2, iy2))

    import ctypes
    from PIL import Image

    from .win32_window import client_rect_screen, info as win_info

    u, g = _gdi()
    w = win_info(int(hwnd))
    x1, y1, x2, y2 = w.rect
    width, height = max(1, x2 - x1), max(1, y2 - y1)

    hdc_screen = u.GetDC(None)
    hdc_mem = g.CreateCompatibleDC(hdc_screen)
    if not hdc_mem:
        u.ReleaseDC(None, hdc_screen)
        raise OSError("CreateCompatibleDC 失败")

    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = width
    bmi.bmiHeader.biHeight = -height          # 负数 = 自上而下，省一次翻转
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB

    bits = ctypes.c_void_p()
    hbmp = g.CreateDIBSection(hdc_screen, ctypes.byref(bmi), DIB_RGB_COLORS,
                              ctypes.byref(bits), None, 0)
    if not hbmp or not bits:
        g.DeleteDC(hdc_mem)
        u.ReleaseDC(None, hdc_screen)
        raise OSError("CreateDIBSection 失败")

    old = g.SelectObject(hdc_mem, hbmp)
    try:
        got = u.PrintWindow(wintypes.HWND(int(hwnd)), hdc_mem, PW_RENDERFULLCONTENT)
        if not got:
            got = u.PrintWindow(wintypes.HWND(int(hwnd)), hdc_mem, 0)
        if not got:
            raise OSError(f"PrintWindow 失败（hwnd={hwnd}）—— 该程序可能禁止被截取")
        raw = ctypes.string_at(bits, width * height * 4)
        img = Image.frombuffer("RGBA", (width, height), raw, "raw", "BGRA", 0, 1).convert("RGB")
    finally:
        if old:
            g.SelectObject(hdc_mem, old)
        g.DeleteObject(hbmp)
        g.DeleteDC(hdc_mem)
        u.ReleaseDC(None, hdc_screen)

    if crop_client:
        cx, cy, cw, ch = client_rect_screen(int(hwnd))
        left = max(0, cx - x1)
        top = max(0, cy - y1)
        right = min(width, left + max(1, cw))
        bottom = min(height, top + max(1, ch))
        if right > left and bottom > top:
            img = img.crop((left, top, right, bottom))
    return img
