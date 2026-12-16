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
    token_env: str
    user_id: int | None = None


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


@dataclass(frozen=True)
class OrderingConfig:
    default: str = "release_date"
    custom: dict[str, list[Any]] = field(default_factory=dict)


@dataclass(frozen=True)
class LoggingConfig:
    level: str = "INFO"
    directory: str = "/app/logs"
    retention_days: int = 30


@dataclass(frozen=True)
class AppConfig:
    plex: PlexConfig
    account: AccountConfig
    webhook: WebhookConfig
    settings: SettingsConfig
    ordering: OrderingConfig
    logging: LoggingConfig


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
    # Keep a single-account migration path for the original proposed schema.
    account_entries = raw.get("accounts") or [{"name": "Primary", "token_env": plex_raw.get("token_env", "PLEX_TOKEN")}]
    enabled_accounts = [entry for entry in account_entries if entry.get("enabled", True)]
    if len(enabled_accounts) != 1:
        raise ValueError("Exactly one enabled account is required in this version")
    account_raw = enabled_accounts[0]
    token_env = account_raw.get("token_env", plex_raw.get("token_env", "PLEX_TOKEN"))

    ordering_raw = raw.get("ordering", {})
    settings_raw = raw.get("settings", {})
    webhook_raw = raw.get("webhook", {})
    logging_raw = raw.get("logging", {})

    ordering_default = ordering_raw.get("default", "release_date")
    if ordering_default not in {"release_date", "title"}:
        raise ValueError("ordering.default must be 'release_date' or 'title'")
    if int(settings_raw.get("minimum_collection_size", 2)) < 1:
        raise ValueError("minimum_collection_size must be at least 1")
    # max_changes was the earlier name for the output size limit. Preserve
    # existing mounted config files while moving to the clearer setting name.
    max_collection_items_raw = settings_raw.get("max_collection_items", settings_raw.get("max_changes", 50))
    if max_collection_items_raw is not None and int(max_collection_items_raw) < 1:
        raise ValueError("max_collection_items must be at least 1 or null")

    return AppConfig(
        plex=PlexConfig(
            url=str(plex_raw["url"]).rstrip("/"),
            token_env=str(plex_raw.get("token_env", token_env)),
            library=str(plex_raw.get("library", "Movies")),
            library_id=int(plex_raw["library_id"]) if plex_raw.get("library_id") is not None else None,
        ),
        account=AccountConfig(
            name=str(account_raw.get("name", "Primary")),
            token_env=str(token_env),
            user_id=int(account_raw["user_id"]) if account_raw.get("user_id") is not None else None,
        ),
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
            max_collection_items=int(max_collection_items_raw) if max_collection_items_raw is not None else None,
            publish_home=bool(settings_raw.get("publish_home", False)),
        ),
        ordering=OrderingConfig(default=ordering_default, custom=ordering_raw.get("custom", {}) or {}),
        logging=LoggingConfig(
            level=str(logging_raw.get("level", "INFO")).upper(),
            directory=str(logging_raw.get("directory", "/app/logs")),
            retention_days=int(logging_raw.get("retention_days", 30)),
        ),
    )


def load_secrets(config: AppConfig) -> tuple[str, str | None]:
    plex_token = _required_env(config.account.token_env)
    secret = os.getenv(config.webhook.secret_env)
    return plex_token, secret
