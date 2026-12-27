# -*- coding: utf-8 -*-
"""
Linux 窗口层

- X11 会话：wmctrl + xdotool（窗口枚举、激活、最大化/最小化）
- GNOME Wayland 会话：通过 AT-SPI 无障碍树枚举顶层窗口（frame/dialog/window），
  坐标从 GNOME 逻辑坐标换算到物理像素（和截图一致）。
  Wayland 没有通用的窗口管理协议：窗口的激活/最大化/最小化只能尽力而为。

对外接口与 win32_window 保持一致（WindowInfo / foreground / info / list_windows /
find / activate / move_resize / set_state / state_of / client_rect_screen）。
hwnd 在 Linux 上是一个稳定的合成窗口 id（X11 是 XID，Wayland 是 pid+app+index）。
"""
from __future__ import annotations

import os
import subprocess
import time
import warnings
from dataclasses import dataclass
from typing import Any, Optional

warnings.filterwarnings("ignore", category=DeprecationWarning)

_WINDOW_ROLES = {"frame", "dialog", "window", "file chooser", "alert"}


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    pid: int
    process: str
    rect: tuple[int, int, int, int]     # left, top, right, bottom（物理像素）
    minimized: bool
    foreground: bool

    @property
    def width(self) -> int:
        return self.rect[2] - self.rect[0]

    @property
    def height(self) -> int:
        return self.rect[3] - self.rect[1]

    def describe(self) -> str:
        l, t, r, b = self.rect
        flags = []
        if self.foreground:
            flags.append("前台")
        if self.minimized:
            flags.append("最小化")
        mark = f"  [{', '.join(flags)}]" if flags else ""
        return (f"id=0x{self.hwnd:X}  {self.title or '(无标题)'}"
                f"  [{self.process}#{self.pid}]  "
                f"({l},{t})-({r},{b}) {self.width}×{self.height}{mark}")


# ── 基础工具 ────────────────────────────────────────────────────────────────

def session_type() -> str:
    t = (os.environ.get("XDG_SESSION_TYPE") or "").strip().lower()
    if t in ("wayland", "x11"):
        return t
    return "wayland" if os.environ.get("WAYLAND_DISPLAY") else "x11"


def _is_wayland() -> bool:
    return session_type() == "wayland"


def _run(cmd: list[str], timeout: float = 5.0) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _proc_name(pid: int) -> str:
    if not pid:
        return "?"
    try:
        with open(f"/proc/{int(pid)}/comm", encoding="utf-8") as f:
            return f.read().strip() or "?"
    except OSError:
        return "?"


# ── X11 ─────────────────────────────────────────────────────────────────────

def _x_prop_states(wid: int) -> set[str]:
    """读 _NET_WM_STATE（maximized / hidden 等）。"""
    try:
        r = _run(["xprop", "-id", f"0x{int(wid):x}", "_NET_WM_STATE"])
        text = r.stdout or ""
    except Exception:
        return set()
    return {tok for tok in text.replace(",", " ").split() if tok.startswith("_NET_WM_STATE_")}


def _x_active_id() -> Optional[int]:
    try:
        r = _run(["xdotool", "getactivewindow"])
        if r.returncode == 0 and r.stdout.strip().isdigit():
            return int(r.stdout.strip())
    except Exception:
        pass
    return None


def _x_info_by_tools(wid: int, fg: Optional[int] = None) -> Optional[WindowInfo]:
    """无窗口管理器（或 wmctrl 不可用）时用 xdotool 读窗口属性。"""
    wid = int(wid)
    try:
        name = _run(["xdotool", "getwindowname", str(wid)]).stdout.strip()
        pid_s = _run(["xdotool", "getwindowpid", str(wid)]).stdout.strip()
        pid = int(pid_s) if pid_s.isdigit() else 0
        geo = _run(["xdotool", "getwindowgeometry", "--shell", str(wid)]).stdout
        vals = {}
        for line in geo.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip()
        x, y = int(vals.get("X", 0)), int(vals.get("Y", 0))
        ww, hh = int(vals.get("WIDTH", 1)), int(vals.get("HEIGHT", 1))
    except Exception:
        return None
    states = _x_prop_states(wid)
    if fg is None:
        fg = _x_active_id()
    return WindowInfo(wid, name, pid, _proc_name(pid),
                      (x, y, x + max(1, ww), y + max(1, hh)),
                      "_NET_WM_STATE_HIDDEN" in states, wid == fg)


