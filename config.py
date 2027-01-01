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


def resolve_path(p: str) -> str:
    path = Path(p)
    if not path.is_absolute():
        path = BASE_DIR / path
    return str(path)


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.is_file():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            clean = {}
            for k, v in raw.items():
                k = k.strip()
                if isinstance(v, str):
                    v = v.strip()
                if k in DEFAULTS:
                    clean[k] = v
            cfg.update(clean)
        except Exception:
            pass
    if not isinstance(cfg.get("voice_commands"), list):
        cfg["voice_commands"] = []
    try:
        cfg["model_cache_size"] = max(1, min(4, int(cfg.get("model_cache_size", 2))))
    except (TypeError, ValueError):
        cfg["model_cache_size"] = 2
    try:
        cfg["sleep_timeout"] = max(5, min(300, int(cfg.get("sleep_timeout", 20))))
    except (TypeError, ValueError):
        cfg["sleep_timeout"] = 20
    if cfg.get("punct_backend") not in ("auto", "sbert", "hf"):
        cfg["punct_backend"] = "auto"
    if cfg.get("record_mode") not in ("toggle", "hold"):
        cfg["record_mode"] = "toggle"
    cfg["wake_phrase"] = " ".join(str(cfg.get("wake_phrase", "")).lower().split())
    pos = cfg.get("hud_pos")
    if not (isinstance(pos, list) and len(pos) == 2 and all(isinstance(v, int) for v in pos)):
        cfg["hud_pos"] = None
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