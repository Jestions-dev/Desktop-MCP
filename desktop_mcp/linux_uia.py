# -*- coding: utf-8 -*-
"""
Linux 无障碍层（AT-SPI2）

对应 Windows 的 uia.py：给 agent 一棵纯文本控件树，按 index 点控件 / 写文本 /
等控件出现。Linux 上没有 UI Automation，GNOME 用的是 AT-SPI2（pyatspi / gi）。
索引只在同一份快照里有效；操作前按同样的参数重走一遍树，并核对「身份证」。
"""
from __future__ import annotations

import time
import warnings
from typing import Any, Optional

from . import linux_input as I
from . import linux_window as W

warnings.filterwarnings("ignore", category=DeprecationWarning)


class UiaError(Exception):
    """AT-SPI 不可用或操作失败。"""


def _atspi():
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi
    return Atspi


def available() -> tuple[bool, str]:
    try:
        _atspi()
        return True, "AT-SPI2"
    except Exception as exc:  # noqa: BLE001
        return False, f"gi.Atspi 不可用（{exc}）；Linux 需要 python3-gi + gir1.2-atspi-2.0"


def _need() -> None:
    ok, why = available()
    if not ok:
        raise UiaError(why)


def _scale() -> float:
    if W.session_type() != "wayland":
        return 1.0
    return float(W._scale() or 1.0)


def _rect_of(node) -> Optional[tuple[int, int, int, int]]:
    try:
        ext = node.get_component().get_extents(_atspi().CoordType.SCREEN)
        x, y = int(ext.x), int(ext.y)
        w, h = int(ext.width), int(ext.height)
    except Exception:
        return None
    if w < 0 or h < 0:
        return None
    s = _scale()
    if abs(s - 1.0) > 0.001:
        x = int(round(x * s))
        y = int(round(y * s))
        w = int(round(w * s))
        h = int(round(h * s))
    return x, y, w, h


_ROLE_NAMES = {
    "push button": "Button", "entry": "Edit", "text": "Text", "label": "Text",
    "frame": "Window", "dialog": "Dialog", "menu item": "MenuItem",
    "check box": "CheckBox", "radio button": "RadioButton",
    "combo box": "ComboBox", "list item": "ListItem", "page tab": "TabItem",
    "toggle button": "ToggleButton", "link": "Hyperlink", "table": "Table",
    "tree item": "TreeItem", "scroll bar": "ScrollBar", "slider": "Slider",
    "spin button": "Spinner", "password text": "Edit", "document web": "Document",
    "panel": "Panel", "filler": "Panel", "separator": "Separator",
}


def _role_of(node) -> str:
    try:
        raw = (node.get_role_name() or "").strip().lower()
    except Exception:
        raw = ""
    return _ROLE_NAMES.get(raw, raw or "Unknown")


def _type_of(node) -> str:
    return _role_of(node)


def _name_of(node) -> str:
    try:
        return str(node.get_name() or "")
    except Exception:
        return ""


def _states_of(node) -> set[str]:
    Atspi = _atspi()
    out = set()
    try:
        ss = node.get_state_set()
        for name in ("ENABLED", "SHOWING", "VISIBLE", "FOCUSED", "FOCUSABLE",
                     "CHECKABLE", "CHECKED", "SELECTABLE", "SELECTED", "EDITABLE",
                     "ICONIFIED", "ACTIVE", "MODAL", "EXPANDED"):
            if hasattr(Atspi.StateType, name) and ss.contains(getattr(Atspi.StateType, name)):
                out.add(name)
    except Exception:
        pass
    return out


def _flags(node) -> str:
    marks = []
    try:
        if node.get_n_actions():
            marks.append("⚡")
    except Exception:
        try:
            a = node.get_action_iface()
            if a and a.get_n_actions():
                marks.append("⚡")
        except Exception:
            pass
    try:
        if node.get_editable_text_iface() or "EDITABLE" in _states_of(node):
            marks.append("✎")
    except Exception:
        pass
    st = _states_of(node)
    if "CHECKABLE" in st:
        marks.append("✔")
    if "SELECTABLE" in st:
        marks.append("◎")
    return "".join(marks)


