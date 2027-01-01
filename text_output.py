import ctypes
import datetime
import os
import re
import threading
import time
from pathlib import Path

import pyperclip
from config import BASE_DIR

IS_WINDOWS = os.name == "nt"

# ---- защита от самосрабатывания хоткеев на собственный ввод ----
_INJECTING = False
_LAST_END = 0.0


def injection_active() -> bool:
    return _INJECTING or (time.monotonic() - _LAST_END) < 0.12


def _mark_start():
    global _INJECTING
    _INJECTING = True


def _mark_end():
    global _INJECTING, _LAST_END
    _INJECTING = False
    _LAST_END = time.monotonic()


if IS_WINDOWS:
    from ctypes import wintypes as wt

    INPUT_KEYBOARD = 1
    KEYEVENTF_UNICODE = 0x0004
    KEYEVENTF_KEYUP = 0x0002
    VK_CONTROL, VK_V, VK_RETURN, VK_BACK = 0x11, 0x56, 0x0D, 0x08
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                    ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                    ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                    ("dwExtraInfo", ctypes.c_size_t)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wt.DWORD), ("u", _INPUT_UNION)]

    def _key(vk=0, scan=0, flags=0):
        return INPUT(type=INPUT_KEYBOARD,
                     u=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags)))

    def _send(inputs):
        _mark_start()
        try:
            arr = (INPUT * len(inputs))(*inputs)
            if user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)) != len(inputs):
                raise OSError("SendInput заблокирован (целевое окно запущено от администратора?)")
        finally:
            _mark_end()

    def type_unicode(text: str):
        inputs = []
        data = text.encode("utf-16-le")
        for i in range(0, len(data), 2):
            code = data[i] | (data[i + 1] << 8)
            inputs.append(_key(scan=code, flags=KEYEVENTF_UNICODE))
            inputs.append(_key(scan=code, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        for i in range(0, len(inputs), 100):
            _send(inputs[i:i + 100])

    def press_ctrl_v():
        _send([_key(vk=VK_CONTROL), _key(vk=VK_V),
               _key(vk=VK_V, flags=KEYEVENTF_KEYUP),
               _key(vk=VK_CONTROL, flags=KEYEVENTF_KEYUP)])

    def press_enter():
        _send([_key(vk=VK_RETURN), _key(vk=VK_RETURN, flags=KEYEVENTF_KEYUP)])

    def press_backspace(count: int):
        inputs = []
        for _ in range(count):
            inputs.append(_key(vk=VK_BACK))
            inputs.append(_key(vk=VK_BACK, flags=KEYEVENTF_KEYUP))
        for i in range(0, len(inputs), 100):
            _send(inputs[i:i + 100])

    _VK_NAMES = {"enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B,
                 "escape": 0x1B, "space": 0x20, "backspace": 0x08, "delete": 0x2E,
                 "insert": 0x2D, "home": 0x24, "end": 0x23, "page_up": 0x21,
                 "page_down": 0x22, "up": 0x26, "down": 0x28, "left": 0x25,
                 "right": 0x27, "print_screen": 0x2C, "pause": 0x13,
                 "caps_lock": 0x14, "ctrl": 0x11, "alt": 0x12, "shift": 0x10,
                 "cmd": 0x5B}

    def _vk_for(token):
        t = token.strip("<>")
        if len(t) == 1:
            if t.isalpha():
                return ord(t.upper())
            if t.isdigit():
                return ord(t)
            return {"+": 0xBB, "-": 0xBD, ".": 0xBE, ",": 0xBC}.get(t)
        if t.startswith("f") and t[1:].isdigit():
            return 0x6F + int(t[1:])
        return _VK_NAMES.get(t)

    def press_combo(combo):
        vks = [_vk_for(t) for t in combo.split("+")]
        if any(v is None for v in vks):
            raise ValueError(f"Unknown key in combo: {combo}")
        inputs = ([_key(vk=v) for v in vks]
                  + [_key(vk=v, flags=KEYEVENTF_KEYUP) for v in reversed(vks)])
        _send(inputs)

else:
    from pynput import keyboard as _kb
    _controller = _kb.Controller()

    def type_unicode(text: str):
        _mark_start()
        try:
            _controller.type(text)
        finally:
            _mark_end()

    def press_ctrl_v():
        _mark_start()
        try:
            with _controller.pressed(_kb.Key.ctrl):
                _controller.tap("v")
        finally:
            _mark_end()

    def press_enter():
        _mark_start()
        try:
            _controller.tap(_kb.Key.enter)
        finally:
            _mark_end()

    def press_backspace(count: int):
        _mark_start()
        try:
            for _ in range(count):
                _controller.tap(_kb.Key.backspace)
        finally:
            _mark_end()

    def press_combo(combo):
        keys = []
        for t in combo.split("+"):
            t = t.strip("<>")
            k = getattr(_kb.Key, t, None)
            keys.append(k if k is not None else t)
        _mark_start()
        try:
            with _controller.pressed(*keys[:-1]):
                _controller.tap(keys[-1])
        finally:
            _mark_end()


class TextOutput:
    TAIL_LIMIT = 4000

    def __init__(self, mode="typing", output_dir=None):
        self.mode = mode
        self.output_dir = Path(output_dir) if output_dir else BASE_DIR / "output"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._file = None
        self.current_file = None
        self._tail = ""          # что реально напечатано/вставлено — для стирания

    def set_mode(self, mode):
        if mode != self.mode:
            self.end_session()
            self.mode = mode
            self._tail = ""

    def start_session(self):
        self.end_session()
        self._tail = ""
        if self.mode == "file":
            name = datetime.datetime.now().strftime("transcript_%Y%m%d_%H%M%S.txt")
            self.current_file = self.output_dir / name
            self._file = open(self.current_file, "a", encoding="utf-8", buffering=1)
            return str(self.current_file)
        return None

    def end_session(self):
        if self._file:
            try:
                self._file.close()
            except Exception:
                pass
            self._file = None

    def _remember(self, s: str):
        self._tail = (self._tail + s)[-self.TAIL_LIMIT:]

    def send(self, text: str):
        text = text.strip()
        if not text:
            return
        if self.mode == "typing":
            type_unicode(text + " ")
            self._remember(text + " ")
        elif self.mode == "paste":
            self._paste(text + " ")
            self._remember(text + " ")
        elif self.mode == "clipboard":
            pyperclip.copy(text)
        elif self.mode == "file":
            if self._file is None:
                self.start_session()
            self._file.write(text + "\n")
        else:
            raise ValueError(f"Неизвестный режим вывода: {self.mode}")

    def send_raw(self, text: str):
        if not text:
            return
        if self.mode == "typing":
            parts = text.split("\n")
            for i, part in enumerate(parts):
                if i:
                    press_enter()
                if part:
                    type_unicode(part)
            self._remember(text)
        elif self.mode == "paste":
            self._paste(text)
            self._remember(text)
        elif self.mode == "clipboard":
            pyperclip.copy(text)
        elif self.mode == "file":
            if self._file is None:
                self.start_session()
            self._file.write(text + "\n")

    def erase_words(self, n: int) -> int:
        """Стереть N последних слов, выведенных программой. -1 = режим не поддерживает."""
        n = max(1, int(n))
        if self.mode == "clipboard":
            return -1
        if self.mode == "file":
            if self._file is None or self.current_file is None:
                return 0
            try:
                self._file.flush()
                content = self.current_file.read_text(encoding="utf-8")
            except Exception:
                return 0
            tokens = list(re.finditer(r"\S+", content))
            if not tokens:
                return 0
            take = min(n, len(tokens))
            cut = tokens[-take].start()
            erased = take
            try:
                self._file.seek(0)
                self._file.truncate()
                self._file.write(content[:cut])
                self._file.flush()
            except Exception:
                return 0
            return erased
        tokens = list(re.finditer(r"\S+", self._tail))
        if not tokens:
            return 0
        take = min(n, len(tokens))
        cut = tokens[-take].start()
        count = len(self._tail) - cut
        if count > 0:
            press_backspace(count)
        self._tail = self._tail[:cut]
        return take

    def _paste(self, text):
        try:
            old = pyperclip.paste()
        except Exception:
            old = None
        pyperclip.copy(text)
        time.sleep(0.05)
        press_ctrl_v()
        if old is not None:
            def restore():
                try:
                    if pyperclip.paste() == text:
                        pyperclip.copy(old)
                except Exception:
                    pass
            threading.Timer(0.6, restore).start()