def _x_list() -> list[WindowInfo]:
    out: list[WindowInfo] = []
    try:
        r = _run(["wmctrl", "-lGp"])
    except FileNotFoundError:
        r = None
    if r is not None and r.returncode == 0 and r.stdout.strip():
        fg = _x_active_id()
        for line in r.stdout.splitlines():
            parts = line.rstrip("\n").split(None, 8)
            if len(parts) < 8:
                continue
            try:
                wid = int(parts[0], 16)
                pid = int(parts[2])
                x, y, w, h = (int(v) for v in parts[3:7])
            except ValueError:
                continue
            title = parts[8] if len(parts) > 8 else ""
            states = _x_prop_states(wid)
            out.append(WindowInfo(
                hwnd=wid, title=title, pid=pid, process=_proc_name(pid),
                rect=(x, y, x + max(1, w), y + max(1, h)),
                minimized="_NET_WM_STATE_HIDDEN" in states,
                foreground=(wid == fg),
            ))
    if out:
        return out
    # 兜底：xdotool 按窗口名搜索（.* 匹配所有可见窗口）
    try:
        fg = _x_active_id()
        r2 = _run(["xdotool", "search", "--onlyvisible", "--name", ".*"])
        for line in r2.stdout.splitlines():
            s = line.strip()
            if not s.isdigit():
                continue
            info = _x_info_by_tools(int(s), fg)
            if info is not None:
                out.append(info)
    except Exception:
        pass
    return out


def _x_info(wid: int) -> WindowInfo:
    for w in _x_list():
        if w.hwnd == int(wid):
            return w
    info = _x_info_by_tools(int(wid))
    if info is None:
        raise ValueError(f"窗口 {wid} 不存在")
    return info


def _x_set_state(wid: int, action: str) -> bool:
    act = (action or "").lower()
    if act in ("activate", "focus", "show"):
        return activate(wid)
    hexid = f"0x{int(wid):x}"
    try:
        if act in ("maximize", "max"):
            r = _run(["wmctrl", "-i", "-r", hexid, "-b",
                      "add,maximized_vert,maximized_horz"])
        elif act in ("minimize", "min"):
            r = _run(["xdotool", "windowminimize", str(int(wid))])
        elif act in ("restore", "normal", "unmaximize"):
            _run(["wmctrl", "-i", "-r", hexid, "-b",
                  "remove,maximized_vert,maximized_horz"])
            r = _run(["xdotool", "windowmap", str(int(wid))])
        else:
            raise ValueError(f"不认识的动作：{action!r}（可用 maximize / minimize / restore / activate）")
        return r.returncode == 0
    except FileNotFoundError:
        return False


# ── Wayland / AT-SPI ────────────────────────────────────────────────────────

_A11Y_CACHE: dict[int, dict[str, Any]] = {}


def _atspi():
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi
    return Atspi


def _scale() -> float:
    try:
        from . import screen as S
        return float(S.wayland_scale() or 1.0)
    except Exception:
        return 1.0


def _states_of(win, Atspi) -> set[str]:
    states = set()
    try:
        ss = win.get_state_set()
        for name in ("ACTIVE", "ICONIFIED", "FOCUSED", "SHOWING", "VISIBLE", "ENABLED"):
            if hasattr(Atspi.StateType, name) and ss.contains(getattr(Atspi.StateType, name)):
                states.add(name)
    except Exception:
        pass
    return states