def _showing(node) -> bool:
    try:
        ss = node.get_state_set()
        Atspi = _atspi()
        if hasattr(Atspi.StateType, "SHOWING"):
            return ss.contains(Atspi.StateType.SHOWING)
    except Exception:
        pass
    return True


def _walk(root, max_depth: int, max_nodes: int, include_offscreen: bool):
    out: list[tuple[int, Any]] = []
    queue: list[tuple[Any, int]] = [(root, 0)]
    while queue and len(out) < max_nodes:
        node, depth = queue.pop(0)
        out.append((depth, node))
        if depth >= max_depth:
            continue
        try:
            n = node.get_child_count()
        except Exception:
            n = 0
        for i in range(n):
            try:
                child = node.get_child_at_index(i)
            except Exception:
                continue
            if child is None:
                continue
            if not include_offscreen and not _showing(child):
                continue
            queue.append((child, depth + 1))
    return out[:max_nodes]


def _label(text: str, limit: int = 52) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _format(nodes, title: str, window_id: int, limit: int, truncated: bool) -> str:
    lines = [
        f"AT-SPI 快照 · 「{_label(title, 40)}」 id=0x{int(window_id):X} · {len(nodes)} 个节点"
        + ("（到上限截断，调大 max_nodes 看更多）" if truncated else ""),
        "坐标系：全屏物理像素，原点主屏左上角。索引只对这份快照有效。",
        "⚡可点 ✎可写 ✔可勾 ◎可选中",
    ]
    for index, (depth, node) in enumerate(nodes):
        ctype = _type_of(node)
        name = _label(_name_of(node))
        rect = _rect_of(node)
        where = f" @{rect[0]},{rect[1]},{rect[2]}x{rect[3]}" if rect else ""
        marks = _flags(node)
        suffix = f"  {marks}" if marks else ""
        lines.append(f"{'  ' * depth}[{index}] {ctype} {name!r}{where}{suffix}")
    return "\n".join(lines)


def _find_a11y_window(pid: int, title: str):
    Atspi = _atspi()
    desktop = Atspi.get_desktop(0)
    try:
        n_apps = desktop.get_child_count()
    except Exception:
        n_apps = 0
    apps = []
    for ai in range(n_apps):
        try:
            app = desktop.get_child_at_index(ai)
            if app is not None:
                apps.append(app)
        except Exception:
            continue
    # 先按 pid 找
    for app in apps:
        try:
            apid = int(app.get_process_id())
        except Exception:
            apid = 0
        if pid and apid != pid:
            continue
        try:
            n = app.get_child_count()
        except Exception:
            continue
        for j in range(n):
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
            if role not in ("frame", "dialog", "window", "file chooser", "alert"):
                continue
            try:
                wtitle = w.get_name() or ""
            except Exception:
                wtitle = ""
            if title and wtitle and (title.lower() in wtitle.lower() or wtitle.lower() in title.lower()):
                return w, wtitle
    # 再按标题找
    if title:
        for app in apps:
            try:
                n = app.get_child_count()
            except Exception:
                continue
            for j in range(n):
                try:
                    w = app.get_child_at_index(j)
                except Exception:
                    continue
                if w is None:
                    continue
                try:
                    role = (w.get_role_name() or "").lower()
                    wtitle = w.get_name() or ""
                except Exception:
                    continue
                if role in ("frame", "dialog", "window", "file chooser", "alert") and \
                        title.lower() in wtitle.lower():
                    return w, wtitle
    return None, ""


