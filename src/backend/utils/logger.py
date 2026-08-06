import logging
import os
import sys
from logging.handlers import RotatingFileHandler

_FORMAT = "%(asctime)s [%(name)s] %(levelname)s: %(message)s"


def _terminal(logger: logging.Logger) -> logging.Logger:
    """Where records from `logger` stop propagating.

    Attaching only at the terminal avoids writing a record twice when a logger
    both carries its own handler and propagates (uvicorn.access does).
    """
    while logger.propagate and logger.parent is not None:
        logger = logger.parent
    return logger


def setup_file_logging() -> str | None:
    """Mirror logs to a plain-text file next to docker's json-file log.

    Sites power-cycle the Pi by pulling the plug, which leaves NUL holes in
    files on the SD card. Docker's json-file reader aborts at the first
    unparseable line, so one hole hides every later entry — two months of logs
    became unreadable that way. A plain-text log loses only the corrupt lines,
    so tail/grep keep working.

    Also attaches to uvicorn's loggers, which do not propagate to root: the
    access log is what identifies who triggered an action.

    Must be called after uvicorn has configured logging (i.e. from startup),
    because its dictConfig replaces handlers on the loggers it manages.
    Returns the log path, or None when no log directory is mounted.
    """
    log_dir = os.environ.get("LOG_DIR", "/app/logs")
    if not os.path.isdir(log_dir):
        return None

    path = os.path.join(log_dir, "app.log")
    handler = RotatingFileHandler(path, maxBytes=10 * 1024 * 1024, backupCount=5)
    handler.setFormatter(logging.Formatter(_FORMAT))
    targets = {
        _terminal(logging.getLogger(name))
        for name in ("uvicorn", "uvicorn.access", "uvicorn.error")
    }
    targets.add(logging.getLogger())
    for target in targets:
        if not any(isinstance(h, RotatingFileHandler) for h in target.handlers):
            target.addHandler(handler)
    return path


def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter(_FORMAT))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    return logger
