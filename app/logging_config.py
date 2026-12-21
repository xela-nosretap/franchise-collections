from __future__ import annotations

import logging
import logging.handlers
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from .config import LoggingConfig

LOG_NAME = "franchise-manager"
LOG_PATTERN = re.compile(r"^franchise-manager (\d{4}-\d{2}-\d{2})\.log$")

_SECRET_PATTERNS = (
    (re.compile(r"(?i)([?&](?:X-Plex-Token|token|secret|api_key)=)[^&\s\"'<>]+"), r"\1<redacted>"),
    (re.compile(r"(/webhook/plex/)[^/\s\"'?]+"), r"\1<redacted>"),
)

_IDENTIFIER_PATTERNS = (
    (
        re.compile(r"\b(user_id|plex_user_id|account_id|id|rating_key|media_key|library_section_id|server_uuid|section_id)=((?!all\b)[^\s|,;]+)"),
        r"\1=<redacted>",
    ),
    (re.compile(r"(section_id=<redacted> expected=)\S+"), r"\1<redacted>"),
    (re.compile(r"\b(unavailable_keys=)\[[^\]]*\]"), r"\1<redacted>"),
    (re.compile(r"(/library/metadata/)\d+"), r"\1<redacted>"),
    (re.compile(r"\b(for account |Plex account ID )\d+"), r"\1<redacted>"),
    (re.compile(r"\b(name|account)=('(?:\\.|[^'])*'|\"(?:\\.|[^\"])*\"|[^\s|]+)"), r"\1=<redacted>"),
    (re.compile(r"(\| app\.api \| )[^|\r\n]+?( \| (?:Webhook received|Ignored webhook))"), r"\1<redacted>\2"),
)


class RedactingFormatter(logging.Formatter):
    """Scrub secrets always and optionally redact Plex IDs and account names."""

    def __init__(
        self,
        fmt: str,
        datefmt: str | None = None,
        redact_identifiers: bool = False,
        secrets: Iterable[str | None] = (),
    ):
        super().__init__(fmt, datefmt=datefmt)
        self.redact_identifiers = redact_identifiers
        unique = sorted({secret for secret in secrets if secret}, key=len, reverse=True)
        self._secrets = tuple(unique)

    def redact(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "<redacted>")
        for pattern, replacement in _SECRET_PATTERNS:
            text = pattern.sub(replacement, text)
        if self.redact_identifiers:
            for pattern, replacement in _IDENTIFIER_PATTERNS:
                text = pattern.sub(replacement, text)
        return text

    def format(self, record: logging.LogRecord) -> str:
        return self.redact(super().format(record))


def _daily_log_path(directory: Path, today: str) -> Path:
    return directory / f"{LOG_NAME} {today}.log"


def _remove_expired_logs(directory: Path, retention_days: int, today: datetime) -> None:
    # Keep today and the preceding retention_days - 1 UTC dates.
    cutoff = today.date() - timedelta(days=max(1, retention_days) - 1)
    for path in directory.iterdir():
        match = LOG_PATTERN.match(path.name)
        if not match:
            continue
        try:
            if not path.is_file():
                continue
            file_date = datetime.strptime(match.group(1), "%Y-%m-%d").date()
            if file_date < cutoff:
                path.unlink(missing_ok=True)
        except (OSError, ValueError) as exc:
            logging.getLogger(__name__).warning("Unable to remove expired log %s: %s", path.name, exc)
            continue


class DailyFileHandler(logging.handlers.BaseRotatingHandler):
    """Append to one log per UTC date and clean up expired logs."""

    def __init__(self, directory: Path, retention_days: int, now: datetime):
        self.directory = directory
        self.retention_days = retention_days
        self.log_date = now.date()
        path = _daily_log_path(directory, now.strftime("%Y-%m-%d"))
        super().__init__(path, mode="a", encoding="utf-8")

    def shouldRollover(self, record: logging.LogRecord) -> bool:
        return datetime.now(timezone.utc).date() != self.log_date

    def doRollover(self) -> None:
        now = datetime.now(timezone.utc)
        if self.stream:
            self.stream.close()
            self.stream = None
        self.baseFilename = str(_daily_log_path(self.directory, now.strftime("%Y-%m-%d")).resolve())
        self.stream = self._open()
        self.log_date = now.date()
        _remove_expired_logs(self.directory, self.retention_days, now)


def configure_logging(config: LoggingConfig, secrets: Iterable[str | None] = ()) -> Path:
    directory = Path(config.directory)
    directory.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    _remove_expired_logs(directory, config.retention_days, now)
    root = logging.getLogger()
    root.setLevel(getattr(logging, config.level, logging.INFO))
    formatter = RedactingFormatter(
        "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        redact_identifiers=config.redact,
        secrets=secrets,
    )
    file_handler = DailyFileHandler(directory, config.retention_days, now)
    log_path = Path(file_handler.baseFilename)
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    for handler in root.handlers[:]:
        root.removeHandler(handler)
        handler.close()
    root.addHandler(file_handler)
    root.addHandler(stream_handler)
    logging.getLogger(__name__).info("Logging started file=%s", log_path.name)
    return log_path