def _resolve_window(window: Any):
    if W.session_type() == "wayland" and isinstance(window, int) and not isinstance(window, bool):
        rec = W.a11y_window(int(window))
        if rec is not None:
            return rec["win"], int(window), rec["title"]
    if isinstance(window, bool) or window is None:
        fg = W.foreground()
        if fg is None:
            raise UiaError("当前没有前台窗口")
        wi = fg
    elif isinstance(window, int):
        wi = W.info(int(window))
    else:
        q = str(window).strip()
        if not q:
            raise UiaError("window 不能是空字符串")
        hits = W.find(q, limit=1)
        if not hits:
            raise UiaError(f"没有标题或进程名匹配 {q!r} 的窗口")
        wi = hits[0]
    root, title = _find_a11y_window(wi.pid, wi.title)
    if root is None:
        raise UiaError(
            f"AT-SPI 里找不到窗口「{wi.title or '(无标题)'}」"
            f"（{wi.process}#{wi.pid}）—— 该程序可能没有开启无障碍树")
    return root, wi.hwnd, (title or wi.title)


_LAST: dict[str, Any] = {"hwnd": None, "max_depth": 6, "max_nodes": 300,
                         "offscreen": False, "identity": []}


def _identity(node) -> tuple:
    rect = _rect_of(node)
    return (_type_of(node), _name_of(node), rect)


def snapshot(window: Any = None, max_depth: int = 6, max_nodes: int = 300,
             include_offscreen: bool = False) -> tuple[str, int, str]:
    root, hwnd, title = _resolve_window(window)
    max_depth = max(1, min(int(max_depth or 6), 16))
    max_nodes = max(10, min(int(max_nodes or 300), 2000))
    nodes = _walk(root, max_depth, max_nodes, bool(include_offscreen))
    _LAST.update(hwnd=hwnd, max_depth=max_depth, max_nodes=max_nodes,
                 offscreen=bool(include_offscreen), title=title,
                 identity=[_identity(c) for _, c in nodes])
    text = _format(nodes, title, hwnd, max_nodes, len(nodes) >= max_nodes)
    return text, hwnd, title


def _refind(index: int):
    _need()
    if _LAST["hwnd"] is None:
        raise UiaError("还没有快照 —— 先调 desktop_uia_snapshot")
    root, hwnd, title = _resolve_window(_LAST["hwnd"])
    nodes = _walk(root, _LAST["max_depth"], _LAST["max_nodes"], _LAST["offscreen"])
    if index < 0 or index >= len(nodes):
        raise UiaError(f"index {index} 超出范围（这份树有 {len(nodes)} 个节点，先重新快照）")
    expected = _LAST.get("identity") or []
    if index < len(expected):
        actual = _identity(nodes[index][1])
        want = expected[index]
        if actual[:2] != want[:2]:
            raise UiaError(
                "界面结构变了，索引 %d 现在指向 %s %r（快照时是 %s %r）—— "
                "重新 desktop_uia_snapshot 再点" % (
                    index, actual[0], _label(actual[1], 30), want[0], _label(want[1], 30)))
    return nodes[index][1]


def _center(node) -> tuple[int, int]:
    rect = _rect_of(node)
    if rect is None:
        raise UiaError("这个控件没有矩形，点不了")
    left, top, width, height = rect
    return left + width // 2, top + height // 2


def _action_iface(node):
    try:
        a = node.get_action_iface()
        if a is not None:
            return a
    except Exception:
        pass
    return None


def click_node(index: int, button: str = "left", clicks: int = 1) -> str:
    node = _refind(int(index))
    name, ctype = _label(_name_of(node), 40), _type_of(node)
    if button == "left" and int(clicks or 1) == 1:
        action = _action_iface(node)
        if action is not None:
            try:
                n = action.get_n_actions()
                for i in range(n):
                    an = (action.get_action_name(i) or "").lower()
                    if any(k in an for k in ("click", "press", "activate", "toggle")):
                        action.do_action(i)
                        return f"已点 [{index}] {ctype} {name!r}（AT-SPI Action: {action.get_action_name(i)}）"
                if n > 0:
                    action.do_action(0)
                    return f"已点 [{index}] {ctype} {name!r}（AT-SPI Action: {action.get_action_name(0)}）"
            except Exception:
                pass
    x, y = _center(node)
    try:
        _focus(node)
        time.sleep(0.05)
    except Exception:
        pass
    I.move_to(x, y)
    time.sleep(0.04)
    I.click(x, y, button=button, clicks=int(clicks or 1))
    return f"已点 [{index}] {ctype} {name!r} @{x},{y}（鼠标点击）"


