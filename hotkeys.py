import os

from pynput import keyboard, mouse
from PySide6.QtCore import QObject, Signal

from i18n import tr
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
_MOUSE = {"mouse:x1": mouse.Button.x1, "mouse:x2": mouse.Button.x2,
          "mouse:middle": mouse.Button.middle}
_MOUSE_PRETTY = {"mouse:x1": "hotkey.mouse_x1", "mouse:x2": "hotkey.mouse_x2",
                 "mouse:middle": "hotkey.mouse_middle"}
_PRETTY = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "cmd": "Win",
           "space": "Space", "tab": "Tab", "enter": "Enter", "esc": "Esc",
           "backspace": "Backspace", "caps_lock": "CapsLock"}
_LLKHF_INJECTED = 0x10 | 0x02
_MOUSE_MSGS = {0x0207, 0x0208, 0x020B, 0x020C}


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
    if not combo:
        return None
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    fixed = []
    for p in parts:
        if p in ("ctrl", "alt", "shift", "cmd"):
            p = f"<{p}>"
        if p == "win":
            p = "<cmd>"
        if p in _MOUSE:
            fixed.append(p)
            continue
        if len(p) > 1 and not (p.startswith("<") and p.endswith(">")):
            p = f"<{p}>"
        if len(p) == 1 and (not p.isprintable() or p.isspace()):
            return None
        fixed.append(p)
    mains = [t for t in fixed if t not in _ORDER]
    if len(mains) != 1:
        return None
    combo = "+".join(fixed)
    if mains[0] in _MOUSE:
        return combo
    try:
        keyboard.HotKey.parse(combo)
        return combo
    except Exception:
        return None


def is_bare(combo):
    return bool(combo) and not any(t in _ORDER for t in combo.split("+"))


def pretty(combo):
    out = []
    for t in combo.split("+"):
        if t in _MOUSE_PRETTY:
            out.append(tr(_MOUSE_PRETTY[t]))
        elif t.startswith("<") and t.endswith(">"):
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
    if main in _MOUSE:
        return None
    if len(main) == 1:
        if main.isalpha():
            return ord(main.upper())
        if main.isdigit():
            return ord(main)
        if main == " ":
            return 0x20
        return None
    k = getattr(keyboard.Key, main[1:-1], None)
    return getattr(k.value, "vk", None) if k is not None else None


class HotkeyManager(QObject):
    record_triggered = Signal()
    pause_triggered = Signal()
    commands_triggered = Signal()
    hold_pressed = Signal()
    hold_released = Signal()

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.record_combo = cfg.get("hotkey")
        self.pause_combo = cfg.get("hotkey_pause") or None
        self.commands_combo = cfg.get("hotkey_commands") or None
        self.mode = cfg.get("record_mode", "toggle")
        self._kb = None
        self._ms = None
        self._mods = set()
        self._keys = set()
        self._mouse = set()
        self._active = {"rec": False, "pause": False, "cmd": False}
        self._specs = {}
        self._suppress_vks = set()
        self._suppress_mouse = set()

    def configure(self, record, pause, commands, mode):
        self.record_combo = record
        self.pause_combo = pause or None
        self.commands_combo = commands or None
        self.mode = mode

    def _sat(self, spec):
        if spec is None:
            return False
        mods, main = spec
        held = self._mouse if main in _MOUSE else self._keys
        return mods <= self._mods and main in held

    def _win_kb_filter(self, msg, data):
        try:
            if not (data.flags & _LLKHF_INJECTED) and data.vkCode in self._suppress_vks:
                self._kb.suppress_event()
        except Exception:
            pass
        return True

    def _win_ms_filter(self, msg, data):
        try:
            if msg in _MOUSE_MSGS and not (data.flags & 0x03):
                xb = (data.mouseData >> 16) & 0xFFFF
                if ("middle" in self._suppress_mouse and msg in (0x0207, 0x0208)) or \
                   (xb in (1, 2) and f"x{xb}" in self._suppress_mouse):
                    self._ms.suppress_event()
        except Exception:
            pass
        return True

    def start(self):
        self.stop()
        rec = pause = cmd = None
        if self.record_combo:
            rec = normalize_combo(self.record_combo)
            if not rec:
                raise RuntimeError(tr("err.hotkey_record", combo=self.record_combo))
        if self.pause_combo:
            pause = normalize_combo(self.pause_combo)
            if not pause:
                raise RuntimeError(tr("err.hotkey_pause", combo=self.pause_combo))
        if self.commands_combo:
            cmd = normalize_combo(self.commands_combo)
            if not cmd:
                raise RuntimeError(tr("err.hotkey_commands", combo=self.commands_combo))
        combos = [c for c in (rec, pause, cmd) if c]
        if len(set(combos)) != len(combos):
            raise RuntimeError(tr("err.keys_same"))
        self.record_combo, self.pause_combo, self.commands_combo = rec, pause, cmd
        self._specs = {"rec": _split(rec) if rec else None,
                       "pause": _split(pause) if pause else None,
                       "cmd": _split(cmd) if cmd else None}
        if not combos:
            return  # все клавиши отключены — слушатели не нужны
        self._suppress_vks, self._suppress_mouse = set(), set()
        for combo in combos:
            main = _split(combo)[1]
            if main in _MOUSE:
                self._suppress_mouse.add(main.split(":")[1])
            elif is_bare(combo):
                vk = _main_vk(main)
                if vk:
                    self._suppress_vks.add(vk)
        kb_kwargs = {"win32_event_filter": self._win_kb_filter} if os.name == "nt" else {}
        ms_kwargs = {"win32_event_filter": self._win_ms_filter} if os.name == "nt" else {}
        self._kb = keyboard.Listener(on_press=self._on_press,
                                     on_release=self._on_release, **kb_kwargs)
        self._kb.daemon = True
        self._kb.start()
        self._ms = mouse.Listener(on_click=self._on_click, **ms_kwargs)
        self._ms.daemon = True
        self._ms.start()

    def _check_triggers(self):
        if not self._active["rec"] and self._sat(self._specs.get("rec")):
            self._active["rec"] = True
            if self.mode == "hold":
                self.hold_pressed.emit()
            else:
                self.record_triggered.emit()
        if not self._active["pause"] and self._sat(self._specs.get("pause")):
            self._active["pause"] = True
            self.pause_triggered.emit()
        if not self._active["cmd"] and self._sat(self._specs.get("cmd")):
            self._active["cmd"] = True
            self.commands_triggered.emit()

    def _check_releases(self):
        if self._active["rec"] and not self._sat(self._specs.get("rec")):
            self._active["rec"] = False
            if self.mode == "hold":
                self.hold_released.emit()
        if self._active["pause"] and not self._sat(self._specs.get("pause")):
            self._active["pause"] = False
        if self._active["cmd"] and not self._sat(self._specs.get("cmd")):
            self._active["cmd"] = False

    def _on_press(self, key):
        if injection_active():
            return
        if key in _MODS:
            self._mods.add(_MODS[key])
        else:
            n = format_key(key)
            if n:
                self._keys.add(n)
        self._check_triggers()

    def _on_release(self, key):
        if injection_active():
            return
        if key in _MODS:
            self._mods.discard(_MODS[key])
        else:
            n = format_key(key)
            if n:
                self._keys.discard(n)
        self._check_releases()

    def _on_click(self, x, y, button, pressed):
        if injection_active():
            return
        name = next((k for k, v in _MOUSE.items() if v == button), None)
        if not name:
            return
        if pressed:
            self._mouse.add(name)
            self._check_triggers()
        else:
            self._mouse.discard(name)
            self._check_releases()

    def stop(self):
        for lst in (self._kb, self._ms):
            if lst:
                try:
                    lst.stop()
                except Exception:
                    pass
        self._kb = self._ms = None
        if self._active["rec"]:
            self._active["rec"] = False
            if self.mode == "hold":
                self.hold_released.emit()
        self._active = {"rec": False, "pause": False, "cmd": False}
        self._mods.clear()
        self._keys.clear()
        self._mouse.clear()


