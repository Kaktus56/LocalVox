import time
from pathlib import Path

from PySide6.QtCore import QTimer, Signal, QObject, QEvent, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGroupBox, QLabel,
                               QPushButton, QLineEdit, QComboBox, QRadioButton,
                               QCheckBox, QProgressBar, QFileDialog, QSpinBox,
                               QStackedWidget, QScrollArea, QButtonGroup, QApplication)

import theme
from config import (resolve_path, DEFAULTS, CONFIG_PATH, BASE_DIR,
                    export_settings, import_settings_file)
from i18n import tr, available
from audio_engine import AudioEngine, MicTest, is_model_dir, cached_models
from punctuation import is_punct_dir
from hotkeys import HotkeyCapture, pretty, is_bare, normalize_combo
from voice_commands import ACTIONS
from autostart import is_autostart_enabled

HINT_VALUES = {"insert": "cmd.value_text", "console": "cmd.value_console",
               "erase": "cmd.value_erase", "hotkey": "cmd.value_hotkey",
               "launch": "cmd.value_launch"}
TEST_DURATION = 3.0


class _WheelGuard(QObject):
    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Wheel:
            fw = QApplication.focusWidget()
            if fw is not obj and not (fw is not None and obj.isAncestorOf(fw)):
                event.ignore()
                return True
        return False


