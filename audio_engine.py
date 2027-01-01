import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from array import array
from collections import OrderedDict

import sounddevice as sd
from vosk import Model, KaldiRecognizer, SetLogLevel
from PySide6.QtCore import QObject, Signal, QThread

SetLogLevel(-1)  # убираем LOG-спам Vosk в консоль (поставьте 0 для отладки)

_MODEL_CACHE = OrderedDict()   # path -> Model, кеш из 2 последних моделей
_CACHE_LOCK = threading.Lock()
MAX_CACHED_MODELS = 2


def is_model_dir(path: str) -> bool:
    return bool(path) and os.path.isfile(os.path.join(path, "conf", "model.conf"))


def get_cached_model(path: str):
    with _CACHE_LOCK:
        m = _MODEL_CACHE.get(path)
        if m is not None:
            _MODEL_CACHE.move_to_end(path)
        return m


class ModelLoader(QThread):
    """Фоновая загрузка модели. UI не блокируется."""
    loaded = Signal(object, str)
    failed = Signal(str)

    def __init__(self, path, parent=None):
        super().__init__(parent)
        self.path = path

    def run(self):
        try:
            model = get_cached_model(self.path)
            if model is None:
                model = Model(self.path)
                with _CACHE_LOCK:
                    _MODEL_CACHE[self.path] = model
                    _MODEL_CACHE.move_to_end(self.path)
                    while len(_MODEL_CACHE) > MAX_CACHED_MODELS:
                        _MODEL_CACHE.popitem(last=False)
            self.loaded.emit(model, self.path)
        except Exception as exc:
            self.failed.emit(str(exc))


class AudioEngine(QObject):
    partial = Signal(str)
    final = Signal(str)
    error = Signal(str)
    level = Signal(float)

    def __init__(self, samplerate=16000, parent=None):
        super().__init__(parent)
        self.samplerate = samplerate
        self.model = None
        self._rec = None
        self._stream = None
        self._thread = None
        self._queue = queue.Queue(maxsize=200)
        self._running = False
        self._paused = False
        self._last_partial = ""

    @property
    def running(self):
        return self._running

    def set_model(self, model):
        self.model = model

    def _put(self, item):
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            try:
                self._queue.get_nowait()   # дропаем самый старый чанк
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(item)
            except queue.Full:
                pass

    def _callback(self, indata, frames, time_info, status):
        # минимум работы в audio-Callback
        if not self._running or self._paused:
            return
        self._put(bytes(indata))

    def _worker(self, rec, q, model):  # model держим ссылкой, чтобы не собрал GC
        while True:
            try:
                data = q.get(timeout=0.05)
            except queue.Empty:
                if not self._running:
                    break
                continue
            if data is None:  # маркер "пауза" — сбрасываем текущую фразу
                text = json.loads(rec.Result()).get("text", "").strip()
                if text:
                    self.final.emit(text)
                self._last_partial = ""
                continue
            samples = array("h", data)
            if samples:
                peak = max(abs(min(samples)), abs(max(samples))) / 32768.0
                self.level.emit(peak)
            if rec.AcceptWaveform(data):
                text = json.loads(rec.Result()).get("text", "").strip()
                self._last_partial = ""
                if text:
                    self.final.emit(text)
            else:
                p = json.loads(rec.PartialResult()).get("partial", "")
                if p and p != self._last_partial:   # не дёргаем UI без изменений
                    self._last_partial = p
                    self.partial.emit(p)
        # хвост фразы при остановке больше не теряется
        text = json.loads(rec.FinalResult()).get("text", "").strip()
        if text:
            self.final.emit(text)
        self.level.emit(0.0)

    def start(self, device=None) -> bool:
        if self._running:
            return True
        if self.model is None:
            self.error.emit("Модель не загружена")
            return False
        self._rec = KaldiRecognizer(self.model, self.samplerate)
        self._rec.SetWords(False)
        self._queue = queue.Queue(maxsize=200)
        self._last_partial = ""
        self._paused = False
        self._running = True
        try:
            self._stream = sd.RawInputStream(
                samplerate=self.samplerate,
                blocksize=1600,          # 100 мс вместо 500 мс —partial в 5 раз живее
                device=device,
                dtype="int16",
                channels=1,
                latency="low",
                callback=self._callback,
            )
            self._stream.start()
        except Exception as exc:
            self._running = False
            self._stream = None
            self.error.emit(f"Не удалось открыть микрофон: {exc}")
            return False
        self._thread = threading.Thread(
            target=self._worker, args=(self._rec, self._queue, self.model), daemon=True
        )
        self._thread.start()
        return True

    def pause(self):
        if self._running and not self._paused:
            self._paused = True
            self._put(None)   # флашим недосказанную фразу

    def resume(self):
        self._paused = False

    def stop(self):
        # НЕ блокируем UI: воркер сам дочитает очередь и завершится
        if not self._running:
            return
        self._running = False
        self._paused = False
        if self._stream:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        self._thread = None
        self._rec = None

    @staticmethod
    def list_input_devices():
        devices = []
        for idx, dev in enumerate(sd.query_devices()):
            if dev.get("max_input_channels", 0) > 0:
                devices.append({"index": idx, "name": dev["name"]})
        return devices