class HotkeyCapture(QObject):
    captured = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._kb = None
        self._ms = None
        self._mods = set()
        self._done = True

    def is_active(self):
        return self._kb is not None and not self._done

    def _win_kb_filter(self, msg, data):
        try:
            if not (data.flags & _LLKHF_INJECTED):
                self._kb.suppress_event()
        except Exception:
            pass
        return True

    def _win_ms_filter(self, msg, data):
        try:
            if msg in _MOUSE_MSGS and not (data.flags & 0x03):
                self._ms.suppress_event()
        except Exception:
            pass
        return True

    def start(self):
        self.stop()
        rec = pause = cmd = None
        if self.record_combo:
            rec = normalize_combo(self.record_combo)
            if not rec:
                raise RuntimeError(tr("err.hotkey_record", combo=self.record_combo))
        if self.pause_combo:
            pause = normalize_combo(self.pause_combo)
            if not pause:
                raise RuntimeError(tr("err.hotkey_pause", combo=self.pause_combo))
        if self.commands_combo:
            cmd = normalize_combo(self.commands_combo)
            if not cmd:
                raise RuntimeError(tr("err.hotkey_commands", combo=self.commands_combo))
        combos = [c for c in (rec, pause, cmd) if c]
        if len(set(combos)) != len(combos):
            raise RuntimeError(tr("err.keys_same"))
        self.record_combo, self.pause_combo, self.commands_combo = rec, pause, cmd
        self._specs = {"rec": _split(rec) if rec else None,
                       "pause": _split(pause) if pause else None,
                       "cmd": _split(cmd) if cmd else None}
        if not combos:
            return  # все клавиши отключены — слушатели не нужны
        self._suppress_vks, self._suppress_mouse = set(), set()
        for combo in combos:
            main = _split(combo)[1]
            if main in _MOUSE:
                self._suppress_mouse.add(main.split(":")[1])
            elif is_bare(combo):
                vk = _main_vk(main)
                if vk:
                    self._suppress_vks.add(vk)
        kb_kwargs = {"win32_event_filter": self._win_kb_filter} if os.name == "nt" else {}
        ms_kwargs = {"win32_event_filter": self._win_ms_filter} if os.name == "nt" else {}
        self._kb = keyboard.Listener(on_press=self._on_press,
                                     on_release=self._on_release, **kb_kwargs)
        self._kb.daemon = True
        self._kb.start()
        self._ms = mouse.Listener(on_click=self._on_click, **ms_kwargs)
        self._ms.daemon = True
        self._ms.start()

    def _finish(self, combo):
        if self._done:
            return
        self._done = True
        self.captured.emit(combo)

    def stop(self):
        for lst in (self._kb, self._ms):
            if lst:
                try:
                    lst.stop()
                except Exception:
                    pass
        self._kb = self._ms = None
        self._done = True