class SettingsPage(QWidget):
    apply_requested = Signal(dict)

    def __init__(self, app):
        super().__init__()
        self.app = app
        self._pending = {"record": DEFAULTS["hotkey"], "pause": DEFAULTS["hotkey_pause"],
                         "commands": DEFAULTS["hotkey_commands"]}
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

        self.app.monitor.level.connect(
            lambda v: self.monitor_level.setValue(min(100, int(v * 100))))
        self.app.monitor.error.connect(self._monitor_error)
        self.reload_from_config()

        self._dirty_tick = QTimer(self)
        self._dirty_tick.setInterval(400)
        self._dirty_tick.timeout.connect(self._update_apply_label)
        self._dirty_tick.start()

    # ---------- построение ----------
    def _build(self):
        v = QVBoxLayout(self)
        v.setSpacing(10)

        nav = QWidget()
        nav.setStyleSheet("background: transparent;")
        nh = QHBoxLayout(nav)
        nh.setContentsMargins(0, 0, 0, 0)
        nh.setSpacing(8)
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._nav_buttons = []
        tabs = [("tab.main", "fa5s.sliders-h", self._page_main),
                ("tab.dictation", "fa5s.pen", self._page_dictation),
                ("tab.commands", "fa5s.terminal", self._page_commands),
                ("tab.system", "fa5s.cogs", self._page_system)]
        self.pages = QStackedWidget()
        for i, (key, ic, builder) in enumerate(tabs):
            b = QPushButton(theme.icon(ic, theme.MUTED), " " + tr(key))
            b.setCheckable(True)
            b.setProperty("nav", True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _, idx=i: self.pages.setCurrentIndex(idx))
            self._nav_group.addButton(b, i)
            self._nav_buttons.append(b)
            nh.addWidget(b, 1)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            scroll.setWidget(builder())
            self.pages.addWidget(scroll)
        self._nav_buttons[0].setChecked(True)
        v.addWidget(nav)
        v.addWidget(self.pages, 1)

        self.apply_btn = QPushButton(theme.icon("fa5s.save", theme.BG), " " + tr("btn.apply"))
        self.apply_btn.setProperty("accent", True)
        self.apply_btn.setFixedHeight(42)
        self.apply_btn.clicked.connect(self._apply)
        v.addWidget(self.apply_btn)

        self._wheel_guard = _WheelGuard(self)
        for cls in (QComboBox, QSpinBox):
            for w in self.findChildren(cls):
                w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                w.installEventFilter(self._wheel_guard)

    def _page_main(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setSpacing(10)

        row = QHBoxLayout()
        row.addWidget(QLabel(tr("misc.language")))
        self.lang_combo = QComboBox()
        for code, name in available():
            self.lang_combo.addItem(name, code)
        row.addWidget(self.lang_combo, 1)
        v.addLayout(row)

        g = QGroupBox(tr("settings.group_model"))
        gv = QVBoxLayout(g)
        row = QHBoxLayout()
        for label, path in [(tr("settings.small"), "models/vosk-model-small-ru-0.22"),
                            (tr("settings.large"), "models/vosk-model-ru-0.42")]:
            b = QPushButton(label)
            b.clicked.connect(lambda _, p=path: self.model_edit.setText(p))
            row.addWidget(b)
        row.addStretch(1)
        gv.addLayout(row)
        row = QHBoxLayout()
        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText(tr("settings.model_path_ph"))
        self.model_edit.textChanged.connect(self._validate_model)
        row.addWidget(self.model_edit, 1)
        browse = QPushButton(theme.icon("fa5s.folder-open", theme.ACCENT), tr("btn.browse"))
        browse.clicked.connect(self._browse_model)
        row.addWidget(browse)
        gv.addLayout(row)
        self.model_status = QLabel("")
        self.model_status.setProperty("muted", True)
        gv.addWidget(self.model_status)
        row = QHBoxLayout()
        row.addWidget(QLabel(tr("settings.cache_label")))
        self.cache_spin = QSpinBox()
        self.cache_spin.setRange(1, 4)
        self.cache_spin.setToolTip(tr("settings.cache_tip"))
        self.cache_spin.setFixedWidth(70)
        row.addWidget(self.cache_spin)
        self.cache_status = QLabel("")
        self.cache_status.setProperty("muted", True)
        self.cache_status.setWordWrap(True)
        row.addWidget(self.cache_status, 1)
        gv.addLayout(row)
        v.addWidget(g)

        g = QGroupBox(tr("settings.group_mic"))
        gv = QVBoxLayout(g)
        row = QHBoxLayout()
        self.device_combo = QComboBox()
        row.addWidget(self.device_combo, 1)
        refresh = QPushButton(theme.icon("fa5s.sync-alt", theme.ACCENT), "")
        refresh.setProperty("compact", True)
        refresh.setFixedWidth(40)
        refresh.setToolTip(tr("settings.refresh_devices"))
        refresh.clicked.connect(self._refresh_devices)
        row.addWidget(refresh)
        gv.addLayout(row)
        row = QHBoxLayout()
        self.monitor_btn = QPushButton(theme.icon("fa5s.headphones", theme.ACCENT),
                                       " " + tr("settings.monitor_on"))
        self.monitor_btn.setCheckable(True)
        self.monitor_btn.toggled.connect(self._toggle_monitor)
        row.addWidget(self.monitor_btn)
        self.test_btn = QPushButton(theme.icon("fa5s.volume-up", theme.ACCENT),
                                    " " + tr("settings.test"))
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
        hint = QLabel(tr("settings.mic_hint"))
        hint.setWordWrap(True)
        hint.setProperty("muted", True)
        gv.addWidget(hint)
        v.addWidget(g)

        g = QGroupBox(tr("settings.group_output"))
        gv = QVBoxLayout(g)
        self.output_radios = {}
        row = QHBoxLayout()
        for mode in ("typing", "paste", "clipboard", "file"):
            r = QRadioButton(tr("out." + mode))
            r.toggled.connect(self._update_output_desc)
            self.output_radios[mode] = r
            row.addWidget(r)
        gv.addLayout(row)
        self.output_desc = QLabel("")
        self.output_desc.setWordWrap(True)
        self.output_desc.setProperty("muted", True)
        gv.addWidget(self.output_desc)
        v.addWidget(g)

        g = QGroupBox(tr("settings.group_record_mode"))
        gv = QVBoxLayout(g)
        self.hold_cb = QCheckBox(tr("mode.hold"))
        self.hold_cb.toggled.connect(self._update_mode_hint)
        gv.addWidget(self.hold_cb)
        self.mode_hint = QLabel("")
        self.mode_hint.setWordWrap(True)
        self.mode_hint.setProperty("muted", True)
        gv.addWidget(self.mode_hint)
        v.addWidget(g)

        g = QGroupBox(tr("group.wake"))
        gv = QVBoxLayout(g)
        self.wake_cb = QCheckBox(tr("wake.enable"))
        gv.addWidget(self.wake_cb)
        self._wake_details = QWidget()
        wv = QVBoxLayout(self._wake_details)
        wv.setContentsMargins(0, 4, 0, 0)
        row = QHBoxLayout()
        self.wake_edit = QLineEdit()
        self.wake_edit.setPlaceholderText(tr("wake.phrase_ph"))
        row.addWidget(self.wake_edit, 1)
        row.addWidget(QLabel(tr("wake.timeout")))
        self.sleep_spin = QSpinBox()
        self.sleep_spin.setRange(5, 300)
        self.sleep_spin.setSuffix(" s")
        self.sleep_spin.setFixedWidth(90)
        row.addWidget(self.sleep_spin)
        wv.addLayout(row)
        hint = QLabel(tr("wake.hint"))
        hint.setWordWrap(True)
        hint.setProperty("muted", True)
        wv.addWidget(hint)
        gv.addWidget(self._wake_details)
        self.wake_cb.toggled.connect(self._wake_details.setVisible)
        v.addWidget(g)

        g = QGroupBox(tr("settings.group_hotkeys"))
        gv = QVBoxLayout(g)
        self.hotkey_edit = self._hotkey_row(gv, tr("hk.record"), "record", DEFAULTS["hotkey"])
        self.pause_edit = self._hotkey_row(gv, tr("hk.pause"), "pause", DEFAULTS["hotkey_pause"])
        self.hotkey_hint = QLabel("")
        self.hotkey_hint.setWordWrap(True)
        self.hotkey_hint.setProperty("muted", True)
        gv.addWidget(self.hotkey_hint)
        v.addWidget(g)
        v.addStretch(1)
        return page

    def _page_dictation(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setSpacing(10)

        g = QGroupBox(tr("dict.group_transform"))
        gv = QVBoxLayout(g)
        self.numbers_cb = QCheckBox(tr("dict.numbers"))
        self.math_cb = QCheckBox(tr("dict.math"))
        gv.addWidget(self.numbers_cb)
        gv.addWidget(self.math_cb)
        hint = QLabel(tr("dict.hint"))
        hint.setWordWrap(True)
        hint.setProperty("muted", True)
        gv.addWidget(hint)
        v.addWidget(g)

        g = QGroupBox(tr("dict.group_repl"))
        gv = QVBoxLayout(g)
        row = QHBoxLayout()
        self.repl_edit = QLineEdit()
        self.repl_edit.setPlaceholderText(tr("dict.repl_path_ph"))
        row.addWidget(self.repl_edit, 1)
        rb = QPushButton(theme.icon("fa5s.folder-open", theme.ACCENT), tr("btn.browse"))
        rb.clicked.connect(self._browse_repl)
        row.addWidget(rb)
        ex = QPushButton(tr("btn.example"))
        ex.setProperty("compact", True)
        ex.clicked.connect(self._create_repl_example)
        row.addWidget(ex)
        gv.addLayout(row)
        self.repl_status = QLabel("")
        self.repl_status.setProperty("muted", True)
        gv.addWidget(self.repl_status)
        v.addWidget(g)

        g = QGroupBox(tr("settings.group_punct"))
        gv = QVBoxLayout(g)
        self.punct_cb = QCheckBox(tr("punct.enable"))
        gv.addWidget(self.punct_cb)
        self._punct_details = QWidget()
        pv = QVBoxLayout(self._punct_details)
        pv.setContentsMargins(0, 4, 0, 0)
        row = QHBoxLayout()
        row.addWidget(QLabel(tr("punct.backend")))
        self.punct_backend = QComboBox()
        for code in ("auto", "sbert", "hf"):
            self.punct_backend.addItem(tr("punct." + code), code)
        row.addWidget(self.punct_backend, 1)
        pv.addLayout(row)
        row = QHBoxLayout()
        self.punct_edit = QLineEdit()
        self.punct_edit.setPlaceholderText(tr("punct.path_ph"))
        row.addWidget(self.punct_edit, 1)
        pb = QPushButton(theme.icon("fa5s.folder-open", theme.ACCENT), tr("btn.browse"))
        pb.clicked.connect(self._browse_punct)
        row.addWidget(pb)
        pv.addLayout(row)
        self.punct_status = QLabel(tr("punct.status_off"))
        self.punct_status.setProperty("muted", True)
        self.punct_status.setWordWrap(True)
        pv.addWidget(self.punct_status)
        hint = QLabel(tr("punct.hint"))
        hint.setWordWrap(True)
        hint.setProperty("muted", True)
        pv.addWidget(hint)
        gv.addWidget(self._punct_details)
        self.punct_cb.toggled.connect(self._punct_details.setVisible)
        v.addWidget(g)

        g = QGroupBox(tr("group.recordio"))
        gv = QVBoxLayout(g)
        self.timestamps_cb = QCheckBox(tr("io.timestamps"))
        self.srt_cb = QCheckBox(tr("io.srt"))
        self.wav_cb = QCheckBox(tr("io.wav"))
        for cb in (self.timestamps_cb, self.srt_cb, self.wav_cb):
            gv.addWidget(cb)
        hint = QLabel(tr("io.hint"))
        hint.setWordWrap(True)
        hint.setProperty("muted", True)
        gv.addWidget(hint)
        v.addWidget(g)
        v.addStretch(1)
        return page

    def _page_commands(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setSpacing(10)

        # 1. Список команд — основа для всех режимов, идёт первым
        g = QGroupBox(tr("cmd.group_list"))
        gv = QVBoxLayout(g)
        hint_top = QLabel(tr("cmd.hint"))
        hint_top.setWordWrap(True)
        hint_top.setProperty("muted", True)
        gv.addWidget(hint_top)
        self._rows_layout = QVBoxLayout()
        self._rows_layout.setSpacing(6)
        gv.addLayout(self._rows_layout)
        add = QPushButton(theme.icon("fa5s.plus", theme.ACCENT),
                          " " + tr("btn.add_command"))
        add.clicked.connect(lambda: self._add_cmd_row())
        gv.addWidget(add)
        v.addWidget(g)

        # 2. Команды внутри обычной диктовки — просто свитч + подсказка, без рамки
        self.commands_cb = QCheckBox(tr("cmd.enable"))
        v.addWidget(self.commands_cb)
        inline_hint = QLabel(tr("cmd.inline_hint"))
        inline_hint.setWordWrap(True)
        inline_hint.setProperty("muted", True)
        v.addWidget(inline_hint)

        # 3. Режим «только команды» — отдельная клавиша
        g = QGroupBox(tr("cmd.group_mode"))
        gv = QVBoxLayout(g)
        self.cmdmode_cb = QCheckBox(tr("cmdmode.enable"))
        gv.addWidget(self.cmdmode_cb)
        self._cmdmode_details = QWidget()
        mv = QVBoxLayout(self._cmdmode_details)
        mv.setContentsMargins(0, 4, 0, 0)
        self.commands_edit = self._hotkey_row(mv, tr("hk.commands"), "commands",
                                              DEFAULTS["hotkey_commands"])
        hint = QLabel(tr("cmdmode.hint"))
        hint.setWordWrap(True)
        hint.setProperty("muted", True)
        mv.addWidget(hint)
        gv.addWidget(self._cmdmode_details)
        self.cmdmode_cb.toggled.connect(self._cmdmode_details.setVisible)
        v.addWidget(g)

        # 4. Разрешения — в самом низу, с предупреждением
        g = QGroupBox(tr("cmd.group_perms"))
        gv = QVBoxLayout(g)
        self.console_cb = QCheckBox(tr("cmd.console"))
        self.launch_cb = QCheckBox(tr("cmd.launch"))
        gv.addWidget(self.console_cb)
        gv.addWidget(self.launch_cb)
        warn = QLabel(tr("cmd.warn"))
        warn.setWordWrap(True)
        warn.setStyleSheet(f"color: {theme.DANGER}; font-size: 12px;")
        gv.addWidget(warn)
        v.addWidget(g)

        v.addStretch(1)
        return page

    def _page_system(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setSpacing(10)

        g = QGroupBox(tr("settings.group_behavior"))
        gv = QVBoxLayout(g)
        self.hud_cb = QCheckBox(tr("misc.hud"))
        self.stats_cb = QCheckBox(tr("misc.stats"))
        self.sound_cb = QCheckBox(tr("misc.sound"))
        self.partial_cb = QCheckBox(tr("misc.partial"))
        self.autostart_cb = QCheckBox(tr("misc.autostart"))
        self.tray_cb = QCheckBox(tr("misc.tray"))
        for cb in (self.hud_cb, self.stats_cb, self.sound_cb, self.partial_cb,
                   self.autostart_cb, self.tray_cb):
            gv.addWidget(cb)
        v.addWidget(g)

        g = QGroupBox(tr("settings.group_files"))
        gv = QVBoxLayout(g)
        cfg_label = QLabel(tr("misc.config_path", path=CONFIG_PATH))
        cfg_label.setWordWrap(True)
        cfg_label.setProperty("muted", True)
        gv.addWidget(cfg_label)
        logs_btn = QPushButton(theme.icon("fa5s.file-alt", theme.ACCENT),
                               " " + tr("btn.open_logs"))
        logs_btn.clicked.connect(self._open_logs)
        gv.addWidget(logs_btn)
        v.addWidget(g)
        v.addStretch(1)

        row = QHBoxLayout()
        exp = QPushButton(theme.icon("fa5s.file-export", theme.ACCENT),
                          " " + tr("btn.export"))
        exp.clicked.connect(self._export_settings)
        imp = QPushButton(theme.icon("fa5s.file-import", theme.ACCENT),
                          " " + tr("btn.import"))
        imp.clicked.connect(self._import_settings)
        row.addWidget(exp)
        row.addWidget(imp)
        gv.addLayout(row)
        return page

    def _open_logs(self):
        d = BASE_DIR / "logs"
        d.mkdir(exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    def _hotkey_row(self, gv, label, target, default):
        row = QHBoxLayout()
        lbl = QLabel(label)
        lbl.setFixedWidth(110)
        row.addWidget(lbl)
        edit = QLineEdit()
        edit.setReadOnly(True)
        row.addWidget(edit, 1)
        rec = QPushButton(theme.icon("fa5s.keyboard", theme.ACCENT), " " + tr("btn.record_key"))
        rec.clicked.connect(lambda _, t=target: self._start_capture(t))
        row.addWidget(rec)
        clear = QPushButton(theme.icon("fa5s.times", theme.MUTED), "")
        clear.setProperty("compact", True)
        clear.setFixedWidth(34)
        clear.setToolTip(tr("hk.clear_tip"))
        clear.clicked.connect(lambda _, t=target: self._reset_hotkey(t, ""))
        row.addWidget(clear)
        reset = QPushButton(tr("btn.reset"))
        reset.setProperty("compact", True)
        reset.clicked.connect(lambda _, t=target, d=default: self._reset_hotkey(t, d))
        row.addWidget(reset)
        gv.addLayout(row)
        return edit

    # ---------- модель ----------
    def _browse_model(self):
        path = QFileDialog.getExistingDirectory(self, tr("settings.group_model"))
        if path:
            self.model_edit.setText(path)

    def _validate_model(self):
        ok = is_model_dir(resolve_path(self.model_edit.text().strip()))
        self.model_status.setText(tr("settings.model_found") if ok
                                  else tr("settings.model_missing"))
        self.model_status.setStyleSheet(f"color: {theme.OK if ok else theme.DANGER};")

    def refresh_cache_status(self):
        names = [Path(p).name for p in cached_models()]
        self.cache_status.setText((tr("settings.cache_in") + " " + ", ".join(names))
                                  if names else tr("settings.cache_empty"))

    # ---------- диктовка ----------
    def _browse_repl(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("dict.repl_path_ph"), "",
                                              "JSON/CSV (*.json *.csv)")
        if path:
            self.repl_edit.setText(path)

    def _create_repl_example(self):
        p = BASE_DIR / "replacements.example.json"
        p.write_text('{\n  "гитхаб": "GitHub",\n  "джон доу": "John Doe",\n'
                     '  "вася пупкин": "Василий Пупкин"\n}\n', encoding="utf-8")
        self.repl_edit.setText(str(p))
        self.app.banner(tr("banner.example_created", path=p))

    def set_repl_status(self, count):
        if count < 0:
            self.repl_status.setText(tr("dict.repl_error"))
            self.repl_status.setStyleSheet(f"color: {theme.DANGER};")
        elif count == 0:
            self.repl_status.setText(tr("dict.repl_off"))
            self.repl_status.setStyleSheet(f"color: {theme.MUTED};")
        else:
            self.repl_status.setText(tr("dict.repl_status", n=count))
            self.repl_status.setStyleSheet(f"color: {theme.OK};")

    # ---------- пунктуация ----------
    def _browse_punct(self):
        path = QFileDialog.getExistingDirectory(self, tr("settings.group_punct"))
        if path:
            self.punct_edit.setText(path)

    def set_punct_status(self, state, err=""):
        key = {"off": "punct.status_off", "loading": "punct.status_loading",
               "ok": "punct.status_ok", "fail": "punct.status_fail"}[state]
        text = tr(key) + (f" {err}" if err else "")
        self.punct_status.setText(text)
        color = {"off": theme.MUTED, "loading": theme.ACCENT,
                 "ok": theme.OK, "fail": theme.DANGER}[state]
        self.punct_status.setStyleSheet(f"color: {color};")

    # ---------- микрофон ----------
    def _refresh_devices(self):
        self.device_combo.clear()
        self.device_combo.addItem(tr("settings.device_default"), None)
        try:
            for d in AudioEngine.list_input_devices():
                self.device_combo.addItem(f"{d['index']}: {d['name']}", d["index"])
        except Exception as exc:
            self.app.banner(tr("banner.devices_fail", err=exc), "error")
        idx = self.app.config.get("device_index")
        i = self.device_combo.findData(idx) if idx is not None else 0
        self.device_combo.setCurrentIndex(max(i, 0))

    def _selected_device(self):
        return self.device_combo.currentData()

    def _toggle_monitor(self, checked):
        if checked:
            if self.app.engine.running:
                self.app.banner(tr("banner.recording_stop_first"), "error")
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
        self.monitor_btn.setText(" " + tr("settings.monitor_off" if active
                                          else "settings.monitor_on"))
        if not active:
            self.monitor_level.setValue(0)

    def _monitor_error(self, msg):
        self.sync_monitor()
        self.app.banner(msg, "error")

    def _run_test(self):
        if self.app.engine.running:
            self.app.banner(tr("banner.recording_stop_first"), "error")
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
        word = tr("settings.test_rec") if self._test_phase == "rec" else tr("settings.test_play")
        self.test_status.setText(f"{word} {left:.1f}")

    def _test_done(self, ok, err):
        self._test_tick.stop()
        self.test_btn.setEnabled(True)
        self.test_status.setText(tr("settings.test_done") if ok
                                 else tr("settings.test_err", err=err))
        self.test_status.setStyleSheet(f"color: {theme.OK if ok else theme.DANGER};")

    # ---------- режим / клавиши ----------
    def _update_mode_hint(self, *_):
        self.mode_hint.setText(tr("mode.hint_hold") if self.hold_cb.isChecked()
                               else tr("mode.hint_toggle"))
        self._update_hotkey_hint()

    def _update_hotkey_hint(self):
        text = tr("hk.hint")
        if any(is_bare(self._pending[k]) for k in ("record", "pause", "commands")):
            text += " " + tr("hk.hint_bare")
        self.hotkey_hint.setText(text)

    def _capture_edit(self, target):
        if isinstance(target, tuple):
            return target[1]["val"]
        return {"record": self.hotkey_edit, "pause": self.pause_edit,
                "commands": self.commands_edit}[target]

    def _show_hotkey(self, target):
        val = self._pending.get(target, "")
        self._capture_edit(target).setText(pretty(val) if val else tr("hk.none"))

    def _start_capture(self, target):
        self._capture_target = target
        self.app.suspend_hotkey()
        self._capture_edit(target).setText(tr("hk.press"))
        self._capture_timeout.start(8000)
        self.capture.start()

    def _capture_finished(self, combo):
        self._capture_timeout.stop()
        self.capture.stop()
        target = self._capture_target
        if combo:
            if isinstance(target, tuple):
                target[1]["val"].setText(combo)
            else:
                self._pending[target] = combo
        if not isinstance(target, tuple):
            self._show_hotkey(target)
        self._update_hotkey_hint()
        self.app.resume_hotkey()

    def _reset_hotkey(self, target, default):
        self._pending[target] = default
        self._show_hotkey(target)
        self._update_hotkey_hint()

    # ---------- команды ----------
    def _add_cmd_row(self, phrase="", action="insert", value=""):
        w = QWidget()
        row = QHBoxLayout(w)
        row.setContentsMargins(0, 0, 0, 0)
        ph = QLineEdit(phrase)
        ph.setPlaceholderText(tr("cmd.phrase_ph"))
        cb = QComboBox()
        for key in ACTIONS:
            cb.addItem(tr("action." + key), key)
        cb.setCurrentIndex(max(cb.findData(action), 0))
        val = QLineEdit(value)
        btn_key = QPushButton(theme.icon("fa5s.keyboard", theme.ACCENT), "")
        btn_key.setProperty("compact", True)
        btn_key.setFixedWidth(34)
        btn_file = QPushButton(theme.icon("fa5s.folder-open", theme.ACCENT), "")
        btn_file.setProperty("compact", True)
        btn_file.setFixedWidth(34)
        dele = QPushButton(theme.icon("fa5s.trash", theme.DANGER), "")
        dele.setProperty("compact", True)
        dele.setFixedWidth(34)
        row.addWidget(ph, 2)
        row.addWidget(cb, 2)
        row.addWidget(val, 2)
        row.addWidget(btn_key)
        row.addWidget(btn_file)
        row.addWidget(dele)
        entry = {"w": w, "ph": ph, "cb": cb, "val": val}

        def sync(*_):
            a = cb.currentData()
            val.setEnabled(a in HINT_VALUES)
            val.setPlaceholderText(tr(HINT_VALUES[a]) if a in HINT_VALUES else "—")
            btn_key.setVisible(a == "hotkey")
            btn_file.setVisible(a == "launch")

        cb.currentIndexChanged.connect(sync)
        btn_key.clicked.connect(lambda: self._start_capture(("row", entry)))
        btn_file.clicked.connect(lambda: self._browse_launch(entry))
        sync()
        dele.clicked.connect(lambda: self._del_cmd_row(entry))
        self._cmd_rows.append(entry)
        self._rows_layout.addWidget(w)
        cb.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        cb.installEventFilter(self._wheel_guard)

    def _browse_launch(self, entry):
        path, _ = QFileDialog.getOpenFileName(
            self, tr("action.launch"), "",
            tr("cmd.exe_filter") + ";;" + tr("cmd.all_files"))
        if path:
            entry["val"].setText(path)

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

    # ---------- состояние ----------
    def collect_state(self):
        return {
            "language": self.lang_combo.currentData() or "ru",
            "model_path": self.model_edit.text().strip(),
            "device_index": self.device_combo.currentData(),
            "output_mode": next((m for m, r in self.output_radios.items() if r.isChecked()),
                                "typing"),
            "record_mode": "hold" if self.hold_cb.isChecked() else "toggle",
            "hotkey": self._pending["record"],
            "hotkey_pause": self._pending["pause"],
            "hotkey_commands": self._pending["commands"],
            "commands_enabled": self.commands_cb.isChecked(),
            "cmdmode_enabled": self.cmdmode_cb.isChecked(),
            "allow_console": self.console_cb.isChecked(),
            "allow_launch": self.launch_cb.isChecked(),
            "voice_commands": self._collect_commands(),
            "model_cache_size": self.cache_spin.value(),
            "replacements_path": self.repl_edit.text().strip(),
            "numbers_enabled": self.numbers_cb.isChecked(),
            "math_enabled": self.math_cb.isChecked(),
            "punct_enabled": self.punct_cb.isChecked(),
            "punct_model_path": self.punct_edit.text().strip(),
            "punct_backend": self.punct_backend.currentData(),
            "wake_enabled": self.wake_cb.isChecked(),
            "wake_phrase": " ".join(self.wake_edit.text().lower().split()),
            "sleep_timeout": self.sleep_spin.value(),
            "hud_enabled": self.hud_cb.isChecked(),
            "timestamps_enabled": self.timestamps_cb.isChecked(),
            "srt_enabled": self.srt_cb.isChecked(),
            "wav_record": self.wav_cb.isChecked(),
            "stats_enabled": self.stats_cb.isChecked(),
            "sound_enabled": self.sound_cb.isChecked(),
            "autostart": self.autostart_cb.isChecked(),
            "partial_updates": self.partial_cb.isChecked(),
            "minimize_to_tray": self.tray_cb.isChecked(),
        }

    def is_dirty(self):
        return self._baseline is not None and self.collect_state() != self._baseline

    def mark_saved(self, state=None):
        self._baseline = state if state is not None else self.collect_state()
        self._update_apply_label()

    def _update_apply_label(self):
        self.apply_btn.setText(" " + tr("btn.apply_dirty" if self.is_dirty()
                                        else "btn.apply"))

    def _validate_state(self, s):
        if not is_model_dir(resolve_path(s["model_path"])):
            self._validate_model()
            return tr("err.model_dir")
        keys = [k for k in (s["hotkey"], s["hotkey_pause"], s["hotkey_commands"]) if k]
        if len(set(keys)) != len(keys):
            return tr("err.keys_same")
        for key in ("hotkey", "hotkey_pause", "hotkey_commands"):
            if s[key] and not normalize_combo(s[key]):
                return tr("err.hotkey_generic", combo=s[key])
        if s["wake_enabled"] and not s["wake_phrase"]:
            return tr("err.wake_phrase")
        if s["cmdmode_enabled"] and not s["voice_commands"]:
            return tr("err.cmdmode_empty")
        if s["punct_enabled"] and not is_punct_dir(resolve_path(s["punct_model_path"])):
            return tr("err.punct_dir")
        seen = set()
        for c in s["voice_commands"]:
            a = c["action"]
            if a in ("insert", "console", "launch") and not c["value"]:
                return tr("cmd.need_value", phrase=c["phrase"])
            if a == "erase" and (not c["value"].isdigit() or int(c["value"]) < 1):
                return tr("cmd.need_number", phrase=c["phrase"])
            if a == "hotkey" and not normalize_combo(c["value"]):
                return tr("cmd.bad_combo", phrase=c["phrase"])
            if c["phrase"] in seen:
                return tr("cmd.dup", phrase=c["phrase"])
            seen.add(c["phrase"])
        return None

    def try_apply(self):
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

    def _update_output_desc(self, *_):
        for mode, r in self.output_radios.items():
            if r.isChecked():
                self.output_desc.setText(tr("out.desc_" + mode))
                return

    def _fill(self, cfg):
        self.pages.setCurrentIndex(0)
        self._nav_buttons[0].setChecked(True)
        i = self.lang_combo.findData(cfg.get("language", "ru"))
        self.lang_combo.setCurrentIndex(max(i, 0))
        self.model_edit.setText(cfg.get("model_path", ""))
        self._validate_model()
        self.cache_spin.setValue(int(cfg.get("model_cache_size", 2)))
        self.refresh_cache_status()
        self._refresh_devices()
        r = self.output_radios.get(cfg.get("output_mode", "typing"))
        if r:
            r.setChecked(True)
        self._update_output_desc()
        self.numbers_cb.setChecked(bool(cfg.get("numbers_enabled")))
        self.math_cb.setChecked(bool(cfg.get("math_enabled")))
        self.repl_edit.setText(cfg.get("replacements_path", ""))
        self.punct_cb.setChecked(bool(cfg.get("punct_enabled")))
        self._punct_details.setVisible(self.punct_cb.isChecked())
        self.punct_edit.setText(cfg.get("punct_model_path", ""))
        i = self.punct_backend.findData(cfg.get("punct_backend", "auto"))
        self.punct_backend.setCurrentIndex(max(i, 0))
        self.timestamps_cb.setChecked(bool(cfg.get("timestamps_enabled")))
        self.srt_cb.setChecked(bool(cfg.get("srt_enabled")))
        self.wav_cb.setChecked(bool(cfg.get("wav_record")))
        self.hold_cb.setChecked(cfg.get("record_mode") == "hold")
        self.wake_cb.setChecked(bool(cfg.get("wake_enabled")))
        self._wake_details.setVisible(self.wake_cb.isChecked())
        self.wake_edit.setText(cfg.get("wake_phrase", ""))
        self.sleep_spin.setValue(int(cfg.get("sleep_timeout", 20)))
        self._update_mode_hint()
        for k, cfg_key in (("record", "hotkey"), ("pause", "hotkey_pause"),
                           ("commands", "hotkey_commands")):
            self._pending[k] = cfg.get(cfg_key, DEFAULTS[cfg_key])
            self._show_hotkey(k)
        self._update_hotkey_hint()
        self.commands_cb.setChecked(bool(cfg.get("commands_enabled")))
        self.cmdmode_cb.setChecked(bool(cfg.get("cmdmode_enabled")))
        self._cmdmode_details.setVisible(self.cmdmode_cb.isChecked())
        self.console_cb.setChecked(bool(cfg.get("allow_console")))
        self.launch_cb.setChecked(bool(cfg.get("allow_launch")))
        for e in list(self._cmd_rows):
            self._del_cmd_row(e)
        for c in cfg.get("voice_commands", []):
            self._add_cmd_row(c.get("phrase", ""), c.get("action", "insert"),
                              c.get("value", ""))
        self.hud_cb.setChecked(bool(cfg.get("hud_enabled")))
        self.stats_cb.setChecked(bool(cfg.get("stats_enabled")))
        self.sound_cb.setChecked(bool(cfg.get("sound_enabled")))
        self.autostart_cb.setChecked(is_autostart_enabled())
        self.partial_cb.setChecked(bool(cfg.get("partial_updates", True)))
        self.tray_cb.setChecked(bool(cfg.get("minimize_to_tray", True)))
        self.sync_monitor()

    def reload_from_config(self):
        self._fill(self.app.config)
        self.mark_saved()

    def _export_settings(self):
        path, _ = QFileDialog.getSaveFileName(
            self, tr("btn.export"), "voice-input-settings.json", "JSON (*.json)")
        if not path:
            return
        try:
            export_settings(self.app.config, path)
            self.app.banner(tr("banner.exported", path=path))
        except Exception as exc:
            self.app.banner(tr("banner.export_fail", err=exc), "error")

    def _import_settings(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("btn.import"), "",
                                              "JSON (*.json)")
        if not path:
            return
        try:
            cfg = import_settings_file(path)
        except Exception as exc:
            self.app.banner(tr("banner.import_fail", err=exc), "error")
            return
        # машинно-зависимое оставляем локальным
        for k in ("device_index", "hud_pos", "autostart"):
            cfg[k] = self.app.config.get(k)
        self._fill(cfg)
        self.app.banner(tr("banner.imported"))

    def on_leave(self):
        if self.capture.is_active():
            self._capture_finished("")
        if self.app.monitor.active:
            self.app.monitor.stop()
            self.sync_monitor()