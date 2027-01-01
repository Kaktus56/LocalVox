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
from collections import OrderedDict, deque

import sounddevice as sd
from vosk import Model, KaldiRecognizer, SetLogLevel
from PySide6.QtCore import QObject, Signal, QThread

from i18n import tr

SetLogLevel(-1)

_MODEL_CACHE = OrderedDict()
_CACHE_LOCK = threading.Lock()
MAX_CACHED_MODELS = 2

WAV_PEAK = 0.01        # порог "есть звук" (доля от максимума int16)
WAV_PREROLL = 5        # chunks до речи (~0.5 с при blocksize=1600)
WAV_HANGOVER = 8       # chunks после речи (~0.8 с)

def set_model_cache_size(n: int):
    global MAX_CACHED_MODELS
    MAX_CACHED_MODELS = max(1, min(4, int(n)))
    with _CACHE_LOCK:
        while len(_MODEL_CACHE) > MAX_CACHED_MODELS:
            _MODEL_CACHE.popitem(last=False)


def cached_models():
    with _CACHE_LOCK:
        return list(_MODEL_CACHE.keys())


def is_model_dir(path: str) -> bool:
    return bool(path) and os.path.isfile(os.path.join(path, "conf", "model.conf"))


def get_cached_model(path: str):
    with _CACHE_LOCK:
        m = _MODEL_CACHE.get(path)
        if m is not None:
            _MODEL_CACHE.move_to_end(path)
        return m


class ModelLoader(QThread):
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
    sleep_phrase = Signal(str)
    command_phrase = Signal(str)
    sleep_timeout = Signal()

    def __init__(self, samplerate=16000, parent=None):
        super().__init__(parent)
        self.samplerate = samplerate
        self.model = None
        self._stream = None
        self._thread = None
        self._queue = queue.Queue(maxsize=200)
        self._running = False
        self._paused = False
        self._last_partial = ""
        self._mode = "dictation"          # dictation | wake | commands
        self._grammar = None
        self._words = False
        self._wake_phrase = ""
        self._sleep_timeout = 0.0

    @property
    def running(self):
        return self._running

    @property
    def mode(self):
        return self._mode

    def set_model(self, model):
        self.model = model

    def _make_rec(self):
        if self._grammar:
            rec = KaldiRecognizer(self.model, self.samplerate,
                                  json.dumps(self._grammar, ensure_ascii=False))
        else:
            rec = KaldiRecognizer(self.model, self.samplerate)
        rec.SetWords(self._words)
        return rec

    def _put(self, item):
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(item)
            except queue.Full:
                pass

    def _callback(self, indata, frames, time_info, status):
        if not self._running or self._paused:
            return
        self._put(bytes(indata))

    def _dispatch(self, text, mode=None):
        if not text:
            return
        mode = mode or self._mode
        if mode == "dictation":
            self.final.emit(text)
        elif mode == "wake":
            self.sleep_phrase.emit(text)
        elif mode == "commands":
            self.command_phrase.emit(text)

    def _flush(self, rec, final=False, mode=None):
        try:
            raw = rec.FinalResult() if final else rec.Result()
            self._dispatch(json.loads(raw).get("text", "").strip(), mode)
        except Exception:
            pass
        self._last_partial = ""

    def _worker(self, q, wav_path):
        rec = self._make_rec()
        mode = self._mode
        wf = None
        if wav_path:
            try:
                wf = wave.open(wav_path, "wb")
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(self.samplerate)
            except Exception:
                wf = None
        preroll = deque(maxlen=WAV_PREROLL)
        hangover = 0
        last_voice = time.monotonic()
        idle_fired = False
        try:
            while True:
                try:
                    item = q.get(timeout=0.05)
                except queue.Empty:
                    if not self._running:
                        break
                    item = "tick"
                if item is None:
                    self._flush(rec, mode=mode)
                    continue
                if isinstance(item, tuple):
                    if item[0] == "mode":
                        self._flush(rec, mode=mode)  # хвост фразы — в СТАРЫЙ режим
                        mode = self._mode
                        rec = self._make_rec()
                        preroll.clear()
                        hangover = 0
                    last_voice = time.monotonic()
                    idle_fired = False
                    continue
                if item != "tick":
                    data = item
                    samples = array("h", data)
                    peak = (max(abs(min(samples)), abs(max(samples))) / 32768.0) \
                        if samples else 0.0
                    self.level.emit(peak)
                    if wf:
                        if peak >= WAV_PEAK:
                            while preroll:
                                wf.writeframes(preroll.popleft())
                            wf.writeframes(data)
                            hangover = WAV_HANGOVER
                        elif hangover > 0:
                            wf.writeframes(data)
                            hangover -= 1
                        else:
                            preroll.append(data)
                    if rec.AcceptWaveform(data):
                        text = json.loads(rec.Result()).get("text", "").strip()
                        if text:
                            last_voice = time.monotonic()
                            idle_fired = False
                        self._last_partial = ""
                        self._dispatch(text, mode)
                    else:
                        p = json.loads(rec.PartialResult()).get("partial", "")
                        if p:
                            last_voice = time.monotonic()
                            idle_fired = False
                            if mode == "dictation" and p != self._last_partial:
                                self._last_partial = p
                                self.partial.emit(p)
                if (mode == "dictation" and self._sleep_timeout > 0
                        and not self._paused and not idle_fired
                        and time.monotonic() - last_voice > self._sleep_timeout):
                    idle_fired = True
                    self.sleep_timeout.emit()
            self._flush(rec, final=True, mode=mode)
        finally:
            if wf:
                try:
                    wf.close()
                except Exception:
                    pass
            self.level.emit(0.0)

    def start(self, device=None, mode="dictation", grammar=None, wav_path=None,
              sleep_timeout=0.0, words=False) -> bool:
        if self._running:
            return True
        if self.model is None:
            self.error.emit(tr("err.model_not_loaded"))
            return False
        self._mode = mode
        self._grammar = grammar
        self._words = words
        self._sleep_timeout = float(sleep_timeout)
        self._queue = queue.Queue(maxsize=200)
        self._last_partial = ""
        self._paused = False
        self._running = True
        try:
            self._stream = sd.RawInputStream(
                samplerate=self.samplerate, blocksize=1600, device=device,
                dtype="int16", channels=1, latency="low", callback=self._callback,
            )
            self._stream.start()
        except Exception as exc:
            self._running = False
            self._stream = None
            self.error.emit(tr("err.mic_open", err=exc))
            return False
        self._thread = threading.Thread(target=self._worker,
                                        args=(self._queue, wav_path), daemon=True)
        self._thread.start()
        return True

    def set_mode(self, mode, grammar=None, words=False):
        if not self._running:
            return
        self._mode = mode
        self._grammar = grammar
        self._words = words
        self._put(("mode",))

    def set_sleep_timeout(self, seconds):
        self._sleep_timeout = float(seconds)

    def pause(self):
        if self._running and not self._paused:
            self._paused = True
            self._put(None)

    def resume(self):
        self._paused = False
        self._put(("idle",))

    def stop(self):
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

    @staticmethod
    def list_input_devices():
        devices = []
        for idx, dev in enumerate(sd.query_devices()):
            if dev.get("max_input_channels", 0) > 0:
                devices.append({"index": idx, "name": dev["name"]})
        return devices


