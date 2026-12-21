from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class PlexConfig:
    url: str
    token_env: str
    library: str
    library_id: int | None = None


@dataclass(frozen=True)
class AccountConfig:
    name: str
    user_id: int
    output_collection: str
    dry_run: bool
    max_collection_items: int | None
    publish_home: bool
    plex_user_id: int | None = None
    sort_title: str | None = None
    ignore_collection_label: str | None = None


@dataclass(frozen=True)
class WebhookConfig:
    host: str = "0.0.0.0"
    port: int = 9123
    secret_env: str = "WEBHOOK_SECRET"
    debounce_seconds: float = 5.0


@dataclass(frozen=True)
class SettingsConfig:
    ignore_collection_label: str = "ignoreFranchises"
    output_collection: str = "Continue Watching - Franchises"
    minimum_collection_size: int = 2
    dry_run: bool = True
    max_collection_items: int | None = 10
    publish_home: bool = False
    sort_title: str | None = None


@dataclass(frozen=True)
class OrderingConfig:
    default: str = "release_date"
    custom: dict[str, list[Any]] = field(default_factory=dict)


@dataclass(frozen=True)
class LoggingConfig:
    level: str = "INFO"
    directory: str = "/app/logs"
    retention_days: int = 30
    redact: bool = False


@dataclass(frozen=True)
class CacheConfig:
    database: str = "/app/data/franchise-manager.db"
    collection_ttl_minutes: int = 60
    reconcile_interval_minutes: int = 1440
    recover_readonly_database: bool = False


@dataclass(frozen=True)
class AppConfig:
    plex: PlexConfig
    accounts: tuple[AccountConfig, ...]
    webhook: WebhookConfig
    settings: SettingsConfig
    ordering: OrderingConfig
    logging: LoggingConfig
    cache: CacheConfig
    excluded_outputs: tuple[str, ...]


def _required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ValueError(f"Required environment variable {name} is not set")
    return value


