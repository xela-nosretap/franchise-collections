from __future__ import annotations

import logging
import os

import uvicorn

from .api import create_app
from .config import load_config, load_secrets
from .logging_config import configure_logging


def build_app():
    config = load_config(os.getenv("CONFIG_PATH", "/app/config.yaml"))
    plex_token, webhook_secret = load_secrets(config)
    configure_logging(config.logging, secrets=(plex_token, webhook_secret))
    if not webhook_secret:
        logging.getLogger(__name__).warning("WEBHOOK_SECRET is unset; webhook and manual refresh endpoints will reject requests")
    return create_app(config, plex_token, webhook_secret), config


def create_application():
    app, _ = build_app()
    return app


if __name__ == "__main__":
    app, config = build_app()
    uvicorn.run(app, host=config.webhook.host, port=config.webhook.port, access_log=False)
