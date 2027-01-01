import time
from pathlib import Path

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGroupBox, QLabel,
                               QPushButton, QLineEdit, QComboBox, QRadioButton,
                               QCheckBox, QProgressBar, QFileDialog, QSpinBox)

import theme
from config import resolve_path, DEFAULTS, CONFIG_PATH
from audio_engine import AudioEngine, MicTest, is_model_dir, cached_models
from hotkeys import HotkeyCapture, pretty, is_bare
from voice_commands import ACTIONS
from autostart import is_autostart_enabled

OUTPUT_DESCS = {
    "typing": "Печать Unicode напрямую в активное окно — русский текст работает.",
    "paste": "Вставка через Ctrl+V с восстановлением прежнего буфера обмена.",
    "clipboard": "Только копирование в буфер обмена, без вставки.",
    "file": "Одна сессия записи = один файл transcript_*.txt в папке output/.",
}
HINT_TOGGLE = ("Обычный режим: клавиша записи включает/выключает запись, "
               "клавиша паузы ставит и снимает паузу.")
HINT_HOLD = ("Hold-to-speak: зажмите клавишу записи — идёт запись; отпустили — пауза, "
             "недосказанная фраза дописывается. Клавиша паузы полностью завершает запись. "
             "Удобно назначить одиночную клавишу (CapsLock, F-клавиша, боковая кнопка мыши).")
TEST_DURATION = 3.0
VALUE_HINTS = {"insert": "текст, напр. «.»", "console": "команда, напр. notepad",
               "erase": "число слов, напр. 2"}


