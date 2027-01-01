import json
import logging
from config import BASE_DIR

LANG_DIR = BASE_DIR / "lang"
_strings, _fallback, _lang = {}, {}, "ru"


def _read(code):
    try:
        return json.loads((LANG_DIR / f"{code}.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def load_language(code):
    global _strings, _fallback, _lang
    _lang = code
    _fallback = _read("ru")
    _strings = _read(code)
    logging.getLogger("voiceinput").info("Language: %s (%d keys)", code, len(_strings))


def current():
    return _lang


def available():
    out = []
    if LANG_DIR.is_dir():
        for p in sorted(LANG_DIR.glob("*.json")):
            out.append((p.stem, _read(p.stem).get("_name", p.stem)))
    return out or [("ru", "Русский")]


def tr(key, **kw):
    s = _strings.get(key) or _fallback.get(key) or key
    if kw:
        try:
            s = s.format(**kw)
        except Exception:
            pass
    return s