class MicMonitor(QObject):
    """Живое прослушивание микрофона (как в Discord). Наушники обязательны!"""
    level = Signal(float)
    error = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._stream = None
        self._last_emit = 0.0

    @property
    def active(self):
        return self._stream is not None

    def _callback(self, indata, outdata, frames, time_info, status):
        try:
            data = bytes(indata)  # CFFI-буфер -> bytes, один раз
            outdata[:] = data
            now = time.monotonic()
            if now - self._last_emit >= 0.05:
                self._last_emit = now
                s = array("h", data)
                if s:
                    self.level.emit(max(abs(min(s)), abs(max(s))) / 32768.0)
        except Exception:
            pass  # из audio-callback нельзя бросать исключения — CFFI покажет диалог

    def start(self, device=None) -> bool:
        if self._stream:
            return True
        try:
            rate0 = int(sd.query_devices(device, "input")["default_samplerate"])
        except Exception:
            rate0 = 48000
        last = None
        for rate in dict.fromkeys([rate0, 48000, 44100, 32000, 16000]):
            stream = None
            try:
                stream = sd.RawStream(
                    samplerate=rate, blocksize=256, device=(device, None),
                    dtype="int16", channels=1, latency="low", callback=self._callback,
                )
                stream.start()
                self._stream = stream
                self._last_emit = 0.0
                return True
            except Exception as exc:
                last = exc
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
        self.error.emit(f"Не удалось включить мониторинг: {last}")
        return False

    def stop(self):
        if self._stream:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
            self.level.emit(0.0)


class MicTest(QThread):
    """Запись -> воспроизведение с сигналами фаз для секундомера в UI."""
    phase = Signal(str)
    done = Signal(bool, str)

    def __init__(self, device=None, duration=3.0, parent=None):
        super().__init__(parent)
        self.device = device
        self.duration = duration

    def run(self):
        try:
            self.phase.emit("rec")
            data = sd.rec(int(self.duration * 16000), samplerate=16000,
                          device=self.device, channels=1, dtype="int16")
            sd.wait()
            self.phase.emit("play")
            sd.play(data, samplerate=16000)
            sd.wait()
            self.done.emit(True, "")
        except Exception as exc:
            self.done.emit(False, str(exc))


class FileTranscriber(QThread):
    text = Signal(str)
    progress = Signal(int)
    failed = Signal(str)

    def __init__(self, model, path, parent=None):
        super().__init__(parent)
        self.model = model
        self.path = path
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        tmp = None
        try:
            try:
                wf = wave.open(self.path, "rb")
                ok = (wf.getnchannels() == 1 and wf.getsampwidth() == 2
                      and wf.getframerate() == 16000)
                if not ok:
                    wf.close()
                    raise ValueError("format")
            except Exception:
                ffmpeg = shutil.which("ffmpeg")
                if not ffmpeg:
                    self.failed.emit("Нужен WAV 16 кГц/моно/16 бит, либо ffmpeg в PATH "
                                     "для конвертации mp3/flac/ogg.")
                    return
                fd, tmp = tempfile.mkstemp(suffix=".wav")
                os.close(fd)
                flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
                proc = subprocess.run(
                    [ffmpeg, "-y", "-i", self.path, "-ac", "1", "-ar", "16000",
                     "-sample_fmt", "s16", tmp],
                    capture_output=True, creationflags=flags,
                )
                if proc.returncode != 0:
                    self.failed.emit("ffmpeg не смог сконвертировать файл.")
                    return
                wf = wave.open(tmp, "rb")
            with wf:
                total = max(wf.getnframes(), 1)
                rec = KaldiRecognizer(self.model, 16000)
                done, last = 0, 0.0
                while not self._cancel.is_set():
                    data = wf.readframes(4000)
                    if not data:
                        break
                    done += 4000
                    if rec.AcceptWaveform(data):
                        t = json.loads(rec.Result()).get("text", "").strip()
                        if t:
                            self.text.emit(t)
                    now = time.monotonic()
                    if now - last > 0.3:
                        last = now
                        self.progress.emit(min(99, int(done * 100 / total)))
                if not self._cancel.is_set():
                    t = json.loads(rec.FinalResult()).get("text", "").strip()
                    if t:
                        self.text.emit(t)
                self.progress.emit(100)
        except Exception as exc:
            self.failed.emit(f"Ошибка файла: {exc}")
        finally:
            if tmp:
                try:
                    os.remove(tmp)
                except OSError:
                    pass