def load_config(path: str | Path = "config.yaml") -> AppConfig:
    config_path = Path(path)
    with config_path.open("r", encoding="utf-8") as stream:
        raw = yaml.safe_load(stream) or {}

    plex_raw = raw.get("plex", {})
    ordering_raw = raw.get("ordering", {})
    settings_raw = raw.get("settings", {})
    webhook_raw = raw.get("webhook", {})
    logging_raw = raw.get("logging", {})

    ordering_default = ordering_raw.get("default", "release_date")
    if ordering_default not in {"release_date", "title"}:
        raise ValueError("ordering.default must be 'release_date' or 'title'")
    if int(settings_raw.get("minimum_collection_size", 2)) < 1:
        raise ValueError("minimum_collection_size must be at least 1")
    default_limit = settings_raw.get("max_collection_items", settings_raw.get("max_changes", 10))
    plex_url = str(plex_raw.get("url") or "").strip().rstrip("/")
    if not plex_url.startswith(("http://", "https://")):
        raise ValueError("plex.url must be an http:// or https:// URL")
    accounts_raw = raw.get("accounts")
    if accounts_raw is not None and not isinstance(accounts_raw, list):
        raise ValueError("accounts must be a list")
    accounts = []
    ids, outputs = set(), set()
    for entry in accounts_raw or []:
        if not entry.get("enabled", True):
            continue
        if entry.get("user_id") is None:
            raise ValueError("Every enabled account must specify user_id")
        user_id = int(entry["user_id"])
        name = str(entry.get("name") or "").strip()
        if not name:
            raise ValueError("Every enabled account must specify a non-empty name")
        output = str(entry.get("output_collection") or settings_raw.get("output_collection", "Continue Watching - Franchises")).strip()
        limit = entry.get("max_collection_items", default_limit)
        if not output.strip() or user_id < 1 or user_id in ids or output.strip().casefold() in outputs:
            raise ValueError("Enabled accounts need unique positive user IDs and output collection names")
        if limit is not None and int(limit) < 1:
            raise ValueError("max_collection_items must be at least 1 or null")
        ids.add(user_id)
        outputs.add(output.strip().casefold())
        plex_user_id = int(entry["plex_user_id"]) if entry.get("plex_user_id") is not None else None
        if plex_user_id is not None and plex_user_id < 1:
            raise ValueError("plex_user_id must be a positive integer")
        sort_title = entry.get("sort_title")
        if sort_title is not None and not isinstance(sort_title, str):
            raise ValueError("sort_title must be a string or null")
        ignore_label = entry.get("ignore_collection_label")
        if ignore_label is not None and not isinstance(ignore_label, str):
            raise ValueError("Account ignore_collection_label must be a string or null")
        accounts.append(AccountConfig(name, user_id, output, bool(entry.get("dry_run", settings_raw.get("dry_run", True))), int(limit) if limit is not None else None, bool(entry.get("publish_home", settings_raw.get("publish_home", False))), plex_user_id, (sort_title or "").strip() or None, (ignore_label or "").strip() or None))
    if not accounts:
        raise ValueError("At least one enabled account is required")
    level = str(logging_raw.get("level", "INFO")).upper()
    if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ValueError("logging.level must be DEBUG, INFO, WARNING, ERROR or CRITICAL")
    retention = int(logging_raw.get("retention_days", 30))
    if retention < 1:
        raise ValueError("logging.retention_days must be at least 1")
    redact = logging_raw.get("redact", False)
    if not isinstance(redact, bool):
        raise ValueError("logging.redact must be a boolean")
    legacy_token_env = next((entry.get("token_env") for entry in raw.get("accounts", []) if entry.get("enabled", True)), None)
    cache_raw = raw.get("cache", {})
    ttl = int(cache_raw.get("collection_ttl_minutes", 60))
    interval = int(cache_raw.get("reconcile_interval_minutes", 1440))
    if ttl < 1 or interval < 1:
        raise ValueError("Cache intervals must be positive minutes")

    return AppConfig(
        plex=PlexConfig(
            url=plex_url,
            token_env=str(plex_raw.get("token_env") or legacy_token_env or "PLEX_TOKEN"),
            library=str(plex_raw.get("library", "Movies")),
            library_id=int(plex_raw["library_id"]) if plex_raw.get("library_id") is not None else None,
        ),
        accounts=tuple(accounts),
        webhook=WebhookConfig(
            host=str(webhook_raw.get("host", "0.0.0.0")),
            port=int(webhook_raw.get("port", 9123)),
            secret_env=str(webhook_raw.get("secret_env", "WEBHOOK_SECRET")),
            debounce_seconds=max(0.0, float(webhook_raw.get("debounce_seconds", 5))),
        ),
        settings=SettingsConfig(
            ignore_collection_label=str(settings_raw.get("ignore_collection_label", "ignoreFranchises")),
            output_collection=str(settings_raw.get("output_collection", "Continue Watching - Franchises")),
            minimum_collection_size=int(settings_raw.get("minimum_collection_size", 2)),
            dry_run=bool(settings_raw.get("dry_run", True)),
            max_collection_items=int(default_limit) if default_limit is not None else None,
            publish_home=bool(settings_raw.get("publish_home", False)),
        ),
        ordering=OrderingConfig(default=ordering_default, custom=ordering_raw.get("custom", {}) or {}),
        logging=LoggingConfig(
            level=level,
            directory=str(logging_raw.get("directory", "/app/logs")),
            retention_days=retention,
            redact=redact,
        ),
        cache=CacheConfig(str(cache_raw.get("database", "/app/data/franchise-manager.db")), ttl, interval,
                          bool(cache_raw.get("recover_readonly_database", False))),
        excluded_outputs=tuple(str(entry["output_collection"]).strip().casefold()
                               for entry in accounts_raw or [] if entry.get("output_collection")),
    )


def load_secrets(config: AppConfig) -> tuple[str, str | None]:
    plex_token = _required_env(config.plex.token_env)
    secret = os.getenv(config.webhook.secret_env)
    return plex_token, secret
