
import json
import logging
import os

from PySide6.QtCore import QThread, Signal

log = logging.getLogger("voiceinput")


def is_punct_dir(path):
    return bool(path) and os.path.isfile(os.path.join(path, "config.json"))


def _read_labels(path):
    try:
        with open(os.path.join(path, "config.json"), encoding="utf-8") as f:
            raw = json.load(f).get("id2label") or {}
        return {int(k): str(v) for k, v in raw.items()}
    except Exception:
        return {}


def detect_backend(path):
    vals = " ".join(_read_labels(path).values()).upper()
    return "sbert" if ("LOWER_" in vals or "UPPER_" in vals) else "hf"


def _chunks(words, size=150):
    for i in range(0, len(words), size):
        yield words[i:i + size]


class _TransformersBase:
    """Общая загрузка: локальная папка, никаких обращений в интернет."""

    def __init__(self, path):
        import torch
        from transformers import AutoTokenizer, AutoModelForTokenClassification
        try:
            self._tok = AutoTokenizer.from_pretrained(path, local_files_only=True,
                                                      add_prefix_space=True)
        except TypeError:
            self._tok = AutoTokenizer.from_pretrained(path, local_files_only=True)
        self._model = AutoModelForTokenClassification.from_pretrained(
            path, local_files_only=True)
        self._model.eval()
        self._torch = torch
        self._labels = {int(k): str(v) for k, v in self._model.config.id2label.items()}

    def _word_labels(self, words):
        enc = self._tok(words, is_split_into_words=True, return_tensors="pt",
                        truncation=True, max_length=480)
        with self._torch.no_grad():
            preds = self._model(**enc).logits[0].argmax(-1).tolist()
        out, prev = [], None
        for wid, p in zip(enc.word_ids(0), preds):
            if wid is None or wid == prev:
                prev = wid
                continue
            prev = wid
            out.append(self._labels.get(p, "0"))
        while len(out) < len(words):
            out.append("0")
        return out


class _SbertBackend(_TransformersBase):
    """kontur-ai/sbert_punc_case_ru: 12 классов = регистр × знак.
    Метки: LOWER/UPPER/UPPER_TOTAL × O/PERIOD/COMMA/QUESTION."""
    _PUNCT = {"O": "", "PERIOD": ".", "COMMA": ",", "QUESTION": "?"}

    def __call__(self, text):
        words = text.split()
        if not words:
            return text
        out = []
        for chunk in _chunks(words):
            for w, lab in zip(chunk, self._word_labels(chunk)):
                case, punct = lab.rsplit("_", 1) if "_" in lab else ("LOWER", "O")
                if case == "UPPER_TOTAL":
                    w = w.upper()
                elif case == "UPPER":
                    w = w[:1].upper() + w[1:].lower()
                else:
                    w = w.lower()
                out.append(w + self._PUNCT.get(punct, ""))
        return " ".join(out)


class _HFBackend(_TransformersBase):
    """fullstop и совместимые: метки '0 . , ? : -', регистр не трогает."""

    def __call__(self, text):
        words = text.split()
        if not words:
            return text
        out, cap = [], True
        for chunk in _chunks(words):
            for w, lab in zip(chunk, self._word_labels(chunk)):
                if cap and w:
                    w = w[0].upper() + w[1:]
                    cap = False
                mark = lab if lab in (".", ",", "?", ":", "-") else ""
                out.append(w + mark)
                if mark in (".", "?"):
                    cap = True
        return " ".join(out)


class PunctLoader(QThread):
    loaded = Signal(object)
    failed = Signal(str)

    def __init__(self, path, backend, parent=None):
        super().__init__(parent)
        self.path = path
        self.backend = backend

    def run(self):
        try:
            b = self.backend
            if b == "auto":
                b = detect_backend(self.path)
            log.info("Loading punctuation model (%s): %s", b, self.path)
            obj = _SbertBackend(self.path) if b == "sbert" else _HFBackend(self.path)
            obj("проверка модели один два три")
            self.loaded.emit(obj)
        except ImportError:
            self.failed.emit("Нужны зависимости: pip install -r requirements-punct.txt")
        except Exception as exc:
            log.exception("Punct load failed")
            self.failed.emit(str(exc))