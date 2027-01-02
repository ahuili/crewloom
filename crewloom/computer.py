"""Crewloom's local Computer Use provider.

The provider deliberately has a small surface. Reading the current desktop state is
safe to probe. Input events are prepared as a one-shot plan and only sent after the
owner confirms that plan. The macOS implementation uses system frameworks directly
so the server has no dependency on another agent, CLI or session.
"""

import base64
import ctypes
import math
import platform
import subprocess
import tempfile
import time
from ctypes import c_bool, c_double, c_int, c_uint32, c_void_p
from pathlib import Path

from .base import Problem, digest, require, val

READ_OPERATIONS = ("probe", "state", "screenshot")
MUTATIONS = ("click", "double_click", "input", "scroll", "drag", "key", "hotkey")


class Point(ctypes.Structure):
    _fields_ = [("x", c_double), ("y", c_double)]


KEY_CODES = {
    "0": 29,
    "1": 18,
    "2": 19,
    "3": 20,
    "4": 21,
    "5": 23,
    "6": 22,
    "7": 26,
    "8": 28,
    "9": 25,
    "A": 0,
    "S": 1,
    "D": 2,
    "F": 3,
    "H": 4,
    "G": 5,
    "Z": 6,
    "X": 7,
    "C": 8,
    "V": 9,
    "B": 11,
    "Q": 12,
    "W": 13,
    "E": 14,
    "R": 15,
    "Y": 16,
    "T": 17,
    "O": 31,
    "U": 32,
    "I": 34,
    "P": 35,
    "L": 37,
    "J": 38,
    "K": 40,
    "N": 45,
    "M": 46,
    "RETURN": 36,
    "ENTER": 36,
    "TAB": 48,
    "SPACE": 49,
    "DELETE": 51,
    "ESCAPE": 53,
    "LEFT": 123,
    "RIGHT": 124,
    "DOWN": 125,
    "UP": 126,
    "HOME": 115,
    "END": 119,
    "PAGEUP": 116,
    "PAGEDOWN": 121,
    "F1": 122,
    "F2": 120,
    "F3": 99,
    "F4": 118,
    "F5": 96,
    "F6": 97,
    "F7": 98,
    "F8": 100,
    "F9": 101,
    "F10": 109,
    "F11": 103,
    "F12": 111,
    "COMMAND": 55,
    "SHIFT": 56,
    "CAPSLOCK": 57,
    "OPTION": 58,
    "ALT": 58,
    "CONTROL": 59,
    "CTRL": 59,
    "RIGHT_SHIFT": 60,
    "RIGHT_OPTION": 61,
    "RIGHT_CONTROL": 62,
    "FUNCTION": 63,
}


MODIFIER_FLAGS = {
    "SHIFT": 0x00020000,
    "CONTROL": 0x00040000,
    "CTRL": 0x00040000,
    "OPTION": 0x00080000,
    "ALT": 0x00080000,
    "COMMAND": 0x00100000,
    "FUNCTION": 0x00800000,
}


def _number(data, key, maximum=10000):
    value = data.get(key)
    require(isinstance(value, (int, float)) and not isinstance(value, bool), "坐标或滚动量无效。", 400)
    require(math.isfinite(value) and -maximum <= value <= maximum, "坐标或滚动量超出范围。", 400)
    return float(value)


def _fingerprint(text):
    return digest(text)[:16]


class UnsupportedBackend:
    def probe(self):
        return {
            "provider": "crewloom",
            "platform": platform.system().lower(),
            "available": False,
            "trusted": False,
            "capabilities": [],
            "message": "Computer Use 仅支持 macOS 运行时。",
        }

    def state(self):
        return self.probe()

    def screenshot(self):
        raise Problem("当前系统没有可用的 Crewloom Computer Use provider。", 409)

    def execute(self, plan):
        raise Problem("当前系统没有可用的 Crewloom Computer Use provider。", 409)