def _a11y_windows() -> list[WindowInfo]:
    """枚举 AT-SPI 应用下的顶层窗口。"""
    try:
        Atspi = _atspi()
        desktop = Atspi.get_desktop(0)
    except Exception:
        return []
    scale = _scale()
    recs: list[dict[str, Any]] = []
    try:
        n_apps = desktop.get_child_count()
    except Exception:
        return []
    for ai in range(n_apps):
        try:
            app = desktop.get_child_at_index(ai)
        except Exception:
            continue
        if app is None:
            continue
        app_name = ""
        try:
            app_name = app.get_name() or ""
        except Exception:
            pass
        if app_name == "gnome-shell":
            continue
        try:
            pid = int(app.get_process_id())
        except Exception:
            pid = 0
        proc = _proc_name(pid)
        try:
            n_win = app.get_child_count()
        except Exception:
            n_win = 0
        for j in range(n_win):
            try:
                w = app.get_child_at_index(j)
            except Exception:
                continue
            if w is None:
                continue
            try:
                role = (w.get_role_name() or "").lower()
            except Exception:
                role = ""
            if role not in _WINDOW_ROLES:
                continue
            try:
                title = w.get_name() or ""
            except Exception:
                title = ""
            try:
                ext = w.get_component().get_extents(Atspi.CoordType.SCREEN)
                lx, ly, lw, lh = int(ext.x), int(ext.y), int(ext.width), int(ext.height)
            except Exception:
                continue
            if lw <= 0 or lh <= 0:
                continue
            x1 = int(round(lx * scale))
            y1 = int(round(ly * scale))
            x2 = int(round((lx + lw) * scale))
            y2 = int(round((ly + lh) * scale))
            states = _states_of(w, Atspi)
            recs.append({
                "app": app, "win": w, "pid": pid, "process": proc,
                "title": title, "role": role, "states": states,
                "rect": (x1, y1, x2, y2), "ai": ai, "j": j,
            })

    fg_id = _detect_foreground_id(recs, Atspi)
    _A11Y_CACHE.clear()
    out = []
    for rec in recs:
        wid = _stable_id(rec)
        rec["hwnd"] = wid
        rec["foreground"] = (wid == fg_id)
        _A11Y_CACHE[wid] = rec
        out.append(WindowInfo(
            hwnd=wid, title=rec["title"], pid=rec["pid"], process=rec["process"],
            rect=rec["rect"], minimized=("ICONIFIED" in rec["states"]),
            foreground=rec["foreground"],
        ))
    return out


def _stable_id(rec: dict[str, Any]) -> int:
    # 稳定的合成 id：进程号 + 应用序号 + 窗口序号（标题变了也不变）
    pid = int(rec.get("pid") or 0)
    ai = int(rec.get("ai") or 0)
    j = int(rec.get("j") or 0)
    return ((pid & 0xFFFF) << 24) | ((ai & 0xFF) << 16) | (j & 0xFFFF)


def _detect_foreground_id(recs: list[dict[str, Any]], Atspi) -> Optional[int]:
    # 1) 顶层窗口自带 ACTIVE/FOCUSED 状态
    for rec in recs:
        if "ACTIVE" in rec["states"] or "FOCUSED" in rec["states"]:
            return _stable_id(rec)
    # 2) 找各应用里带 FOCUSED 的子控件，看它落在哪个窗口矩形里
    focused_state = getattr(Atspi.StateType, "FOCUSED", None)
    showing_state = getattr(Atspi.StateType, "SHOWING", None)
    if focused_state is None:
        return None
    scale = _scale()
    seen_apps = set()
    for rec in recs:
        app = rec["app"]
        key = id(app)
        if key in seen_apps:
            continue
        seen_apps.add(key)
        try:
            n_win = app.get_child_count()
        except Exception:
            continue
        for j in range(n_win):
            try:
                w = app.get_child_at_index(j)
            except Exception:
                continue
            if w is None:
                continue
            # 广度优先找 FOCUSED 节点（限深度/数量，避免大界面卡住）
            stack = [(w, 0)]
            count = 0
            while stack and count < 600:
                node, depth = stack.pop(0)
                count += 1
                try:
                    ss = node.get_state_set()
                    if ss.contains(focused_state):
                        ext = node.get_component().get_extents(Atspi.CoordType.SCREEN)
                        cx = (ext.x + ext.width / 2) * scale
                        cy = (ext.y + ext.height / 2) * scale
                        for r in recs:
                            if r["app"] is app:
                                x1, y1, x2, y2 = r["rect"]
                                if x1 <= cx <= x2 and y1 <= cy <= y2:
                                    return _stable_id(r)
                except Exception:
                    pass
                if depth >= 6:
                    continue
                try:
                    nc = node.get_child_count()
                except Exception:
                    nc = 0
                for k in range(min(nc, 60)):
                    try:
                        child = node.get_child_at_index(k)
                    except Exception:
                        continue
                    if child is not None:
                        if showing_state is not None:
                            try:
                                if not child.get_state_set().contains(showing_state):
                                    continue
                            except Exception:
                                pass
                        stack.append((child, depth + 1))
    return None


