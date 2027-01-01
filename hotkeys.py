import os

from pynput import keyboard
from PySide6.QtCore import QObject, Signal

from text_output import injection_active

_MODS = {}
for _names, _tag in [
    (("ctrl_l", "ctrl_r", "ctrl"), "<ctrl>"),
    (("alt_l", "alt_r", "alt_gr", "alt"), "<alt>"),
    (("shift_l", "shift_r", "shift"), "<shift>"),
    (("cmd_l", "cmd_r", "cmd"), "<cmd>"),
]:
    for _n in _names:
        _k = getattr(keyboard.Key, _n, None)
        if _k is not None:
            _MODS[_k] = _tag

_ORDER = ["<ctrl>", "<alt>", "<shift>", "<cmd>"]
_PRETTY = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "cmd": "Win",
           "space": "Space", "tab": "Tab", "enter": "Enter", "esc": "Esc",
           "backspace": "Backspace", "caps_lock": "CapsLock"}
_LLKHF_INJECTED = 0x10 | 0x02


def format_key(key):
    if isinstance(key, keyboard.KeyCode):
        vk = key.vk
        if vk is not None:
            if 0x41 <= vk <= 0x5A:
                return chr(vk + 0x20)
            if 0x30 <= vk <= 0x39:
                return chr(vk)
        ch = key.char
        if ch == " ":
            return "<space>"
        if ch and ch.isprintable():
            return ch.lower()
        return None
    name = getattr(key, "name", None)
    return f"<{name}>" if name else None


def normalize_combo(combo):
    """Теперь допускает и одиночную клавишу (букву, F-клавишу, CapsLock…)."""
    if not combo:
        return None
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    fixed = []
    for p in parts:
        if p in ("ctrl", "alt", "shift", "cmd"):
            p = f"<{p}>"
        if p == "win":
            p = "<cmd>"
        if len(p) > 1 and not (p.startswith("<") and p.endswith(">")):
            p = f"<{p}>"
        if len(p) == 1 and (not p.isprintable() or p.isspace()):
            return None
        fixed.append(p)
    mains = [t for t in fixed if t not in _ORDER]
    if len(mains) != 1:
        return None
    combo = "+".join(fixed)
    try:
        keyboard.HotKey.parse(combo)
        return combo
    except Exception:
        return None


def is_bare(combo: str) -> bool:
    return bool(combo) and not any(t in _ORDER for t in combo.split("+"))


def pretty(combo: str) -> str:
    out = []
    for t in combo.split("+"):
        if t.startswith("<") and t.endswith(">"):
            n = t[1:-1]
            out.append(_PRETTY.get(n, n.capitalize()))
        else:
            out.append(t.upper())
    return " + ".join(out)


def _split(combo):
    parts = combo.split("+")
    mods = frozenset(p for p in parts if p in _ORDER)
    main = next(p for p in parts if p not in _ORDER)
    return mods, main


def _main_vk(main):
    if len(main) == 1:
        if main.isalpha():
            return ord(main.upper())
        if main.isdigit():
            return ord(main)
        if main == " ":
            return 0x20
        return None
    k = getattr(keyboard.Key, main[1:-1], None)
    if k is not None:
        return getattr(k.value, "vk", None)
    return None


