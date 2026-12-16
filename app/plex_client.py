from __future__ import annotations

from plexapi.server import PlexServer

from .config import AppConfig


def connect(config: AppConfig, token: str) -> PlexServer:
    return PlexServer(config.plex.url, token=token, timeout=15)


def get_movie_section(server: PlexServer, config: AppConfig):
    section = server.library.sectionByID(config.plex.library_id) if config.plex.library_id is not None else server.library.section(config.plex.library)
    if getattr(section, "type", None) != "movie":
        raise ValueError(f"Configured library {config.plex.library!r} is not a Movies library")
    return section
