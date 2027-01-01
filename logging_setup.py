import logging
import sys
import threading
from logging.handlers import RotatingFileHandler
from config import BASE_DIR


def setup():
    d = BASE_DIR / "logs"
    d.mkdir(exist_ok=True)
    h = RotatingFileHandler(d / "app.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(h)

    def exc(tp, val, tb):
        logging.getLogger("voiceinput").error("Uncaught", exc_info=(tp, val, tb))
        sys.__excepthook__(tp, val, tb)

    def texc(args):
        logging.getLogger("voiceinput").error(
            "Thread %s", getattr(args.thread, "name", "?"),
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = exc
    threading.excepthook = texc
    return logging.getLogger("voiceinput")