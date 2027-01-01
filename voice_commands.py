import datetime
import logging
import os
import subprocess

import pyperclip

log = logging.getLogger("voiceinput")

ACTIONS = ["insert", "newline", "erase", "hotkey", "launch", "pause", "stop", "console"]


class CommandProcessor:
    def __init__(self, commands):
        self.commands = []
        for c in commands or []:
            words = " ".join(str(c.get("phrase", "")).lower().split()).split()
            if words and c.get("action"):
                self.commands.append({"words": words, "action": c["action"],
                                      "value": str(c.get("value", "")),
                                      "phrase": " ".join(words)})
        self.commands.sort(key=lambda c: -len(c["words"]))

    def process(self, text):
        original = text.split()
        lowered = [w.lower() for w in original]
        out, buf, i = [], [], 0
        while i < len(original):
            hit = None
            for cmd in self.commands:
                n = len(cmd["words"])
                if lowered[i:i + n] == cmd["words"]:
                    hit = cmd
                    break
            if hit:
                if buf:
                    out.append(("text", " ".join(buf)))
                    buf = []
                out.append(("action", hit))
                i += len(hit["words"])
            else:
                buf.append(original[i])
                i += 1
        if buf:
            out.append(("text", " ".join(buf)))
        return out

    def match(self, text):
        """Точное совпадение всей фразы — для командного режима."""
        norm = " ".join(str(text).lower().split())
        for cmd in self.commands:
            if cmd["phrase"] == norm:
                return cmd
        return None

    def phrases(self):
        return [c["phrase"] for c in self.commands]


def expand_template(value: str) -> str:
    now = datetime.datetime.now()
    value = (value.replace("{date}", now.strftime("%d.%m.%Y"))
                  .replace("{time}", now.strftime("%H:%M"))
                  .replace("{datetime}", now.strftime("%d.%m.%Y %H:%M")))
    if "{clipboard}" in value:
        try:
            value = value.replace("{clipboard}", pyperclip.paste())
        except Exception:
            value = value.replace("{clipboard}", "")
    return value.replace("{enter}", "\n")


def run_console(value):
    value = value.strip()
    if value:
        log.info("Voice console command: %s", value)
        subprocess.Popen(value, shell=True)


def run_launch(value):
    value = value.strip()
    if not value:
        return
    log.info("Voice launch: %s", value)
    if os.path.isfile(value):
        subprocess.Popen([value], cwd=os.path.dirname(value) or None)
    else:
        subprocess.Popen(value, shell=True)