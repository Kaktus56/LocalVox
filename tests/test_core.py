import re

from voice_commands import CommandProcessor, expand_template
from hotkeys import normalize_combo, is_bare, HotkeyManager
from text_pipeline import numbers_and_dates, Replacements
from subtitles import srt_time, build_srt, stamp

def make_proc():
    return CommandProcessor([
        {"phrase": "знак точка", "action": "insert", "value": "."},
        {"phrase": "точка", "action": "insert", "value": "."},
        {"phrase": "стоп запись", "action": "stop", "value": ""},
    ])


def test_commands_multiword_priority():
    segs = make_proc().process("привет знак точка мир")
    assert segs == [("text", "привет"),
                    ("action", {"words": ["знак", "точка"], "action": "insert",
                                "value": ".", "phrase": "знак точка"}),
                    ("text", "мир")]


def test_commands_case_insensitive():
    segs = make_proc().process("ПРИВЕТ ТОЧКА")
    assert segs[0] == ("text", "ПРИВЕТ")
    assert segs[1][0] == "action"


def test_commands_match_exact():
    p = make_proc()
    assert p.match("Стоп  Запись")["action"] == "stop"
    assert p.match("стоп запись пожалуйста") is None


def test_normalize_combo():
    assert normalize_combo("Ctrl+H") == "<ctrl>+h"
    assert normalize_combo("Shift+H") == "<shift>+h"
    assert normalize_combo("h") == "h"
    assert normalize_combo("mouse:x1") == "mouse:x1"
    assert normalize_combo("ctrl") is None
    assert normalize_combo("ctrl+alt+h+p") is None
    assert is_bare("h") and not is_bare("<ctrl>+h")


def test_numbers_enumeration_not_sum():
    words = "один два три четыре пять шесть семь восемь девять десять"
    assert numbers_and_dates(words) == "1 2 3 4 5 6 7 8 9 10"


def test_numbers_composite():
    assert numbers_and_dates("сто двадцать три") == "123"
    assert numbers_and_dates("две тысячи двадцать пять") == "2025"


def test_dates():
    assert numbers_and_dates("двадцать пятое июня") == "25.06"
    assert numbers_and_dates("пятое марта две тысячи двадцать пять") == "05.03.2025"


def test_replacements_json(tmp_path):
    p = tmp_path / "r.json"
    p.write_text('{"гитхаб": "GitHub"}', encoding="utf-8")
    r = Replacements.load(str(p))
    assert r.apply("открой гитхаб сейчас") == "открой GitHub сейчас"


def test_replacements_word_boundary(tmp_path):
    p = tmp_path / "r.json"
    p.write_text('{"точка": "."}', encoding="utf-8")
    r = Replacements.load(str(p))
    assert r.apply("многоточие") == "многоточие"


def test_replacements_csv(tmp_path):
    p = tmp_path / "r.csv"
    p.write_text("гитхаб;GitHub\nвася;Василий\n", encoding="utf-8")
    r = Replacements.load(str(p))
    assert len(r) == 2
    assert r.apply("вася") == "Василий"


def test_srt():
    assert srt_time(3661.5) == "01:01:01,500"
    assert stamp(65) == "[00:01:05]"
    srt = build_srt([("привет мир", 0.0, 1.2), ("вторая фраза", 1.5, 2.0)])
    assert srt.startswith("1\n00:00:00,000 --> 00:00:01,200\nпривет мир")
    assert "\n2\n" in srt


def test_templates():
    assert expand_template("а{enter}б") == "а\nб"
    assert re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", expand_template("{date}"))

def test_normalize_empty():
    assert normalize_combo("") is None
    assert normalize_combo(None) is None


def test_hotkeys_all_disabled():
    m = HotkeyManager({"hotkey": "", "hotkey_pause": "", "hotkey_commands": "",
                       "record_mode": "toggle"})
    m.start()
    assert m._kb is None and m._ms is None

def test_numbers_en():
    assert numbers_and_dates("one two three") == "1 2 3"
    assert numbers_and_dates("one hundred and twenty three") == "123"
    assert numbers_and_dates("two thousand twenty five") == "2025"
    assert numbers_and_dates("one and two") == "1 and 2"


def test_dates_en():
    assert numbers_and_dates("march fifth") == "05.03"
    assert numbers_and_dates("the twenty-fifth of june") == "25.06"
    assert numbers_and_dates("twenty fifth of june") == "25.06"
    assert numbers_and_dates("january first two thousand twenty five") == "01.01.2025"
    assert numbers_and_dates("march fifth nineteen eighty four") == "05.03.1984"


def test_math_en():
    from text_pipeline import math_symbols
    t = " ".join(math_symbols(numbers_and_dates("two plus three equals five")).split())
    assert t == "2 + 3 = 5"


def test_settings_roundtrip(tmp_path):
    from config import DEFAULTS, export_settings, import_settings_file
    cfg = dict(DEFAULTS)
    cfg["hotkey"] = "h"
    cfg["numbers_enabled"] = True
    cfg["voice_commands"] = [{"phrase": "знак точка", "action": "insert", "value": "."}]
    p = tmp_path / "s.json"
    export_settings(cfg, str(p))
    back = import_settings_file(str(p))
    assert back["hotkey"] == "h"
    assert back["numbers_enabled"] is True
    assert back["voice_commands"][0]["phrase"] == "знак точка"
    assert back["device_index"] is None      # машинное не переносится


def test_sanitize_garbage():
    from config import sanitize_config
    cfg = sanitize_config({"hotkey": " <ctrl> + h ", "model_cache_size": "99",
                           "sleep_timeout": "abc", "voice_commands": "junk",
                           "numbers_enabled": "false"})
    assert cfg["hotkey"] == "<ctrl>+h"
    assert cfg["model_cache_size"] == 4
    assert cfg["sleep_timeout"] == 20
    assert cfg["voice_commands"] == []
    assert cfg["numbers_enabled"] is False

def test_numbers_en_hundreds():
    assert numbers_and_dates("one hundred and twenty three") == "123"
    assert numbers_and_dates("one hundred and five") == "105"
    assert numbers_and_dates("two hundred") == "200"
    assert numbers_and_dates("nine hundred ninety nine") == "999"
    assert numbers_and_dates("three hundred million") == "300000000"
    assert numbers_and_dates("two million three hundred thousand") == "2300000"