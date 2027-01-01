import csv
import json
import logging
import queue
import re
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from voice_commands import CommandProcessor

log = logging.getLogger("voiceinput")


class Replacements:
    def __init__(self, pairs):
        self.mapping = {}
        for a, b in pairs:
            a = " ".join(str(a).lower().split())
            if a:
                self.mapping[a] = str(b)
        keys = sorted(self.mapping, key=len, reverse=True)
        self._re = re.compile(r"\b(" + "|".join(map(re.escape, keys)) + r")\b",
                              re.IGNORECASE) if keys else None

    def __len__(self):
        return len(self.mapping)

    def apply(self, text):
        if not self._re:
            return text
        return self._re.sub(lambda m: self.mapping[m.group(0).lower()], text)

    @classmethod
    def load(cls, path):
        p = Path(path)
        pairs = []
        if p.suffix.lower() == ".csv":
            text = p.read_text(encoding="utf-8-sig")
            delim = ";" if text.count(";") >= text.count(",") else ","
            for row in csv.reader(text.splitlines(), delimiter=delim):
                if len(row) >= 2 and row[0].strip():
                    pairs.append((row[0], row[1]))
        else:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                pairs = list(data.items())
            elif isinstance(data, list):
                for it in data:
                    if isinstance(it, dict) and "from" in it:
                        pairs.append((it["from"], it.get("to", "")))
                    elif isinstance(it, (list, tuple)) and len(it) >= 2:
                        pairs.append((it[0], it[1]))
        return cls(pairs)


