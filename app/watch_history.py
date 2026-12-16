from __future__ import annotations

from typing import Any


def watched_by_configured_account(item: Any) -> bool:
    """Read Plex's viewed state from an item fetched in the configured token context.

    The Plex session token is selected when connecting the PlexServer. PlexAPI's
    isWatched property is session scoped; this function deliberately does not
    infer state from owner history or webhook playback progress.
    """
    return bool(item.isWatched)