def set_value(index: int, text: str) -> str:
    node = _refind(int(index))
    name, ctype = _label(_name_of(node), 40), _type_of(node)
    try:
        node.set_text_contents(str(text))
        return f"已写入 [{index}] {ctype} {name!r}（EditableText）"
    except Exception:
        try:
            et = node.get_editable_text_iface()
            if et is not None:
                et.set_text_contents(str(text))
                return f"已写入 [{index}] {ctype} {name!r}（EditableText）"
        except Exception:
            pass
    x, y = _center(node)
    _focus(node)
    I.click(x, y)
    time.sleep(0.08)
    I.hotkey("ctrl+a")
    time.sleep(0.03)
    I.type_text(str(text))
    return f"已写入 [{index}] {ctype} {name!r}（点进去打字的）"


def _focus(node) -> None:
    try:
        fn = getattr(node, "grab_focus", None)
        if fn is not None:
            fn()
            return
    except Exception:
        pass
    try:
        node.get_component().grab_focus()
    except Exception as exc:
        raise UiaError(f"聚焦失败：{exc}") from exc


def focus_node(index: int) -> str:
    node = _refind(int(index))
    _focus(node)
    return f"已聚焦 [{index}] {_type_of(node)} {_label(_name_of(node), 40)!r}"


def wait_for(window: Any = None, name: Optional[str] = None, control_type: Optional[str] = None,
             timeout: float = 10.0, interval: float = 0.25) -> str:
    _need()
    if not name and not control_type:
        raise UiaError("name 和 control_type 至少给一个")
    deadline = time.time() + max(0.5, float(timeout or 10.0))
    needle = (name or "").lower()
    want = (control_type or "").lower()
    last_error = ""
    while time.time() < deadline:
        try:
            root, hwnd, title = _resolve_window(window)
            nodes = _walk(root, 8, 800, False)
            for _, node in nodes:
                if needle and needle not in _name_of(node).lower():
                    continue
                if want and want != _type_of(node).lower() and want != (_role_of_raw(node)).lower():
                    continue
                rect = _rect_of(node)
                where = f" @{rect[0]},{rect[1]},{rect[2]}x{rect[3]}" if rect else ""
                return (f"等到了：「{_label(title, 30)}」里的 {_type_of(node)} "
                        f"{_label(_name_of(node), 40)!r}{where}（重新快照拿索引）")
        except UiaError as exc:
            last_error = str(exc)
        time.sleep(max(0.1, float(interval or 0.25)))
    tail = f"（最后一次错误：{last_error}）" if last_error else ""
    return f"等了 {timeout}s 没出现：name~{name!r} type={control_type!r}{tail}"


def _role_of_raw(node) -> str:
    try:
        return str(node.get_role_name() or "")
    except Exception:
        return ""


def monitors_text() -> str:
    from . import screen as S
    items = S.monitors()
    left, top, w, h = S.virtual_bounds()
    right, bottom = left + w, top + h
    seen, unique = set(), []
    for m in items:
        key = (m.left, m.top, m.width, m.height)
        if key in seen:
            continue
        seen.add(key)
        unique.append(m)
    lines = [f"显示器 {len(unique)} 块；虚拟桌面 ({left},{top}) → ({right},{bottom})"
             f"  共 {w}x{h}"]
    for i, m in enumerate(unique):
        lines.append(f"  [{i}] {m.width}x{m.height} @{m.left},{m.top}"
                     + ("  （主屏）" if m.left == 0 and m.top == 0 else ""))
    return "\n".join(lines)


def clipboard_get() -> str:
    text = I.get_clipboard_text()
    if not text:
        return "（剪贴板里没有文本）"
    return f"剪贴板（{len(text)} 字）：\n{text[:4000]}"


def clipboard_set(text: str) -> str:
    I.set_clipboard_text(str(text))
    return f"已写入剪贴板（{len(str(text))} 字）"
