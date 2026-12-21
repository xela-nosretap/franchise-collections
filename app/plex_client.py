from __future__ import annotations

from plexapi.server import PlexServer

from .config import AppConfig


class PlexAccountNotFound(ValueError):
    """A configured account is absent from the Plex account directory."""


def connect(config: AppConfig, token: str) -> PlexServer:
    return PlexServer(config.plex.url, token=token, timeout=15)


def account_directory(server: PlexServer):
    return {int(user.id): user for user in server.myPlexAccount().users() if user.id is not None}


def for_account(server: PlexServer, user_id: int, plex_user_id: int | None = None, users=None) -> PlexServer:
    # Plex uses account ID 1 for the server owner in webhook payloads.
    if user_id == 1:
        return server
    lookup_id = plex_user_id if plex_user_id is not None else user_id
    if users is None:
        users = account_directory(server)
    user = users.get(lookup_id)
    if user is None:
        raise PlexAccountNotFound(
            f"Plex account ID {lookup_id} is absent from PLEX ACCOUNT DIRECTORY; "
            "verify user_id (or optional plex_user_id) against the directory and restart after correcting config"
        )
    # Passing the resolved user also supports managed users without an email.
    user_server = server.switchUser(user)
    if not getattr(user_server, "_token", None):
        raise ValueError(f"Plex did not provide a server session for account {user_id}")
    return user_server


def get_movie_section(server: PlexServer, config: AppConfig):
    section = server.library.sectionByID(config.plex.library_id) if config.plex.library_id is not None else server.library.section(config.plex.library)
    if getattr(section, "type", None) != "movie":
        raise ValueError(f"Configured library {config.plex.library!r} is not a Movies library")
    return section