class MicMonitor(QObject):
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
            data = bytes(indata)
            outdata[:] = data
            now = time.monotonic()
            if now - self._last_emit >= 0.05:
                self._last_emit = now
                s = array("h", data)
                if s:
                    self.level.emit(max(abs(min(s)), abs(max(s))) / 32768.0)
        except Exception:
            pass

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
        self.error.emit(f"Мониторинг: {last}")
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
    segment = Signal(str, float, float)   # text, start_sec, end_sec
    progress = Signal(int)
    failed = Signal(str)

    def __init__(self, model, path, parent=None):
        super().__init__(parent)
        self.model = model
        self.path = path
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def _emit_result(self, rec, raw, clock):
        obj = json.loads(raw)
        text = obj.get("text", "").strip()
        if not text:
            return
        words = obj.get("result") or []
        if words:
            start = float(words[0].get("start", clock))
            end = float(words[-1].get("end", start))
        else:
            start, end = clock, clock
        self.segment.emit(text, start, end)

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
                    self.failed.emit(tr("err.wav_format"))
                    return
                fd, tmp = tempfile.mkstemp(suffix=".wav")
                os.close(fd)
                flags = 0x08000000 if os.name == "nt" else 0
                proc = subprocess.run(
                    [ffmpeg, "-y", "-i", self.path, "-ac", "1", "-ar", "16000",
                     "-sample_fmt", "s16", tmp],
                    capture_output=True, creationflags=flags,
                )
                if proc.returncode != 0:
                    self.failed.emit("ffmpeg: convert failed")
                    return
                wf = wave.open(tmp, "rb")
            with wf:
                total = max(wf.getnframes(), 1)
                rec = KaldiRecognizer(self.model, 16000)
                rec.SetWords(True)
                done, last = 0, 0.0
                while not self._cancel.is_set():
                    data = wf.readframes(4000)
                    if not data:
                        break
                    clock = done / 16000.0
                    done += 4000
                    if rec.AcceptWaveform(data):
                        self._emit_result(rec, rec.Result(), clock)
                    now = time.monotonic()
                    if now - last > 0.3:
                        last = now
                        self.progress.emit(min(99, int(done * 100 / total)))
                if not self._cancel.is_set():
                    self._emit_result(rec, rec.FinalResult(), done / 16000.0)
                self.progress.emit(100)
        except Exception as exc:
            self.failed.emit(f"File error: {exc}")
        finally:
            if tmp:
                try:
                    os.remove(tmp)
                except OSError:
                    pass