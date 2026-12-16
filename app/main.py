from __future__ import annotations

import logging
import os

import uvicorn

from .api import create_app
from .config import load_config, load_secrets
from .logging_config import configure_logging


def build_app():
    config = load_config(os.getenv("CONFIG_PATH", "/app/config.yaml"))
    configure_logging(config.logging)
    plex_token, webhook_secret = load_secrets(config)
    if not webhook_secret:
        logging.getLogger(__name__).warning("WEBHOOK_SECRET is unset; webhook and manual refresh endpoints will reject requests")
    return create_app(config, plex_token, webhook_secret), config


app, _config = build_app()


if __name__ == "__main__":
    uvicorn.run("app.main:app", host=_config.webhook.host, port=_config.webhook.port, access_log=False)
