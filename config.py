import json
import sys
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
    "record_mode": "toggle",            # toggle | hold
    "hotkey": "<ctrl>+<alt>+h",
    "hotkey_pause": "<ctrl>+<alt>+p",
    "commands_enabled": False,
    "allow_console": False,
    "voice_commands": [],               # [{"phrase","action","value"}]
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
    save_config(cfg)
    return cfg


def save_config(cfg: dict):
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")