def a11y_window(hwnd: int) -> Optional[dict[str, Any]]:
    """给 linux_uia 用：拿到某个合成 id 对应的 AT-SPI 窗口记录。"""
    hwnd = int(hwnd)
    if hwnd in _A11Y_CACHE:
        return _A11Y_CACHE[hwnd]
    _a11y_windows()
    return _A11Y_CACHE.get(hwnd)


# ── 对外接口（与 win32_window 对齐）─────────────────────────────────────────

def foreground() -> Optional[WindowInfo]:
    if not _is_wayland():
        wid = _x_active_id()
        if not wid:
            return None
        try:
            return _x_info(wid)
        except Exception:
            return None
    recs = _a11y_windows()
    for w in recs:
        if w.foreground:
            return w
    return None


def info(hwnd: int) -> WindowInfo:
    if not _is_wayland():
        return _x_info(int(hwnd))
    hwnd = int(hwnd)
    rec = a11y_window(hwnd)
    if rec is None:
        raise ValueError(f"窗口 {hwnd} 不存在（AT-SPI 里找不到；可能已关闭或没有暴露无障碍树）")
    return WindowInfo(hwnd, rec["title"], rec["pid"], rec["process"], rec["rect"],
                      "ICONIFIED" in rec["states"],
                      False)


def list_windows(only_titled: bool = True, include_tool_windows: bool = False,
                 limit: int = 60) -> list[WindowInfo]:
    if not _is_wayland():
        out = _x_list()
        if only_titled:
            out = [w for w in out if w.title.strip()]
        out.sort(key=lambda w: (not w.foreground, w.title.lower()))
        return out[:limit]
    out = _a11y_windows()
    if only_titled:
        out = [w for w in out if w.title.strip()]
    out.sort(key=lambda w: (not w.foreground, w.title.lower()))
    return out[:limit]


def find(query: str, limit: int = 20) -> list[WindowInfo]:
    q = (query or "").strip().lower()
    if not q:
        return []
    hits = [w for w in list_windows(only_titled=True, limit=400)
            if q in w.title.lower() or q in w.process.lower()]
    return hits[:limit]


def activate(hwnd: int, timeout: float = 2.0) -> bool:
    if not _is_wayland():
        try:
            r = _run(["xdotool", "windowactivate", "--sync", str(int(hwnd))],
                     timeout=max(1.0, timeout))
            return r.returncode == 0
        except Exception:
            return False
    rec = a11y_window(int(hwnd))
    if rec is None:
        return False
    try:
        comp = rec["win"].get_component()
        fn = getattr(comp, "grab_focus", None)
        if fn is None:
            return False
        fn()
        time.sleep(0.15)
        return True
    except Exception:
        return False


def move_resize(hwnd: int, x: int, y: int, width: int, height: int) -> None:
    if _is_wayland():
        raise NotImplementedError("GNOME Wayland 下无法通过公共协议移动/缩放窗口")
    try:
        _run(["wmctrl", "-i", "-r", f"0x{int(hwnd):x}", "-e",
              f"0,{int(x)},{int(y)},{max(1, int(width))},{max(1, int(height))}"])
    except FileNotFoundError:
        pass


def set_state(hwnd: int, action: str) -> bool:
    if not _is_wayland():
        return _x_set_state(int(hwnd), action)
    act = (action or "").lower()
    if act in ("activate", "focus", "show"):
        return activate(int(hwnd))
    # GNOME Wayland 的公开协议没有最大化/最小化入口
    return False


def state_of(hwnd: int) -> str:
    if not _is_wayland():
        states = _x_prop_states(int(hwnd))
        if "_NET_WM_STATE_HIDDEN" in states:
            return "minimized"
        if "_NET_WM_STATE_MAXIMIZED_VERT" in states and \
           "_NET_WM_STATE_MAXIMIZED_HORZ" in states:
            return "maximized"
        return "normal"
    rec = a11y_window(int(hwnd))
    if rec is None:
        return "normal"
    if "ICONIFIED" in rec["states"]:
        return "minimized"
    return "normal"


def client_rect_screen(hwnd: int) -> tuple[int, int, int, int]:
    """Linux 没有「客户区 vs 边框」的通用区分，返回整窗矩形。"""
    w = info(int(hwnd))
    return w.rect[0], w.rect[1], w.width, w.height
