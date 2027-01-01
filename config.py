import json
import os
import sys
import tempfile
from pathlib import Path


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


BASE_DIR = _base_dir()
CONFIG_PATH = BASE_DIR / "config.json"

DEFAULTS = {
    "language": "ru",
    "model_path": "models/vosk-model-small-ru-0.22",
    "device_index": None,
    "output_mode": "typing",
    "record_mode": "toggle",
    "hotkey": "<ctrl>+<alt>+h",
    "hotkey_pause": "<ctrl>+<alt>+p",
    "hotkey_commands": "",
    "commands_enabled": False,
    "cmdmode_enabled": False,
    "allow_console": False,
    "allow_launch": True,
    "voice_commands": [],
    "model_cache_size": 2,
    "replacements_path": "",
    "numbers_enabled": False,
    "math_enabled": False,
    "punct_enabled": False,
    "punct_model_path": "models/punct/sbert_punc_case_ru",
    "punct_backend": "auto",
    "wake_enabled": False,
    "wake_phrase": "компьютер слушай",
    "sleep_timeout": 20,
    "hud_enabled": False,
    "hud_pos": None,
    "timestamps_enabled": False,
    "srt_enabled": False,
    "wav_record": False,
    "stats_enabled": False,
    "sound_enabled": False,
    "autostart": False,
    "partial_updates": True,
    "minimize_to_tray": True,
}

_BOOL_KEYS = ("commands_enabled", "cmdmode_enabled", "allow_console", "allow_launch",
              "numbers_enabled", "math_enabled", "punct_enabled", "wake_enabled",
              "hud_enabled", "timestamps_enabled", "srt_enabled", "wav_record",
              "stats_enabled", "sound_enabled", "autostart", "partial_updates",
              "minimize_to_tray")
_ACTIONS = {"insert", "newline", "erase", "hotkey", "launch", "pause", "stop", "console"}
# машинно-зависимые ключи: не переносим между компьютерами
_MACHINE_KEYS = ("device_index", "hud_pos", "autostart")
_PATH_KEYS = ("model_path", "punct_model_path", "replacements_path")


def resolve_path(p: str) -> str:
    path = Path(p)
    if not path.is_absolute():
        path = BASE_DIR / path
    return str(path)


def _as_bool(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def sanitize_config(cfg) -> dict:
    """Приводит произвольный словарь к валидному конфигу (используется при загрузке и импорте)."""
    out = dict(DEFAULTS)
    if isinstance(cfg, dict):
        for k, v in cfg.items():
            k = str(k).strip()
            if isinstance(v, str):
                v = v.strip()
            if k in DEFAULTS:
                out[k] = v
    for k in _BOOL_KEYS:
        out[k] = _as_bool(out.get(k))
    for k in ("hotkey", "hotkey_pause", "hotkey_commands"):
        out[k] = "".join(str(out.get(k) or "").split())   # убираем любые пробелы внутри
    try:
        out["model_cache_size"] = max(1, min(4, int(out.get("model_cache_size", 2))))
    except (TypeError, ValueError):
        out["model_cache_size"] = 2
    try:
        out["sleep_timeout"] = max(5, min(300, int(out.get("sleep_timeout", 20))))
    except (TypeError, ValueError):
        out["sleep_timeout"] = 20
    if out.get("punct_backend") not in ("auto", "sbert", "hf"):
        out["punct_backend"] = "auto"
    if out.get("record_mode") not in ("toggle", "hold"):
        out["record_mode"] = "toggle"
    if out.get("output_mode") not in ("typing", "paste", "clipboard", "file"):
        out["output_mode"] = "typing"
    out["wake_phrase"] = " ".join(str(out.get("wake_phrase", "")).lower().split())
    pos = out.get("hud_pos")
    if not (isinstance(pos, list) and len(pos) == 2
            and all(isinstance(v, int) for v in pos)):
        out["hud_pos"] = None
    if out.get("device_index") is not None:
        try:
            out["device_index"] = int(out["device_index"])
        except (TypeError, ValueError):
            out["device_index"] = None
    cmds = []
    if isinstance(out.get("voice_commands"), list):
        for c in out["voice_commands"]:
            if not isinstance(c, dict):
                continue
            phrase = " ".join(str(c.get("phrase", "")).lower().split())
            action = str(c.get("action", "")).strip()
            if phrase and action in _ACTIONS:
                cmds.append({"phrase": phrase, "action": action,
                             "value": str(c.get("value", ""))})
    out["voice_commands"] = cmds
    return out


def load_config() -> dict:
    raw = {}
    if CONFIG_PATH.is_file():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            raw = {}
    cfg = sanitize_config(raw)
    save_config(cfg)
    return cfg


def save_config(cfg: dict):
    fd, tmp = tempfile.mkstemp(dir=str(BASE_DIR), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _portable_path(p: str) -> str:
    """Абсолютный путь внутри папки приложения -> относительный (переносимость)."""
    if not p:
        return p
    try:
        rel = Path(p).resolve().relative_to(BASE_DIR.resolve())
        return rel.as_posix()
    except (ValueError, OSError):
        return p


def export_settings(cfg: dict, path: str):
    data = sanitize_config(cfg)
    for k in _MACHINE_KEYS:
        data.pop(k, None)
    for k in _PATH_KEYS:
        data[k] = _portable_path(str(data.get(k, "")))
    payload = {"app": "voice-input", "version": 1, "settings": data}
    Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                          encoding="utf-8")


def import_settings_file(path: str) -> dict:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, dict) and isinstance(raw.get("settings"), dict):
        raw = raw["settings"]
    if not isinstance(raw, dict):
        raise ValueError("not a settings file")
    return sanitize_config(raw)