_UNITS = {"ноль": 0, "один": 1, "одна": 1, "одно": 1, "два": 2, "две": 2, "три": 3,
          "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9}
_TEENS = {"десять": 10, "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13,
          "четырнадцать": 14, "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17,
          "восемнадцать": 18, "девятнадцать": 19}
_TENS = {"двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50,
         "шестьдесят": 60, "семьдесят": 70, "восемьдесят": 80, "девяносто": 90}
_HUNDREDS = {"сто": 100, "двести": 200, "триста": 300, "четыреста": 400,
             "пятьсот": 500, "шестьсот": 600, "семьсот": 700, "восемьсот": 800,
             "девятьсот": 900}
_SCALES = {}
for _ws, _m in [(("тысяча", "тысячи", "тысяч", "тысячу"), 1000),
                (("миллион", "миллиона", "миллионов"), 10 ** 6),
                (("миллиард", "миллиарда", "миллиардов"), 10 ** 9)]:
    for _w in _ws:
        _SCALES[_w] = _m
_SIMPLE = {**_UNITS, **_TEENS, **_TENS, **_HUNDREDS}
NUM_WORDS = set(_SIMPLE) | set(_SCALES)

_MONTHS = {"января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
           "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11,
           "декабря": 12}
_ORD = {}
_STEMS = {1: "перв", 2: "втор", 4: "четвёрт", 5: "пят", 6: "шест", 7: "седьм",
          8: "восьм", 9: "девят", 10: "десят", 11: "одиннадцат", 12: "двенадцат",
          13: "тринадцат", 14: "четырнадцат", 15: "пятнадцат", 16: "шестнадцат",
          17: "семнадцат", 18: "восемнадцат", 19: "девятнадцат", 20: "двадцат",
          30: "тридцат"}
for _d, _s in _STEMS.items():
    for _e in ("ое", "ого", "ый", "ой"):
        _ORD[_s + _e] = _d
_ORD.update({"третье": 3, "третьего": 3, "третий": 3,
             "четвертое": 4, "четвертого": 4})


def _parse_number_run(words):
    """Грамматический разбор: одно число = сотни→десятки→единицы (по убыванию),
    масштабы (тысяча/миллион) умножают группу. Перечисления разделяются."""
    nums = []
    total = 0
    group = 0
    state = 0            # 0=начало, 1=сотни, 2=десятки, 3=число завершено
    last_scale = None

    def flush():
        nonlocal total, group, state, last_scale
        if state != 0 or total or group:
            nums.append(total + group)
        total = group = 0
        state = 0
        last_scale = None

    for w in words:
        if w in _SCALES:
            scale = _SCALES[w]
            g = group or 1
            if last_scale is not None and scale >= last_scale:
                flush()                      # «два миллиона три миллиона» — два числа
            total += g * scale
            group = 0
            state = 0
            last_scale = scale
            continue
        v = _SIMPLE[w]
        kind = 1 if v >= 100 else 2 if v >= 20 else 3
        ok = (state == 0
              or (state == 1 and kind in (2, 3))
              or (state == 2 and 1 <= v <= 9))
        if not ok:
            flush()                          # «один два» — перечисление, не сумма
        group += v
        state = kind
    flush()
    return nums


def _match_day(low, i):
    """Порядковый день, в т.ч. составной: «двадцать пятое» → 25."""
    w = low[i]
    d = _ORD.get(w)
    if d is not None and d <= 31:
        return d, 1
    if w in ("двадцать", "тридцать") and i + 1 < len(low):
        d = _ORD.get(low[i + 1])
        if d is not None and d < 10:
            day = (20 if w == "двадцать" else 30) + d
            if day <= 31:
                return day, 2
    return None, 0


def numbers_and_dates(text):
    words = text.split()
    low = [w.lower() for w in words]
    out, i, n = [], 0, len(words)
    while i < n:
        day, used = _match_day(low, i)
        if day and i + used < n and low[i + used] in _MONTHS:
            m = _MONTHS[low[i + used]]
            j = i + used + 1
            k = j
            while k < n and low[k] in NUM_WORDS:
                k += 1
            year = None
            if k > j:
                nums = _parse_number_run(low[j:k])
                if len(nums) == 1 and 1000 <= nums[0] <= 2999:
                    year, j = nums[0], k
            out.append(f"{day:02d}.{m:02d}" + (f".{year}" if year else ""))
            i = j
            continue
        if low[i] in NUM_WORDS:
            k = i
            while k < n and low[k] in NUM_WORDS:
                k += 1
            out.extend(str(v) for v in _parse_number_run(low[i:k]))
            i = k
            continue
        out.append(words[i])
        i += 1
    return " ".join(out)

_MATH = [("умножить на", "*"), ("разделить на", "/"), ("делить на", "/"),
         ("плюс", "+"), ("минус", "-"), ("равно", "="),
         ("процентов", "%"), ("процента", "%"), ("процент", "%")]
_MATH_RE = re.compile(r"\b(" + "|".join(re.escape(a) for a, _ in _MATH) + r")\b",
                      re.IGNORECASE)
_MATH_MAP = dict(_MATH)


def math_symbols(text):
    return _MATH_RE.sub(lambda m: " " + _MATH_MAP[m.group(0).lower()] + " ", text)


class TextPipeline(QObject):
    """Финальный текст обрабатывается в фоне: замены -> числа/даты -> знаки -> пунктуация.
    Порядок фраз сохраняется очередью. Команды выделяются ДО трансформаций."""
    ready = Signal(list, str)   # [(kind, payload)], origin: "live" | "file"
    error = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._q = queue.Queue()
        self._cfg = {"repl": None, "numbers": False, "math": False, "punct": None,
                     "commands": False, "proc": CommandProcessor([])}
        self._punct_failed = False
        threading.Thread(target=self._worker, daemon=True).start()

    def configure(self, repl, numbers, math, punct, commands, proc):
        self._cfg = {"repl": repl, "numbers": numbers, "math": math, "punct": punct,
                     "commands": commands, "proc": proc}
        self._punct_failed = False

    def submit(self, text, origin="live"):
        self._q.put((text, origin))

    def _transform(self, t, cfg):
        if cfg["repl"]:
            t = cfg["repl"].apply(t)
        if cfg["numbers"]:
            t = numbers_and_dates(t)
        if cfg["math"]:
            t = " ".join(math_symbols(t).split())
        p = cfg["punct"]
        if p and not self._punct_failed:
            try:
                t = p(t)
            except Exception as exc:
                self._punct_failed = True
                log.exception("Punctuation failed")
                self.error.emit(str(exc))
        return t

    def _worker(self):
        while True:
            text, origin = self._q.get()
            cfg = self._cfg
            segs = []
            try:
                if origin == "live" and cfg["commands"] and cfg["proc"].commands:
                    for kind, payload in cfg["proc"].process(text):
                        segs.append((kind, self._transform(payload, cfg)
                                     if kind == "text" else payload))
                else:
                    segs = [("text", self._transform(text, cfg))]
            except Exception as exc:
                log.exception("Pipeline failed")
                segs = [("text", text)]
                self.error.emit(str(exc))
            self.ready.emit(segs, origin)