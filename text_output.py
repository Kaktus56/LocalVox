import ctypes
import datetime
import os
import threading
import time
from pathlib import Path

import pyperclip
from config import BASE_DIR

IS_WINDOWS = os.name == "nt"

if IS_WINDOWS:
    from ctypes import wintypes as wt

    INPUT_KEYBOARD = 1
    KEYEVENTF_UNICODE = 0x0004
    KEYEVENTF_KEYUP = 0x0002
    VK_CONTROL, VK_V = 0x11, 0x56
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
        arr = (INPUT * len(inputs))(*inputs)
        if user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)) != len(inputs):
            raise OSError("SendInput заблокирован (целевое окно запущено от администратора?)")

    def type_unicode(text: str):
        """Печать ЛЮБЫХ символов, включая кириллицу и emoji (суррогатные пары)."""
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

    VK_RETURN = 0x0D

    def press_enter():
        _send([_key(vk=VK_RETURN), _key(vk=VK_RETURN, flags=KEYEVENTF_KEYUP)])

else:
    from pynput import keyboard as _kb
    _controller = _kb.Controller()

    def type_unicode(text: str):
        _controller.type(text)

    def press_ctrl_v():
        with _controller.pressed(_kb.Key.ctrl):
            _controller.tap("v")

    def press_enter():
        _controller.tap(_kb.Key.enter)


class TextOutput:
    def __init__(self, mode="typing", output_dir=None):
        self.mode = mode
        self.output_dir = Path(output_dir) if output_dir else BASE_DIR / "output"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._file = None
        self.current_file = None

    def set_mode(self, mode):
        if mode != self.mode:
            self.end_session()
            self.mode = mode

    def start_session(self):
        """Одна запись = один файл. Файл создаётся на старте, дальше — дозапись."""
        self.end_session()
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

    def send(self, text: str):
        text = text.strip()
        if not text:
            return
        if self.mode == "typing":
            type_unicode(text + " ")
        elif self.mode == "paste":
            self._paste(text + " ")
        elif self.mode == "clipboard":
            pyperclip.copy(text)
        elif self.mode == "file":
            if self._file is None:
                self.start_session()
            self._file.write(text + "\n")
        else:
            raise ValueError(f"Неизвестный режим вывода: {self.mode}")

    def send_raw(self, text):
        """Вставка без завершающего пробела; '\\n' = Enter."""
        if not text:
            return
        if self.mode == "typing":
            parts = text.split("\n")
            for i, part in enumerate(parts):
                if i:
                    press_enter()
                if part:
                    type_unicode(part)
        elif self.mode == "paste":
            self._paste(text)
        elif self.mode == "clipboard":
            pyperclip.copy(text)
        elif self.mode == "file":
            if self._file is None:
                self.start_session()
            self._file.write(text + "\n")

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