class SettingsPage(QWidget):
    apply_requested = Signal(dict)

    def __init__(self, app):
        super().__init__()
        self.app = app
        self._pending = {"record": DEFAULTS["hotkey"], "pause": DEFAULTS["hotkey_pause"]}
        self._capture_target = "record"
        self._cmd_rows = []
        self._baseline = None
        self._build()

        self.capture = HotkeyCapture(parent=self)
        self.capture.captured.connect(self._capture_finished)
        self._capture_timeout = QTimer(self)
        self._capture_timeout.setSingleShot(True)
        self._capture_timeout.timeout.connect(lambda: self._capture_finished(""))

        self._test = None
        self._test_phase = ""
        self._test_t0 = 0.0
        self._test_tick = QTimer(self)
        self._test_tick.setInterval(100)
        self._test_tick.timeout.connect(self._update_test_label)

        self._dirty_tick = QTimer(self)
        self._dirty_tick.setInterval(400)
        self._dirty_tick.timeout.connect(self._update_apply_label)
        self._dirty_tick.start()

        self.app.monitor.level.connect(
            lambda v: self.monitor_level.setValue(min(100, int(v * 100))))
        self.app.monitor.error.connect(self._monitor_error)
        self.reload_from_config()
        SettingsPage.__init__

    # ---------- построение ----------
    def _build(self):
        v = QVBoxLayout(self)
        v.setSpacing(10)

        g = QGroupBox("Модель Vosk")
        gv = QVBoxLayout(g)
        row = QHBoxLayout()
        for label, path in [("Small (46 МБ)", "models/vosk-model-small-ru-0.22"),
                            ("Large (1.8 ГБ)", "models/vosk-model-ru-0.42")]:
            b = QPushButton(label)
            b.clicked.connect(lambda _, p=path: self.model_edit.setText(p))
            row.addWidget(b)
        row.addStretch(1)
        gv.addLayout(row)
        row = QHBoxLayout()
        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText("Путь к папке модели")
        self.model_edit.textChanged.connect(self._validate_model)
        row.addWidget(self.model_edit, 1)
        browse = QPushButton(theme.icon("fa5s.folder-open", theme.ACCENT), " Обзор…")
        browse.clicked.connect(self._browse_model)
        row.addWidget(browse)
        gv.addLayout(row)
        self.model_status = QLabel("")
        self.model_status.setProperty("muted", True)
        gv.addWidget(self.model_status)
        row = QHBoxLayout()
        lbl = QLabel("Моделей в RAM-кеше:")
        row.addWidget(lbl)
        self.cache_spin = QSpinBox()
        self.cache_spin.setRange(1, 4)
        self.cache_spin.setToolTip("Сколько загруженных моделей держать в памяти для "
                                   "мгновенного переключения. Large ≈ 2 ГБ RAM на модель.")
        self.cache_spin.setFixedWidth(70)
        row.addWidget(self.cache_spin)
        self.cache_status = QLabel("")
        self.cache_status.setProperty("muted", True)
        self.cache_status.setWordWrap(True)
        row.addWidget(self.cache_status, 1)
        gv.addLayout(row)
        v.addWidget(g)

        g = QGroupBox("Микрофон")
        gv = QVBoxLayout(g)
        row = QHBoxLayout()
        self.device_combo = QComboBox()
        row.addWidget(self.device_combo, 1)
        refresh = QPushButton(theme.icon("fa5s.sync-alt", theme.ACCENT), "")
        refresh.setProperty("compact", True)
        refresh.setFixedWidth(40)
        refresh.setToolTip("Обновить список устройств")
        refresh.clicked.connect(self._refresh_devices)
        row.addWidget(refresh)
        gv.addLayout(row)
        row = QHBoxLayout()
        self.monitor_btn = QPushButton(theme.icon("fa5s.headphones", theme.ACCENT),
                                       " Прослушать микрофон")
        self.monitor_btn.setCheckable(True)
        self.monitor_btn.toggled.connect(self._toggle_monitor)
        row.addWidget(self.monitor_btn)
        self.test_btn = QPushButton(theme.icon("fa5s.volume-up", theme.ACCENT),
                                    " Тест: запись → playback")
        self.test_btn.clicked.connect(self._run_test)
        row.addWidget(self.test_btn)
        gv.addLayout(row)
        self.monitor_level = QProgressBar()
        self.monitor_level.setRange(0, 100)
        self.monitor_level.setTextVisible(False)
        self.monitor_level.setFixedHeight(8)
        gv.addWidget(self.monitor_level)
        self.test_status = QLabel("")
        gv.addWidget(self.test_status)
        hint = QLabel("Мониторинг — живое прослушивание. Наденьте наушники, "
                      "иначе будет самовозбуждение (свист).")
        hint.setWordWrap(True)
        hint.setProperty("muted", True)
        gv.addWidget(hint)
        v.addWidget(g)

        g = QGroupBox("Вывод текста")
        gv = QVBoxLayout(g)
        self.output_radios = {}
        row = QHBoxLayout()
        for mode, label in [("typing", "Печать в окно"), ("paste", "Вставка Ctrl+V"),
                            ("clipboard", "Буфер обмена"), ("file", "Файл .txt")]:
            r = QRadioButton(label)
            r.toggled.connect(self._update_output_desc)
            self.output_radios[mode] = r
            row.addWidget(r)
        gv.addLayout(row)
        self.output_desc = QLabel("")
        self.output_desc.setWordWrap(True)
        self.output_desc.setProperty("muted", True)
        gv.addWidget(self.output_desc)
        v.addWidget(g)

        g = QGroupBox("Режим записи")
        gv = QVBoxLayout(g)
        self.hold_cb = QCheckBox("Hold-to-speak — запись, пока клавиша зажата")
        self.hold_cb.toggled.connect(self._update_mode_hint)
        gv.addWidget(self.hold_cb)
        self.mode_hint = QLabel("")
        self.mode_hint.setWordWrap(True)
        self.mode_hint.setProperty("muted", True)
        gv.addWidget(self.mode_hint)
        v.addWidget(g)

        g = QGroupBox("Горячие клавиши")
        gv = QVBoxLayout(g)
        self.hotkey_edit = self._hotkey_row(gv, "Запись:", "record", DEFAULTS["hotkey"])
        self.pause_edit = self._hotkey_row(gv, "Пауза / Стоп:", "pause", DEFAULTS["hotkey_pause"])
        self.hotkey_hint = QLabel("")
        self.hotkey_hint.setWordWrap(True)
        self.hotkey_hint.setProperty("muted", True)
        gv.addWidget(self.hotkey_hint)
        v.addWidget(g)

        g = QGroupBox("Голосовые команды")
        gv = QVBoxLayout(g)
        self.commands_cb = QCheckBox("Реагировать на слова-команды в распознанном тексте")
        gv.addWidget(self.commands_cb)
        self.console_cb = QCheckBox("Разрешить выполнение консольных команд")
        gv.addWidget(self.console_cb)
        warn = QLabel("Консольные команды выполняются сразу, от вашего имени и без "
                      "подтверждения. Добавляйте только те, которым доверяете.")
        warn.setWordWrap(True)
        warn.setStyleSheet(f"color: {theme.DANGER}; font-size: 12px;")
        gv.addWidget(warn)
        self._rows_layout = QVBoxLayout()
        self._rows_layout.setSpacing(6)
        gv.addLayout(self._rows_layout)
        add = QPushButton(theme.icon("fa5s.plus", theme.ACCENT), " Добавить команду")
        add.clicked.connect(lambda: self._add_cmd_row())
        gv.addWidget(add)
        hint = QLabel("Примеры: «знак точка» → написать «.»; «новая строка» → Enter; "
                      "«стереть два» → стереть 2 слова; «стоп запись» → остановить. "
                      "«Стереть N слов» удаляет последние слова, выведенные программой "
                      "Backspace'ом (в режиме файла — правит файл). Двусловные фразы "
                      "реже срабатывают случайно.")
        hint.setWordWrap(True)
        hint.setProperty("muted", True)
        gv.addWidget(hint)
        v.addWidget(g)

        g = QGroupBox("Прочее")
        gv = QVBoxLayout(g)
        self.sound_cb = QCheckBox("Звуковой сигнал при старте/остановке записи")
        self.autostart_cb = QCheckBox("Автозапуск вместе с Windows")
        self.partial_cb = QCheckBox("Показывать промежуточный текст")
        self.tray_cb = QCheckBox("Сворачивать в трей при закрытии окна")
        for cb in (self.sound_cb, self.autostart_cb, self.partial_cb, self.tray_cb):
            gv.addWidget(cb)
        cfg_label = QLabel(f"Файл настроек: {CONFIG_PATH}")
        cfg_label.setWordWrap(True)
        cfg_label.setProperty("muted", True)
        gv.addWidget(cfg_label)
        v.addWidget(g)

        self.apply_btn = QPushButton(theme.icon("fa5s.save", theme.BG), " Применить настройки")
        self.apply_btn.setProperty("accent", True)
        self.apply_btn.setFixedHeight(42)
        self.apply_btn.clicked.connect(self._apply)
        v.addWidget(self.apply_btn)
        v.addStretch(1)

    def _hotkey_row(self, gv, label, target, default):
        row = QHBoxLayout()
        lbl = QLabel(label)
        lbl.setFixedWidth(110)
        row.addWidget(lbl)
        edit = QLineEdit()
        edit.setReadOnly(True)
        row.addWidget(edit, 1)
        rec = QPushButton(theme.icon("fa5s.keyboard", theme.ACCENT), " Записать")
        rec.clicked.connect(lambda _, t=target: self._start_capture(t))
        row.addWidget(rec)
        reset = QPushButton("Сброс")
        reset.setProperty("compact", True)
        reset.clicked.connect(lambda _, t=target, d=default: self._reset_hotkey(t, d))
        row.addWidget(reset)
        gv.addLayout(row)
        return edit

    # ---------- модель ----------
    def _browse_model(self):
        path = QFileDialog.getExistingDirectory(self, "Выберите папку с моделью Vosk")
        if path:
            self.model_edit.setText(path)

    def _validate_model(self):
        ok = is_model_dir(resolve_path(self.model_edit.text().strip()))
        self.model_status.setText("Модель найдена ✓" if ok else "Модель не найдена")
        self.model_status.setStyleSheet(f"color: {theme.OK if ok else theme.DANGER};")

    def refresh_cache_status(self):
        names = [Path(p).name for p in cached_models()]
        self.cache_status.setText("В кеше: " + ", ".join(names) if names else "Кеш пуст")

    # ---------- микрофон ----------
    def _refresh_devices(self):
        self.device_combo.clear()
        self.device_combo.addItem("Системный по умолчанию", None)
        try:
            for d in AudioEngine.list_input_devices():
                self.device_combo.addItem(f"{d['index']}: {d['name']}", d["index"])
        except Exception as exc:
            self.app.banner(f"Не удалось получить список микрофонов: {exc}", "error")
        idx = self.app.config.get("device_index")
        i = self.device_combo.findData(idx) if idx is not None else 0
        self.device_combo.setCurrentIndex(max(i, 0))

    def _selected_device(self):
        return self.device_combo.currentData()

    def _toggle_monitor(self, checked):
        if checked:
            if self.app.engine.running:
                self.app.banner("Сначала остановите запись", "error")
                self.sync_monitor()
                return
            if not self.app.monitor.start(self._selected_device()):
                self.sync_monitor()
                return
        else:
            self.app.monitor.stop()
        self.sync_monitor()

    def sync_monitor(self):
        active = self.app.monitor.active
        self.monitor_btn.blockSignals(True)
        self.monitor_btn.setChecked(active)
        self.monitor_btn.blockSignals(False)
        self.monitor_btn.setText(" Остановить мониторинг" if active else " Прослушать микрофон")
        if not active:
            self.monitor_level.setValue(0)

    def _monitor_error(self, msg):
        self.sync_monitor()
        self.app.banner(msg, "error")

    def _run_test(self):
        if self.app.engine.running:
            self.app.banner("Сначала остановите запись", "error")
            return
        if self.app.monitor.active:
            self.app.monitor.stop()
            self.sync_monitor()
        if self._test is not None and self._test.isRunning():
            return
        self._test = MicTest(self._selected_device(), TEST_DURATION, parent=self)
        self._test.phase.connect(self._test_phase_changed)
        self._test.done.connect(self._test_done)
        self.test_btn.setEnabled(False)
        self._test.start()

    def _test_phase_changed(self, phase):
        self._test_phase = phase
        self._test_t0 = time.monotonic()
        self.test_status.setStyleSheet(f"color: {theme.ACCENT};")
        self._test_tick.start()
        self._update_test_label()

    def _update_test_label(self):
        left = max(0.0, TEST_DURATION - (time.monotonic() - self._test_t0))
        word = "Запись" if self._test_phase == "rec" else "Воспроизведение"
        self.test_status.setText(f"{word}… {left:.1f} с")

    def _test_done(self, ok, err):
        self._test_tick.stop()
        self.test_btn.setEnabled(True)
        self.test_status.setText("Готово ✓" if ok else f"Ошибка: {err}")
        self.test_status.setStyleSheet(f"color: {theme.OK if ok else theme.DANGER};")

    # ---------- режим / клавиши ----------
    def _update_mode_hint(self, *_):
        self.mode_hint.setText(HINT_HOLD if self.hold_cb.isChecked() else HINT_TOGGLE)
        self._update_hotkey_hint()

    def _update_hotkey_hint(self):
        text = ("Можно назначить комбинацию (Ctrl/Alt/Shift + клавиша) или одиночную "
                "клавишу. Клавиши записи и паузы должны различаться.")
        if is_bare(self._pending["record"]) or is_bare(self._pending["pause"]):
            text += (" Одиночная клавиша перехватывается приложением и не печатается "
                     "в других окнах (Windows). Чтобы не потерять букву для диктовки, "
                     "выберите редкую клавишу: CapsLock, F9, ScrollLock.")
        self.hotkey_hint.setText(text)

    def _start_capture(self, target):
        self._capture_target = target
        self.app.suspend_hotkey()
        edit = self.hotkey_edit if target == "record" else self.pause_edit
        edit.setText("Нажмите клавишу или комбинацию… (Esc — отмена)")
        self._capture_timeout.start(8000)
        self.capture.start()

    def _capture_finished(self, combo):
        self._capture_timeout.stop()
        self.capture.stop()
        if combo:
            self._pending[self._capture_target] = combo
        edit = self.hotkey_edit if self._capture_target == "record" else self.pause_edit
        edit.setText(pretty(self._pending[self._capture_target]))
        self._update_hotkey_hint()
        self.app.resume_hotkey()

    def _reset_hotkey(self, target, default):
        self._pending[target] = default
        edit = self.hotkey_edit if target == "record" else self.pause_edit
        edit.setText(pretty(default))
        self._update_hotkey_hint()

    # ---------- команды ----------
    def _add_cmd_row(self, phrase="", action="insert", value=""):
        w = QWidget()
        row = QHBoxLayout(w)
        row.setContentsMargins(0, 0, 0, 0)
        ph = QLineEdit(phrase)
        ph.setPlaceholderText("фраза, напр. «знак точка»")
        cb = QComboBox()
        for key, label in ACTIONS:
            cb.addItem(label, key)
        cb.setCurrentIndex(max(cb.findData(action), 0))
        val = QLineEdit(value)
        dele = QPushButton(theme.icon("fa5s.trash", theme.DANGER), "")
        dele.setProperty("compact", True)
        dele.setFixedWidth(36)
        row.addWidget(ph, 2)
        row.addWidget(cb, 2)
        row.addWidget(val, 2)
        row.addWidget(dele)

        def sync(*_):
            a = cb.currentData()
            val.setEnabled(a in VALUE_HINTS)
            val.setPlaceholderText(VALUE_HINTS.get(a, "—"))

        cb.currentIndexChanged.connect(sync)
        sync()
        entry = {"w": w, "ph": ph, "cb": cb, "val": val}
        dele.clicked.connect(lambda: self._del_cmd_row(entry))
        self._cmd_rows.append(entry)
        self._rows_layout.addWidget(w)

    def _del_cmd_row(self, entry):
        if entry in self._cmd_rows:
            self._cmd_rows.remove(entry)
            entry["w"].setParent(None)
            entry["w"].deleteLater()

    def _collect_commands(self):
        result = []
        for e in self._cmd_rows:
            phrase = " ".join(e["ph"].text().lower().split())
            if not phrase:
                continue
            result.append({"phrase": phrase, "action": e["cb"].currentData(),
                           "value": e["val"].text().strip()})
        return result

    # ---------- состояние / dirty ----------
    def collect_state(self) -> dict:
        return {
            "model_path": self.model_edit.text().strip(),
            "device_index": self.device_combo.currentData(),
            "output_mode": next((m for m, r in self.output_radios.items() if r.isChecked()), "typing"),
            "record_mode": "hold" if self.hold_cb.isChecked() else "toggle",
            "hotkey": self._pending["record"],
            "hotkey_pause": self._pending["pause"],
            "commands_enabled": self.commands_cb.isChecked(),
            "allow_console": self.console_cb.isChecked(),
            "voice_commands": self._collect_commands(),
            "model_cache_size": self.cache_spin.value(),
            "sound_enabled": self.sound_cb.isChecked(),
            "autostart": self.autostart_cb.isChecked(),
            "partial_updates": self.partial_cb.isChecked(),
            "minimize_to_tray": self.tray_cb.isChecked(),
        }

    def is_dirty(self) -> bool:
        return self._baseline is not None and self.collect_state() != self._baseline

    def mark_saved(self, state=None):
        self._baseline = state if state is not None else self.collect_state()
        self._update_apply_label()

    def _update_apply_label(self):
        self.apply_btn.setText(" Применить настройки • есть изменения"
                               if self.is_dirty() else " Применить настройки")

    def _validate_state(self, s):
        if not is_model_dir(resolve_path(s["model_path"])):
            self._validate_model()
            return "Укажите корректную папку модели"
        if s["hotkey"] == s["hotkey_pause"]:
            return "Клавиши записи и паузы не должны совпадать"
        seen = set()
        for c in s["voice_commands"]:
            if c["action"] in ("insert", "console") and not c["value"]:
                return f"Для команды «{c['phrase']}» не задан текст/команда"
            if c["action"] == "erase" and (not c["value"].isdigit() or int(c["value"]) < 1):
                return f"Для «{c['phrase']}» укажите число слов ≥ 1"
            if c["phrase"] in seen:
                return f"Фраза «{c['phrase']}» повторяется"
            seen.add(c["phrase"])
        return None

    def try_apply(self) -> bool:
        state = self.collect_state()
        err = self._validate_state(state)
        if err:
            self.app.banner(err, "error")
            return False
        self.apply_requested.emit(state)
        self.mark_saved(state)
        return True

    def _apply(self):
        self.try_apply()

    # ---------- прочее ----------
    def _update_output_desc(self, *_):
        for mode, r in self.output_radios.items():
            if r.isChecked():
                self.output_desc.setText(OUTPUT_DESCS[mode])
                return

    def reload_from_config(self):
        cfg = self.app.config
        self.model_edit.setText(cfg.get("model_path", ""))
        self._validate_model()
        self.cache_spin.setValue(int(cfg.get("model_cache_size", 2)))
        self.refresh_cache_status()
        self._refresh_devices()
        r = self.output_radios.get(cfg.get("output_mode", "typing"))
        if r:
            r.setChecked(True)
        self._update_output_desc()
        self.hold_cb.setChecked(cfg.get("record_mode") == "hold")
        self._update_mode_hint()
        self._pending["record"] = cfg.get("hotkey", DEFAULTS["hotkey"])
        self._pending["pause"] = cfg.get("hotkey_pause", DEFAULTS["hotkey_pause"])
        self.hotkey_edit.setText(pretty(self._pending["record"]))
        self.pause_edit.setText(pretty(self._pending["pause"]))
        self._update_hotkey_hint()
        self.commands_cb.setChecked(bool(cfg.get("commands_enabled")))
        self.console_cb.setChecked(bool(cfg.get("allow_console")))
        for e in list(self._cmd_rows):
            self._del_cmd_row(e)
        for c in cfg.get("voice_commands", []):
            self._add_cmd_row(c.get("phrase", ""), c.get("action", "insert"), c.get("value", ""))
        self.sound_cb.setChecked(bool(cfg.get("sound_enabled")))
        self.autostart_cb.setChecked(is_autostart_enabled())
        self.partial_cb.setChecked(bool(cfg.get("partial_updates", True)))
        self.tray_cb.setChecked(bool(cfg.get("minimize_to_tray", True)))
        self.sync_monitor()
        self.mark_saved()

    def on_leave(self):
        if self.capture.is_active():
            self._capture_finished("")
        if self.app.monitor.active:
            self.app.monitor.stop()
            self.sync_monitor()