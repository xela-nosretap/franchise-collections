from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import LoggingConfig

LOG_NAME = "franchise-manager"
LOG_PATTERN = re.compile(r"^franchise-manager (\d{4}-\d{2}-\d{2}) (\d+)\.log$")


def _next_log_path(directory: Path, today: str) -> Path:
    sequence = 0
    for path in directory.iterdir():
        match = LOG_PATTERN.match(path.name)
        if match and match.group(1) == today:
            sequence = max(sequence, int(match.group(2)))
    return directory / f"{LOG_NAME} {today} {sequence + 1}.log"


def _remove_expired_logs(directory: Path, retention_days: int, today: datetime) -> None:
    cutoff = today.date() - timedelta(days=max(1, retention_days))
    for path in directory.iterdir():
        match = LOG_PATTERN.match(path.name)
        if not match:
            continue
        try:
            file_date = datetime.strptime(match.group(1), "%Y-%m-%d").date()
        except ValueError:
            continue
        if file_date < cutoff:
            path.unlink(missing_ok=True)


def configure_logging(config: LoggingConfig) -> Path:
    directory = Path(config.directory)
    directory.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    _remove_expired_logs(directory, config.retention_days, now)
    log_path = _next_log_path(directory, now.strftime("%Y-%m-%d"))

    root = logging.getLogger()
    root.setLevel(getattr(logging, config.level, logging.INFO))
    formatter = logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    root.handlers.clear()
    root.addHandler(file_handler)
    root.addHandler(stream_handler)
    logging.getLogger(__name__).info("Logging started file=%s", log_path.name)
    return log_path