class MacAccessibilityBackend:
    """Low-overhead macOS backend using CoreGraphics and System Events."""

    def __init__(self):
        try:
            self.graphics = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
            self.services = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
            self.foundation = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        except OSError as exc:
            raise Problem("无法加载 macOS 图形能力。", 409) from exc
        self._configure()

    def _configure(self):
        g = self.graphics
        g.CGEventCreateMouseEvent.restype = c_void_p
        g.CGEventCreateMouseEvent.argtypes = [c_void_p, c_uint32, Point, c_uint32]
        g.CGEventCreateKeyboardEvent.restype = c_void_p
        g.CGEventCreateKeyboardEvent.argtypes = [c_void_p, ctypes.c_uint16, c_bool]
        g.CGEventKeyboardSetUnicodeString.argtypes = [c_void_p, ctypes.c_ulong, c_void_p]
        g.CGEventSetFlags.argtypes = [c_void_p, ctypes.c_uint64]
        g.CGEventPost.argtypes = [c_uint32, c_void_p]
        g.CGEventSetIntegerValueField.argtypes = [c_void_p, c_uint32, ctypes.c_int64]
        g.CGEventCreateScrollWheelEvent.restype = c_void_p
        g.CGEventCreateScrollWheelEvent.argtypes = [c_void_p, ctypes.c_uint32, ctypes.c_uint32, c_int]
        g.CGMainDisplayID.restype = c_uint32
        g.CGDisplayPixelsWide.argtypes = [c_uint32]
        g.CGDisplayPixelsWide.restype = c_uint32
        g.CGDisplayPixelsHigh.argtypes = [c_uint32]
        g.CGDisplayPixelsHigh.restype = c_uint32
        self.services.AXIsProcessTrusted.restype = c_bool

    def _screen_size(self):
        display_id = self.graphics.CGMainDisplayID()
        return {
            "width": int(self.graphics.CGDisplayPixelsWide(display_id)),
            "height": int(self.graphics.CGDisplayPixelsHigh(display_id)),
        }

    def _release(self, event):
        if event:
            self.foundation.CFRelease(c_void_p(event))

    def _run_script(self, source):
        try:
            result = subprocess.run(
                ["/usr/bin/osascript", "-e", source],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Problem("读取当前桌面状态失败。", 409) from exc
        if result.returncode:
            raise Problem("读取当前桌面状态失败，请在系统设置中检查辅助功能权限。", 409)
        return result.stdout.strip()

    def _windows(self):
        script = r'''
tell application "System Events"
    set frontProcess to first application process whose frontmost is true
    set resultText to (name of frontProcess)
    repeat with currentWindow in windows of frontProcess
        set windowPosition to position of currentWindow
        set windowSize to size of currentWindow
        set resultText to resultText & linefeed & (name of currentWindow) & tab & (item 1 of windowPosition) & tab & (item 2 of windowPosition) & tab & (item 1 of windowSize) & tab & (item 2 of windowSize)
    end repeat
    return resultText
end tell
'''
        lines = self._run_script(script).splitlines()
        app = lines[0] if lines else ""
        windows = []
        for line in lines[1:]:
            parts = line.split("\t")
            if len(parts) != 5:
                continue
            try:
                x, y, width, height = (int(v) for v in parts[1:])
            except ValueError:
                continue
            windows.append({"title": parts[0], "x": x, "y": y, "width": width, "height": height})
        return app, windows

    def probe(self):
        app, windows = self._windows()
        trusted = bool(self.services.AXIsProcessTrusted())
        return {
            "provider": "crewloom",
            "platform": "macos",
            "available": True,
            "trusted": trusted,
            "frontmost": app,
            "windows": windows,
            "screen": self._screen_size(),
            "capabilities": ["screenshot", *MUTATIONS],
            "message": "只读状态已读取。输入动作仍需主人确认。",
        }

    def state(self):
        return self.probe()

    def screenshot(self):
        with tempfile.NamedTemporaryFile(prefix="crewloom-screen-", suffix=".png") as target:
            path = Path(target.name)
            try:
                result = subprocess.run(
                    ["/usr/sbin/screencapture", "-x", "-t", "png", target.name],
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise Problem("读取屏幕截图失败。", 409) from exc
            if result.returncode or not path.stat().st_size:
                raise Problem("读取屏幕截图失败，请检查屏幕录制权限。", 409)
            data = path.read_bytes()
        screen = self._screen_size()
        return {
            "mime": "image/png",
            "data": base64.b64encode(data).decode("ascii"),
            "width": screen["width"],
            "height": screen["height"],
        }

    def _post_mouse(self, event_type, x, y, button=0, click_state=1):
        event = self.graphics.CGEventCreateMouseEvent(None, event_type, Point(x, y), button)
        require(event, "无法创建鼠标事件。", 409)
        try:
            self.graphics.CGEventSetIntegerValueField(event, 1, click_state)
            self.graphics.CGEventPost(0, event)
        finally:
            self._release(event)

    def _mouse_click(self, x, y, button="left", clicks=1):
        if button == "right":
            down, up, which = 3, 4, 1
        else:
            down, up, which = 1, 2, 0
        self._post_mouse(5, x, y, which)
        for click_state in range(1, clicks + 1):
            self._post_mouse(down, x, y, which, click_state)
            self._post_mouse(up, x, y, which, click_state)

    def _text(self, text):
        # CGEventKeyboardSetUnicodeString caps each event at 20 UTF-16 code units.
        chunk = []
        chunk_units = 0
        chunks = []
        for ch in text:
            units_needed = len(ch.encode("utf-16-le")) // 2
            if chunk and chunk_units + units_needed > 20:
                chunks.append("".join(chunk))
                chunk, chunk_units = [], 0
            chunk.append(ch)
            chunk_units += units_needed
        if chunk:
            chunks.append("".join(chunk))
        for piece in chunks:
            encoded = piece.encode("utf-16-le")
            units = (ctypes.c_uint16 * (len(encoded) // 2)).from_buffer_copy(encoded)
            for is_down in (True, False):
                event = self.graphics.CGEventCreateKeyboardEvent(None, 0, is_down)
                require(event, "无法创建键盘事件。", 409)
                try:
                    self.graphics.CGEventKeyboardSetUnicodeString(event, len(units), units)
                    self.graphics.CGEventPost(0, event)
                finally:
                    self._release(event)

    def _key_event(self, name, is_down, flags=0):
        key = name.upper()
        code = KEY_CODES.get(key)
        require(code is not None, "不支持这个按键。", 400)
        event = self.graphics.CGEventCreateKeyboardEvent(None, code, is_down)
        require(event, "无法创建键盘事件。", 409)
        try:
            if flags:
                self.graphics.CGEventSetFlags(event, flags)
            self.graphics.CGEventPost(0, event)
        finally:
            self._release(event)

    def _key(self, name):
        self._key_event(name, True)
        self._key_event(name, False)

    def _hotkey(self, keys):
        modifiers = [key.upper() for key in keys[:-1] if key.upper() in MODIFIER_FLAGS]
        key = keys[-1]
        flags = 0
        for modifier in modifiers:
            flags |= MODIFIER_FLAGS[modifier]
            self._key_event(modifier, True, flags)
        self._key_event(key, True, flags)
        self._key_event(key, False, flags)
        for modifier in reversed(modifiers):
            flags &= ~MODIFIER_FLAGS[modifier]
            self._key_event(modifier, False, flags)

    def execute(self, plan):
        require(bool(self.services.AXIsProcessTrusted()), "请先在系统设置中允许 Crewloom 使用辅助功能。", 409)
        operation = plan["operation"]
        payload = plan["payload"]
        if operation in ("click", "double_click"):
            self._mouse_click(payload["x"], payload["y"], payload["button"], 2 if operation == "double_click" else 1)
        elif operation == "input":
            self._text(payload["text"])
        elif operation == "scroll":
            event = self.graphics.CGEventCreateScrollWheelEvent(None, 0, 1, payload["delta"])
            require(event, "无法创建滚动事件。", 409)
            try:
                self.graphics.CGEventPost(0, event)
            finally:
                self._release(event)
        elif operation == "drag":
            self._post_mouse(5, payload["x1"], payload["y1"], 0)
            self._post_mouse(1, payload["x1"], payload["y1"], 0)
            time.sleep(0.02)
            self._post_mouse(6, payload["x2"], payload["y2"], 0)
            self._post_mouse(2, payload["x2"], payload["y2"], 0)
        elif operation == "key":
            self._key(payload["key"])
        elif operation == "hotkey":
            self._hotkey(payload["keys"])
        else:
            raise Problem("不支持的 Computer Use 动作。", 400)
        return {"executed": True, "operation": operation}


def make_backend():
    if platform.system() != "Darwin":
        return UnsupportedBackend()
    try:
        return MacAccessibilityBackend()
    except (OSError, Problem, AttributeError):
        return UnsupportedBackend()


class ComputerUse:
    def __init__(self, backend=None):
        self.backend = backend or make_backend()

    def probe(self):
        return self.backend.probe()

    def state(self):
        return self.backend.state()

    def screenshot(self):
        return self.backend.screenshot()

    def execute(self, plan):
        return self.backend.execute(plan)

    def prepare(self, data):
        operation = val(data, "operation", 40, True).lower()
        require(operation in MUTATIONS, "不支持的 Computer Use 动作。", 400)
        payload = {"label": val(data, "label", 120)}
        if operation in ("click", "double_click"):
            payload.update(x=_number(data, "x"), y=_number(data, "y"), button=val(data, "button", 10) or "left")
            require(payload["button"] in ("left", "right"), "鼠标按键无效。", 400)
        elif operation == "input":
            text = val(data, "text", 8000, True, False)
            payload.update(text=text, length=len(text), fingerprint=_fingerprint(text))
        elif operation == "scroll":
            delta = int(_number(data, "delta", 2000))
            require(delta, "滚动量不能为零。", 400)
            payload["delta"] = delta
        elif operation == "drag":
            payload.update(x1=_number(data, "x1"), y1=_number(data, "y1"), x2=_number(data, "x2"), y2=_number(data, "y2"))
        elif operation == "key":
            key = val(data, "key", 20, True).upper()
            require(key in KEY_CODES, "不支持这个按键。", 400)
            payload["key"] = key
        elif operation == "hotkey":
            keys = data.get("keys")
            require(isinstance(keys, list) and 1 < len(keys) <= 4, "快捷键组合无效。", 400)
            normalized = [val({"key": item}, "key", 20, True).upper() for item in keys]
            modifiers = set(MODIFIER_FLAGS)
            require(
                all(key in modifiers for key in normalized[:-1])
                and normalized[-1] not in modifiers
                and normalized[-1] in KEY_CODES,
                "快捷键组合无效。",
                400,
            )
            payload["keys"] = normalized
        return {
            "operation": operation,
            "payload": payload,
            "summary": self.summary(operation, payload),
        }

    @staticmethod
    def summary(operation, payload):
        if operation == "input":
            return f"输入文本（{payload['length']} 字符，指纹 {payload['fingerprint']}）"
        if operation == "hotkey":
            return "按下快捷键 " + " + ".join(payload["keys"])
        if operation == "key":
            return "按下 " + payload["key"]
        if operation == "scroll":
            return f"滚动 {payload['delta']}"
        if operation == "drag":
            return f"拖拽 ({payload['x1']:.0f}, {payload['y1']:.0f}) → ({payload['x2']:.0f}, {payload['y2']:.0f})"
        return f"{operation} ({payload['x']:.0f}, {payload['y']:.0f})"

    @staticmethod
    def audit_detail(operation, payload, outcome):
        detail = ComputerUse.summary(operation, payload)
        if operation == "input":
            detail = f"输入文本（{payload['length']} 字符，指纹 {payload['fingerprint']}）"
        return detail + " · " + outcome

