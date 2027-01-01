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
    "model_path": "models/vosk-model-small-ru-0.22",
    "device_index": None,
    "output_mode": "typing",
    "record_mode": "toggle",
    "hotkey": "<ctrl>+<alt>+h",
    "hotkey_pause": "<ctrl>+<alt>+p",
    "commands_enabled": False,
    "allow_console": False,
    "voice_commands": [],
    "model_cache_size": 2,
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
    save_config(cfg)
    return cfg


def save_config(cfg: dict):
    # атомарная запись: пережить os._exit во время загрузки модели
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