from __future__ import annotations

import logging
import logging.handlers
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
    # Keep today and the preceding retention_days - 1 UTC dates.
    cutoff = today.date() - timedelta(days=max(1, retention_days) - 1)
    for path in directory.iterdir():
        match = LOG_PATTERN.match(path.name)
        if not match and path.name != "plex-franchise-manager.log":
            continue
        try:
            if not path.is_file():
                continue
            file_date = (datetime.strptime(match.group(1), "%Y-%m-%d").date() if match
                         else datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).date())
            if file_date < cutoff:
                path.unlink(missing_ok=True)
        except (OSError, ValueError) as exc:
            logging.getLogger(__name__).warning("Unable to remove expired log %s: %s", path.name, exc)
            continue


class DailyRunFileHandler(logging.handlers.BaseRotatingHandler):
    """Create a new run log at UTC midnight and clean up expired logs."""

    def __init__(self, directory: Path, retention_days: int, now: datetime):
        self.directory = directory
        self.retention_days = retention_days
        self.log_date = now.date()
        path = _next_log_path(directory, now.strftime("%Y-%m-%d"))
        super().__init__(path, mode="a", encoding="utf-8")

    def shouldRollover(self, record: logging.LogRecord) -> bool:
        return datetime.now(timezone.utc).date() != self.log_date

    def doRollover(self) -> None:
        now = datetime.now(timezone.utc)
        if self.stream:
            self.stream.close()
            self.stream = None
        self.baseFilename = str(_next_log_path(self.directory, now.strftime("%Y-%m-%d")).resolve())
        self.stream = self._open()
        self.log_date = now.date()
        _remove_expired_logs(self.directory, self.retention_days, now)


def configure_logging(config: LoggingConfig) -> Path:
    directory = Path(config.directory)
    directory.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    _remove_expired_logs(directory, config.retention_days, now)
    root = logging.getLogger()
    root.setLevel(getattr(logging, config.level, logging.INFO))
    formatter = logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    file_handler = DailyRunFileHandler(directory, config.retention_days, now)
    log_path = Path(file_handler.baseFilename)
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    root.handlers.clear()
    root.addHandler(file_handler)
    root.addHandler(stream_handler)
    logging.getLogger(__name__).info("Logging started file=%s", log_path.name)
    return log_path
