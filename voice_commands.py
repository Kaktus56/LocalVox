import subprocess

ACTIONS = [
    ("insert", "Написать текст"),
    ("newline", "Перенос строки (Enter)"),
    ("pause", "Пауза записи"),
    ("stop", "Остановить запись"),
    ("console", "Команда консоли (опасно)"),
]


class CommandProcessor:
    """Матчинг по словам, длинные фразы приоритетнее коротких."""

    def __init__(self, commands):
        self.commands = []
        for c in commands or []:
            words = " ".join(str(c.get("phrase", "")).lower().split()).split()
            if words and c.get("action"):
                self.commands.append({
                    "words": words,
                    "action": c["action"],
                    "value": str(c.get("value", "")),
                })
        self.commands.sort(key=lambda c: -len(c["words"]))

    def process(self, text):
        """[("text", str) | ("action", cmd)] — исходный регистр текста сохраняется."""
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


def run_console(value):
    value = value.strip()
    if value:
        subprocess.Popen(value, shell=True)   # не блокирует UI