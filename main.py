import ctypes
import logging
import os
import sys
import threading
import time

import pyperclip
from PySide6.QtCore import Qt, QTimer, QVariantAnimation, QSize, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout,
                               QHBoxLayout, QLabel, QPushButton, QStackedWidget,
                               QProgressBar, QPlainTextEdit, QProgressDialog,
                               QFileDialog, QScrollArea, QFrame, QGraphicsOpacityEffect,
                               QMessageBox)

import theme
import logging_setup
from config import load_config, save_config, resolve_path, DEFAULTS, BASE_DIR
from i18n import tr, load_language, available
from audio_engine import (AudioEngine, MicMonitor, ModelLoader, FileTranscriber,
                          get_cached_model, set_model_cache_size)
from punctuation import PunctLoader, is_punct_dir
from text_pipeline import TextPipeline, Replacements
from text_output import TextOutput, press_combo
from hotkeys import HotkeyManager, normalize_combo, pretty
from voice_commands import CommandProcessor, run_console, run_launch, expand_template
from tray import TrayIcon
from autostart import set_autostart, is_autostart_enabled
from settings_page import SettingsPage

if os.name == "nt":
    import winsound

SERVER_NAME = "voice-input-single-instance"
log = logging.getLogger("voiceinput")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.config = load_config()
        load_language(self.config.get("language", "ru"))
        self._repair_config()
        set_model_cache_size(self.config.get("model_cache_size", 2))

        self.setWindowTitle(tr("app.title"))
        self.resize(560, 800)
        self.setMinimumSize(520, 640)
        self.setWindowIcon(theme.icon("fa5s.microphone", theme.ACCENT))

        self.output = TextOutput(self.config.get("output_mode", "typing"))
        self.engine = AudioEngine(parent=self)
        self.monitor = MicMonitor(parent=self)
        self.pipeline = TextPipeline(parent=self)
        self.tray = None
        self.rec_state = "idle"
        self._model_path = None
        self._model_raw = self.config["model_path"]
        self._pending_model = None
        self._loader = None
        self._progress = None
        self._punct = None
        self._punct_loader = None
        self._transcriber = None
        self._file_progress = None
        self._file_acc = []
        self._force_quit = False
        self._tray_hint_shown = False
        self._shutdown_done = False
        self._settings_open = False
        self._server = None
        self._cmd_processor = CommandProcessor(self.config.get("voice_commands", []))
        self._stats = {"words": 0, "secs": 0.0, "t0": None}

        self._build_ui()
        self._init_pulse()

        self.hotkeys = HotkeyManager(self.config, parent=self)
        self.hotkeys.record_triggered.connect(self.toggle_state)
        self.hotkeys.pause_triggered.connect(self._pause_hotkey)
        self.hotkeys.hold_pressed.connect(self._hold_pressed)
        self.hotkeys.hold_released.connect(self._hold_released)
        self.resume_hotkey()

        self.tray = TrayIcon(theme.icon("fa5s.microphone", theme.MUTED), parent=self)
        self.tray.show_requested.connect(self.show_from_tray)
        self.tray.quit_requested.connect(self.quit_app)
        self.tray.toggle_requested.connect(self.toggle_state)

        self.engine.partial.connect(self._on_partial)
        self.engine.final.connect(self._on_final)
        self.engine.error.connect(lambda m: self.banner(m, "error"))
        self.engine.level.connect(self._on_level)
        self.pipeline.ready.connect(self._pipeline_ready)
        self.pipeline.error.connect(lambda m: self.banner(tr("banner.pipeline_fail", err=m),
                                                         "error"))

        self._stats_timer = QTimer(self)
        self._stats_timer.setInterval(1000)
        self._stats_timer.timeout.connect(self._update_stats_label)
        self._stats_timer.start()

        self._apply_pipeline()
        self._load_punct()
        self._update_state_ui()
        self._load_model(resolve_path(self.config["model_path"]),
                         self.config["model_path"], modal=False)

    def _repair_config(self):
        changed = False
        if self.config.get("language") not in {c for c, _ in available()}:
            self.config["language"] = "ru"
            changed = True
        combo = normalize_combo(self.config.get("hotkey", ""))
        if combo != self.config.get("hotkey"):
            self.config["hotkey"] = combo or DEFAULTS["hotkey"]
            changed = True
        pause = normalize_combo(self.config.get("hotkey_pause", ""))
        if pause != self.config.get("hotkey_pause"):
            self.config["hotkey_pause"] = pause or DEFAULTS["hotkey_pause"]
            changed = True
        if self.config["hotkey_pause"] == self.config["hotkey"]:
            self.config["hotkey_pause"] = DEFAULTS["hotkey_pause"]
            changed = True
        if self.config.get("record_mode") not in ("toggle", "hold"):
            self.config["record_mode"] = "toggle"
            changed = True
        idx = self.config.get("device_index")
        if idx is not None:
            try:
                if idx not in {d["index"] for d in AudioEngine.list_input_devices()}:
                    self.config["device_index"] = None
                    changed = True
            except Exception:
                pass
        real = is_autostart_enabled()
        if self.config.get("autostart") != real:
            self.config["autostart"] = real
            changed = True
        if changed:
            save_config(self.config)

    # ---------- UI ----------
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel(tr("app.title"))
        title.setStyleSheet("font-size:18px;font-weight:bold;")
        header.addWidget(title)
        header.addStretch(1)
        self.nav_button = QPushButton()
        self.nav_button.setProperty("compact", True)
        self.nav_button.setFixedSize(40, 40)
        self.nav_button.setIcon(theme.icon("fa5s.cog", theme.ACCENT))
        self.nav_button.setIconSize(QSize(18, 18))
        self.nav_button.setToolTip(tr("btn.settings"))
        self.nav_button.clicked.connect(self._navigate)
        header.addWidget(self.nav_button)
        root.addLayout(header)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        self.stack.addWidget(self._build_home())

        self.settings = SettingsPage(self)
        self.settings.apply_requested.connect(self.apply_settings)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self.settings)
        self.stack.addWidget(scroll)

        self.banner_label = QLabel()
        self.banner_label.setWordWrap(True)
        self.banner_label.hide()
        root.addWidget(self.banner_label)
        self._banner_timer = QTimer(self)
        self._banner_timer.setSingleShot(True)
        self._banner_timer.timeout.connect(self.banner_label.hide)

    def _build_home(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setSpacing(12)

        self.stats_label = QLabel("")
        self.stats_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.stats_label.setStyleSheet(f"color:{theme.MUTED};font-size:11px;")
        self.stats_label.hide()
        v.addWidget(self.stats_label)

        self.last_phrase = QLabel(tr("home.loading"))
        self.last_phrase.setWordWrap(True)
        self.last_phrase.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.last_phrase.setMinimumHeight(84)
        self.last_phrase.setStyleSheet("font-size:20px;font-weight:bold;")
        v.addWidget(self.last_phrase)

        self.level_bar = QProgressBar()
        self.level_bar.setRange(0, 100)
        self.level_bar.setTextVisible(False)
        self.level_bar.setFixedHeight(8)
        v.addWidget(self.level_bar)

        v.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.mic_button = QPushButton()
        self.mic_button.setObjectName("micButton")
        self.mic_button.setFixedSize(140, 140)
        self.mic_button.setIconSize(QSize(56, 56))
        self.mic_button.clicked.connect(self.toggle_state)
        row.addWidget(self.mic_button)
        row.addStretch(1)
        v.addLayout(row)

        self.pause_button = QPushButton(tr("btn.pause"))
        self.pause_button.setProperty("accent", True)
        self.pause_button.setFixedHeight(36)
        self.pause_button.clicked.connect(self._toggle_pause)
        self.pause_button.hide()
        v.addWidget(self.pause_button, alignment=Qt.AlignmentFlag.AlignHCenter)

        self.upload_button = QPushButton(theme.icon("fa5s.file-upload", theme.ACCENT),
                                         " " + tr("btn.upload"))
        self.upload_button.setProperty("ghost", True)
        self.upload_button.setFixedHeight(36)
        self.upload_button.clicked.connect(self._upload_audio)
        v.addWidget(self.upload_button, alignment=Qt.AlignmentFlag.AlignHCenter)
        v.addStretch(1)

        hrow = QHBoxLayout()
        lbl = QLabel(tr("home.history"))
        lbl.setProperty("muted", True)
        hrow.addWidget(lbl)
        hrow.addStretch(1)
        self.folder_btn = QPushButton(theme.icon("fa5s.folder-open", theme.ACCENT),
                                      " " + tr("btn.open_folder"))
        self.folder_btn.setProperty("compact", True)
        self.folder_btn.setFixedHeight(30)
        self.folder_btn.clicked.connect(self._open_output)
        self.folder_btn.hide()
        hrow.addWidget(self.folder_btn)
        copy_btn = QPushButton(tr("btn.copy"))
        copy_btn.setProperty("compact", True)
        copy_btn.setFixedHeight(30)
        copy_btn.clicked.connect(self._copy_history)
        clear_btn = QPushButton(tr("btn.clear"))
        clear_btn.setProperty("compact", True)
        clear_btn.setFixedHeight(30)
        clear_btn.clicked.connect(lambda: self.history.clear())
        hrow.addWidget(copy_btn)
        hrow.addWidget(clear_btn)
        v.addLayout(hrow)
        self.history = QPlainTextEdit()
        self.history.setReadOnly(True)
        self.history.setMaximumBlockCount(500)
        self.history.setFixedHeight(150)
        v.addWidget(self.history)
        return page

    def _init_pulse(self):
        self._pulse_effect = QGraphicsOpacityEffect(self.mic_button)
        self._pulse_effect.setOpacity(1.0)
        self.mic_button.setGraphicsEffect(self._pulse_effect)
        self._pulse = QVariantAnimation(self)
        self._pulse.setDuration(1200)
        self._pulse.setLoopCount(-1)
        self._pulse.setKeyValueAt(0.0, 1.0)
        self._pulse.setKeyValueAt(0.5, 0.6)
        self._pulse.setKeyValueAt(1.0, 1.0)
        self._pulse.valueChanged.connect(self._pulse_effect.setOpacity)

    def _open_output(self):
        self.output.output_dir.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.output.output_dir)))

    def _confirm_settings_leave(self):
        if self.stack.currentIndex() != 1 or not self.settings.is_dirty():
            return True
        box = QMessageBox(self)
        box.setWindowTitle(tr("dlg.unsaved_title"))
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(tr("dlg.unsaved_text"))
        box.setInformativeText(tr("dlg.unsaved_info"))
        b_save = box.addButton(tr("btn.save_apply"), QMessageBox.ButtonRole.AcceptRole)
        b_disc = box.addButton(tr("btn.discard"), QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(tr("btn.cancel"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is b_save:
            return self.settings.try_apply()
        if clicked is b_disc:
            self.settings.reload_from_config()
            return True
        return False

    def _enter_settings(self):
        if self.rec_state != "idle":
            self._stop_listening()
        self._settings_open = True
        self.suspend_hotkey()
        self.settings.reload_from_config()
        self.stack.setCurrentIndex(1)
        self.nav_button.setIcon(theme.icon("fa5s.arrow-left", theme.ACCENT))
        self.nav_button.setToolTip(tr("btn.back"))

    def _leave_settings(self):
        self.settings.on_leave()
        self._settings_open = False
        self.stack.setCurrentIndex(0)
        self.nav_button.setIcon(theme.icon("fa5s.cog", theme.ACCENT))
        self.nav_button.setToolTip(tr("btn.settings"))
        self.resume_hotkey()

    def _navigate(self):
        if self.stack.currentIndex() == 0:
            self._enter_settings()
        else:
            if self._confirm_settings_leave():
                self._leave_settings()

    def banner(self, text, kind="info"):
        self.banner_label.setText(text)
        self.banner_label.setStyleSheet(theme.BANNER_STYLE.get(kind,
                                                               theme.BANNER_STYLE["info"]))
        self.banner_label.show()
        self._banner_timer.start(5000)

    # ---------- модель ----------
    def _load_model(self, path, raw, modal):
        self._pending_model = (path, raw)
        if self._loader is not None and self._loader.isRunning():
            self.banner(tr("banner.model_loading_wait"))
            return
        self._begin_load(path, modal)

    def _begin_load(self, path, modal):
        cached = get_cached_model(path)
        if cached is not None:
            self._model_loaded(cached, path)
            return
        log.info("Loading ASR model: %s", path)
        self._loader = ModelLoader(path, parent=self)
        self._loader.loaded.connect(self._model_loaded)
        self._loader.failed.connect(self._model_failed)
        self.mic_button.setEnabled(False)
        if modal:
            self._progress = QProgressDialog(tr("home.loading"), "", 0, 0, self)
            self._progress.setWindowTitle(tr("app.title"))
            self._progress.setCancelButton(None)
            self._progress.setWindowModality(Qt.WindowModality.ApplicationModal)
            self._progress.setMinimumDuration(0)
            self._progress.show()
        else:
            self.last_phrase.setText(tr("home.loading"))
        self._loader.start()

    def _close_progress(self):
        if self._progress is not None:
            self._progress.close()
            self._progress.deleteLater()
            self._progress = None

    def _model_loaded(self, model, path):
        self._close_progress()
        pending = self._pending_model
        if pending and pending[0] != path:
            self._begin_load(pending[0], modal=False)
            return
        was_running = self.engine.running
        if was_running:
            self.engine.stop()
        self.engine.set_model(model)
        self._model_path = path
        raw = pending[1] if pending else self.config["model_path"]
        self._model_raw = raw
        self.config["model_path"] = raw
        save_config(self.config)
        self.mic_button.setEnabled(True)
        if was_running:
            self.engine.start(self.config.get("device_index"))
        if self.rec_state == "idle":
            self.last_phrase.setText(tr("home.ready"))
        self.settings.refresh_cache_status()
        log.info("ASR model loaded: %s", path)
        self.banner(tr("banner.model_loaded"))

    def _model_failed(self, err):
        self._close_progress()
        log.error("ASR model failed: %s", err)
        self.config["model_path"] = self._model_raw
        save_config(self.config)
        self.settings.reload_from_config()
        self.banner(tr("banner.model_failed", err=err), "error")
        if self.engine.model is None:
            self.mic_button.setEnabled(False)
            self.last_phrase.setText(tr("home.model_missing"))
        else:
            self.mic_button.setEnabled(True)

    # ---------- пунктуация / пайплайн ----------
    def _apply_pipeline(self):
        repl = None
        p = self.config.get("replacements_path", "").strip()
        if p:
            try:
                repl = Replacements.load(resolve_path(p))
                self.settings.set_repl_status(len(repl))
            except Exception as exc:
                log.exception("Replacements load failed")
                self.settings.set_repl_status(-1)
                self.banner(tr("banner.repl_fail", err=exc), "error")
        else:
            self.settings.set_repl_status(0)
        self.pipeline.configure(repl=repl,
                                numbers=bool(self.config.get("numbers_enabled")),
                                math=bool(self.config.get("math_enabled")),
                                punct=self._punct,
                                commands=bool(self.config.get("commands_enabled")),
                                proc=self._cmd_processor)

    def _load_punct(self):
        if not self.config.get("punct_enabled"):
            self._punct = None
            self.settings.set_punct_status("off")
            self._apply_pipeline()
            return
        path = resolve_path(self.config.get("punct_model_path", ""))
        if not is_punct_dir(path):
            self._punct = None
            self.settings.set_punct_status("fail", tr("err.punct_dir"))
            self._apply_pipeline()
            return
        if self._punct_loader is not None and self._punct_loader.isRunning():
            return
        self.settings.set_punct_status("loading")
        self._punct_loader = PunctLoader(path, self.config.get("punct_backend", "auto"),
                                         parent=self)
        self._punct_loader.loaded.connect(self._punct_loaded)
        self._punct_loader.failed.connect(self._punct_failed)
        self._punct_loader.start()

    def _punct_loaded(self, obj):
        self._punct = obj
        self.settings.set_punct_status("ok")
        self.banner(tr("banner.punct_loaded"))
        self._apply_pipeline()

    def _punct_failed(self, err):
        self._punct = None
        self.settings.set_punct_status("fail", err)
        self.banner(tr("banner.punct_fail", err=err), "error")
        self._apply_pipeline()

    # ---------- распознавание ----------
    def _on_partial(self, text):
        if self.config.get("partial_updates", True) and self.rec_state == "listening" and text:
            self.last_phrase.setText(text)

    def _on_final(self, text):
        self.last_phrase.setText(text)
        self.history.appendPlainText(text)
        self.pipeline.submit(text, "live")

    def _pipeline_ready(self, segs, origin):
        for kind, payload in segs:
            if kind == "action":
                try:
                    self._run_voice_action(payload)
                except Exception as exc:
                    log.exception("Voice action failed")
                    self.banner(tr("banner.action_fail", err=exc), "error")
                continue
            if origin == "file":
                if self.output.mode == "file":
                    self._safe_send(payload)
                else:
                    self._file_acc.append(payload)
            else:
                self._safe_send(payload)
                self._stats["words"] += len(payload.split())
        self._update_stats_label()

    def _safe_send(self, text):
        try:
            self.output.send(text)
        except Exception as exc:
            log.exception("Output failed")
            self.banner(tr("banner.output_fail", err=exc), "error")

    def _run_voice_action(self, cmd):
        action = cmd["action"]
        if action == "insert":
            self.output.send_raw(expand_template(cmd["value"]))
        elif action == "newline":
            self.output.send_raw("\n")
        elif action == "erase":
            try:
                n = int(cmd["value"])
            except (TypeError, ValueError):
                n = 1
            erased = self.output.erase_words(n)
            if erased == -1:
                self.banner(tr("banner.erase_unavailable"), "error")
            elif erased == 0:
                self.banner(tr("banner.erase_empty"))
        elif action == "hotkey":
            press_combo(cmd["value"])
            log.info("Voice hotkey: %s", cmd["value"])
        elif action == "launch":
            if not self.config.get("allow_launch"):
                self.banner(tr("banner.launch_disabled"), "error")
                return
            run_launch(expand_template(cmd["value"]))
        elif action == "pause":
            if self.rec_state == "listening":
                self._toggle_pause()
        elif action == "stop":
            if self.rec_state != "idle":
                self._stop_listening()
        elif action == "console":
            if not self.config.get("allow_console"):
                self.banner(tr("banner.console_disabled"), "error")
                return
            run_console(expand_template(cmd["value"]))

    def _on_level(self, peak):
        self.level_bar.setValue(min(100, int(peak * 100)))

    # ---------- статистика ----------
    def _stats_tick_start(self):
        self._stats["t0"] = time.monotonic()

    def _stats_tick_stop(self):
        if self._stats["t0"] is not None:
            self._stats["secs"] += time.monotonic() - self._stats["t0"]
            self._stats["t0"] = None

    def _update_stats_label(self):
        if not self.config.get("stats_enabled"):
            self.stats_label.hide()
            return
        s = self._stats
        secs = s["secs"] + (time.monotonic() - s["t0"] if s["t0"] else 0)
        if s["words"] == 0 and secs < 1:
            self.stats_label.hide()
            return
        wpm = int(s["words"] / (secs / 60)) if secs > 5 else 0
        self.stats_label.setText(tr("stats.label", words=s["words"],
                                    time=f"{int(secs // 60)}:{int(secs % 60):02d}",
                                    wpm=wpm))
        self.stats_label.show()

    # ---------- состояния записи ----------
    def toggle_state(self):
        if self._settings_open:
            self.banner(tr("banner.settings_locked"))
            return
        if self.rec_state == "idle":
            self._start_listening()
        elif self.rec_state == "listening":
            self._stop_listening()
        else:
            self._resume_listening()

    def resume_hotkey(self):
        if self._settings_open:
            return
        try:
            self.hotkeys.start()
        except Exception as exc:
            self.banner(tr("banner.hotkeys_inactive", err=exc), "error")

    def _pause_hotkey(self):
        if self.config.get("record_mode") == "hold":
            if self.rec_state != "idle":
                self._stop_listening()
        else:
            if self.rec_state != "idle":
                self._toggle_pause()

    def _hold_pressed(self):
        if self.rec_state == "idle":
            self._start_listening()
        elif self.rec_state == "paused":
            self._resume_listening()

    def _hold_released(self):
        if self.rec_state == "listening":
            self.engine.pause()
            self._stats_tick_stop()
            self.rec_state = "paused"
            self._update_state_ui()

    def _start_listening(self):
        if self.engine.model is None:
            self.banner(tr("banner.model_not_loaded"), "error")
            return
        if self.monitor.active:
            self.monitor.stop()
            self.settings.sync_monitor()
        if not self.engine.start(self.config.get("device_index")):
            return
        self.output.start_session()
        self._stats = {"words": 0, "secs": 0.0, "t0": None}
        self._stats_tick_start()
        self.rec_state = "listening"
        self._update_state_ui()
        self._beep(880)
        log.info("Session started")

    def _stop_listening(self):
        self.engine.stop()
        self._stats_tick_stop()
        self.rec_state = "idle"
        self._update_state_ui()
        self._beep(440)
        log.info("Session stopped: %d words", self._stats["words"])

    def _toggle_pause(self):
        if self.rec_state == "listening":
            self.engine.pause()
            self._stats_tick_stop()
            self.rec_state = "paused"
            self._update_state_ui()
        elif self.rec_state == "paused":
            self._resume_listening()

    def _resume_listening(self):
        self.engine.resume()
        self._stats_tick_start()
        self.rec_state = "listening"
        self._update_state_ui()

    def _update_state_ui(self):
        s = self.rec_state
        self.mic_button.setStyleSheet(theme.MIC_STYLE[s])
        icon_name, color, tip = {
            "idle": ("fa5s.microphone", theme.TEXT, tr("tip.start")),
            "listening": ("fa5s.stop", theme.BG, tr("tip.stop")),
            "paused": ("fa5s.play", theme.TEXT, tr("tip.resume")),
        }[s]
        self.mic_button.setIcon(theme.icon(icon_name, color))
        self.mic_button.setToolTip(f"{tip} — {pretty(self.config['hotkey'])}")
        self.pause_button.setVisible(s != "idle")
        self.pause_button.setText(tr("btn.pause") if s == "listening" else tr("btn.resume"))
        self.upload_button.setVisible(s == "idle")
        self.folder_btn.setVisible(self.output.mode == "file")
        if s == "listening":
            self._pulse.start()
        else:
            self._pulse.stop()
            self._pulse_effect.setOpacity(1.0)
        if s == "idle":
            self.level_bar.setValue(0)
        self._update_stats_label()
        if self.tray:
            self.tray.set_icon(theme.icon("fa5s.microphone",
                                          theme.ACCENT if s != "idle" else theme.MUTED))
            self.tray.set_tooltip(tr("app.title") + " — " + tr("tray.state_" + s))

    def _beep(self, freq):
        if self.config.get("sound_enabled") and os.name == "nt":
            threading.Thread(target=winsound.Beep, args=(freq, 120), daemon=True).start()

    def _copy_history(self):
        text = self.history.toPlainText().strip()
        if text:
            try:
                pyperclip.copy(text)
                self.banner(tr("banner.copied"))
            except Exception as exc:
                self.banner(tr("banner.clipboard_fail", err=exc), "error")

    # ---------- файл ----------
    def _upload_audio(self):
        if self.engine.model is None:
            self.banner(tr("banner.model_not_loaded"), "error")
            return
        if self.engine.running:
            self.banner(tr("banner.recording_stop_first"), "error")
            return
        path, _ = QFileDialog.getOpenFileName(self, tr("btn.upload"), "",
                                              tr("cmd.audio_filter") + ";;" +
                                              tr("cmd.all_files"))
        if not path:
            return
        self._file_acc = []
        self.output.start_session()
        self._transcriber = FileTranscriber(self.engine.model, path, parent=self)
        self._transcriber.text.connect(self._on_file_text)
        self._transcriber.failed.connect(lambda m: self.banner(m, "error"))
        self._transcriber.progress.connect(self._on_file_progress)
        self._transcriber.finished.connect(self._file_done)
        self._file_progress = QProgressDialog(tr("file.progress"), tr("btn.cancel"),
                                              0, 100, self)
        self._file_progress.setWindowTitle(tr("app.title"))
        self._file_progress.setWindowModality(Qt.WindowModality.ApplicationModal)
        self._file_progress.setMinimumDuration(0)
        self._file_progress.canceled.connect(self._transcriber.cancel)
        self._file_progress.show()
        self._transcriber.start()

    def _on_file_progress(self, v):
        if self._file_progress is not None:
            self._file_progress.setValue(v)

    def _on_file_text(self, text):
        self.last_phrase.setText(text)
        self.history.appendPlainText(text)
        self.pipeline.submit(text, "file")

    def _file_done(self):
        if self._file_progress is not None:
            self._file_progress.close()
            self._file_progress.deleteLater()
            self._file_progress = None
        if self._file_acc:
            try:
                pyperclip.copy("\n".join(self._file_acc))
                self.banner(tr("banner.file_done_clip"))
            except Exception:
                self.banner(tr("banner.file_done_history"))
        elif self.output.mode == "file":
            self.banner(tr("banner.file_done_file"))

    # ---------- настройки ----------
    def apply_settings(self, new):
        old = dict(self.config)
        self.config.update(new)
        save_config(self.config)
        log.info("Settings applied")
        self.output.set_mode(new["output_mode"])
        set_model_cache_size(new.get("model_cache_size", 2))

        if any(new[k] != old[k] for k in ("hotkey", "hotkey_pause", "record_mode")):
            try:
                self.hotkeys.configure(new["hotkey"], new["hotkey_pause"],
                                       new["record_mode"])
                self.hotkeys.start()
            except Exception as exc:
                for k in ("hotkey", "hotkey_pause", "record_mode"):
                    self.config[k] = old[k]
                save_config(self.config)
                self.hotkeys.configure(old["hotkey"], old["hotkey_pause"],
                                       old["record_mode"])
                self.resume_hotkey()
                self.settings.reload_from_config()
                self.banner(tr("banner.hotkey_fail", err=exc), "error")
                return

        self._cmd_processor = CommandProcessor(self.config.get("voice_commands", []))

        if new["autostart"] != old["autostart"]:
            ok, err = set_autostart(new["autostart"])
            if not ok:
                self.banner(tr("banner.autostart_fail", err=err), "error")
                self.config["autostart"] = is_autostart_enabled()
                save_config(self.config)
                self.settings.reload_from_config()

        if new["device_index"] != old["device_index"] and self.engine.running:
            self._stop_listening()
            self.banner(tr("banner.mic_changed"))

        if any(new[k] != old.get(k) for k in ("punct_enabled", "punct_model_path",
                                              "punct_backend")):
            self._load_punct()
        self._apply_pipeline()

        new_path = resolve_path(new["model_path"])
        if new_path != self._model_path:
            self._load_model(new_path, new["model_path"], modal=True)
        else:
            self.banner(tr("banner.settings_applied"))
        self.settings.refresh_cache_status()
        self._update_state_ui()

        if new["language"] != old["language"]:
            self._ask_restart_language()

    def _ask_restart_language(self):
        box = QMessageBox(self)
        box.setWindowTitle(tr("dlg.lang_title"))
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(tr("dlg.lang_text"))
        b_now = box.addButton(tr("btn.restart_now"), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(tr("btn.later"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is b_now:
            self.restart_app()
        else:
            self.banner(tr("banner.lang_restart"))

    def restart_app(self):
        log.info("Restarting application")
        if self._server is not None:
            self._server.close()
            QLocalServer.removeServer(SERVER_NAME)
        self._shutdown()
        if getattr(sys, "frozen", False):
            os.execl(sys.executable, sys.executable, *sys.argv[1:])
        else:
            os.execl(sys.executable, sys.executable, *sys.argv)

    def suspend_hotkey(self):
        self.hotkeys.stop()

    # ---------- трей / выход ----------
    def show_from_tray(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event):
        if not self._confirm_settings_leave():
            event.ignore()
            return
        if self.stack.currentIndex() == 1:
            self._leave_settings()
        if self._force_quit or not self.config.get("minimize_to_tray", True):
            event.accept()
            self.quit_app()
            return
        event.ignore()
        self.hide()
        self.tray.show()
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            self.tray.notify(tr("app.title"), tr("tray.minimized_msg"))

    def quit_app(self):
        self._force_quit = True
        self._shutdown()
        os._exit(0)

    def _shutdown(self):
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self.rec_state = "idle"
        self.engine.stop()
        self.monitor.stop()
        self.hotkeys.stop()
        self.output.end_session()
        self.tray.hide()
        if self._transcriber is not None and self._transcriber.isRunning():
            self._transcriber.cancel()
            self._transcriber.wait(3000)
        log.info("Shutdown complete")


def main():
    log = logging_setup.setup()
    log.info("=== Voice Input starting ===")
    if os.name == "nt":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("VoiceInput.App")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName("Voice Input")
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(theme.QSS)

    probe = QLocalSocket()
    probe.connectToServer(SERVER_NAME)
    if probe.waitForConnected(150):
        probe.write(b"show")
        probe.flush()
        probe.waitForBytesWritten(150)
        return 0
    QLocalServer.removeServer(SERVER_NAME)
    server = QLocalServer()
    server.listen(SERVER_NAME)

    win = MainWindow()
    win._server = server

    def on_connect():
        conn = server.nextPendingConnection()
        if conn is not None:
            conn.readAll()
            conn.disconnectFromServer()
        win.show_from_tray()

    server.newConnection.connect(on_connect)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())