class HotkeyManager(QObject):
    record_triggered = Signal()
    pause_triggered = Signal()
    hold_pressed = Signal()
    hold_released = Signal()

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.record_combo = cfg.get("hotkey")
        self.pause_combo = cfg.get("hotkey_pause") or None
        self.mode = cfg.get("record_mode", "toggle")
        self._listener = None
        self._mods = set()
        self._keys = set()
        self._rec_active = False
        self._pause_active = False
        self._rec = (frozenset(), "")
        self._pause = None
        self._suppress_vks = set()

    def configure(self, record, pause, mode):
        self.record_combo = record
        self.pause_combo = pause or None
        self.mode = mode

    def _sat(self, spec):
        if spec is None:
            return False
        mods, main = spec
        return mods <= self._mods and main in self._keys

    def _win_filter(self, msg, data):
        # одиночная клавиша-хоткей не должна печататься в активном окне
        try:
            if not (data.flags & _LLKHF_INJECTED) and data.vkCode in self._suppress_vks:
                self._listener.suppress_event()
        except Exception:
            pass
        return True

    def start(self):
        self.stop()
        rec = normalize_combo(self.record_combo)
        if not rec:
            raise RuntimeError(f"Некорректная клавиша записи: {self.record_combo!r}")
        pause = None
        if self.pause_combo:
            pause = normalize_combo(self.pause_combo)
            if not pause:
                raise RuntimeError(f"Некорректная клавиша паузы: {self.pause_combo!r}")
            if pause == rec:
                raise RuntimeError("Клавиши записи и паузы совпадают")
        self.record_combo, self.pause_combo = rec, pause
        self._rec = _split(rec)
        self._pause = _split(pause) if pause else None
        self._suppress_vks = set()
        if os.name == "nt":
            for combo in (rec, pause):
                if combo and is_bare(combo):
                    vk = _main_vk(_split(combo)[1])
                    if vk:
                        self._suppress_vks.add(vk)
        kwargs = {}
        if os.name == "nt":
            kwargs["win32_event_filter"] = self._win_filter
        self._listener = keyboard.Listener(
            on_press=self._on_press, on_release=self._on_release, **kwargs)
        self._listener.daemon = True
        self._listener.start()

    def _on_press(self, key):
        if injection_active():
            return
        if key in _MODS:
            self._mods.add(_MODS[key])
        else:
            n = format_key(key)
            if n:
                self._keys.add(n)
        if not self._rec_active and self._sat(self._rec):
            self._rec_active = True
            if self.mode == "hold":
                self.hold_pressed.emit()
            else:
                self.record_triggered.emit()
        if self._pause and not self._pause_active and self._sat(self._pause):
            self._pause_active = True
            self.pause_triggered.emit()

    def _on_release(self, key):
        if injection_active():
            return
        if key in _MODS:
            self._mods.discard(_MODS[key])
        else:
            n = format_key(key)
            if n:
                self._keys.discard(n)
        if self._rec_active and not self._sat(self._rec):
            self._rec_active = False
            if self.mode == "hold":
                self.hold_released.emit()
        if self._pause_active and not self._sat(self._pause):
            self._pause_active = False

    def stop(self):
        if self._listener:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None
        if self._rec_active:
            self._rec_active = False
            if self.mode == "hold":
                self.hold_released.emit()
        self._pause_active = False
        self._mods.clear()
        self._keys.clear()


class HotkeyCapture(QObject):
    captured = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._listener = None
        self._mods = set()
        self._done = True

    def is_active(self):
        return self._listener is not None and not self._done

    def _win_filter(self, msg, data):
        try:
            if not (data.flags & _LLKHF_INJECTED):
                self._listener.suppress_event()   # во время записи комбинации ничего не печатаем
        except Exception:
            pass
        return True

    def start(self):
        self.stop()
        self._mods = set()
        self._done = False

        def on_press(key):
            if key in _MODS:
                self._mods.add(_MODS[key])
                return
            if key == keyboard.Key.esc and not self._mods:
                self._finish("")
                return False
            name = format_key(key)
            if name is None or name in _ORDER:
                return
            mods = [m for m in _ORDER if m in self._mods]
            combo = normalize_combo("+".join(mods + [name]))
            if combo is None:
                return
            self._finish(combo)
            return False

        def on_release(key):
            if key in _MODS:
                self._mods.discard(_MODS[key])

        kwargs = {}
        if os.name == "nt":
            kwargs["win32_event_filter"] = self._win_filter
        self._listener = keyboard.Listener(on_press=on_press, on_release=on_release, **kwargs)
        self._listener.daemon = True
        self._listener.start()

    def _finish(self, combo):
        if self._done:
            return
        self._done = True
        self.captured.emit(combo)

    def stop(self):
        if self._listener:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None
        self._done = True