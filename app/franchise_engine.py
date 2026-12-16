from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from .ordering import order_movies


@dataclass(frozen=True)
class Recommendation:
    collection: str
    movie: Any


def choose_recommendation(collection_name: str, movies: Iterable[Any], watched: dict[str, bool], mode: str = "release_date", custom: list[Any] | None = None) -> Recommendation | None:
    ordered = order_movies(list(movies), mode, custom)
    if not ordered:
        return None
    keys = [str(getattr(item, "ratingKey", "")) for item in ordered]
    if not any(watched.get(key, False) for key in keys):
        return None
    next_movie = next((item for item, key in zip(ordered, keys) if not watched.get(key, False)), None)
    return Recommendation(collection=collection_name, movie=next_movie) if next_movie is not None else None


def calculate_recommendations(collections: Iterable[tuple[str, list[Any], dict[str, bool], str, list[Any] | None]]) -> list[Recommendation]:
    recommendations = []
    for name, movies, watched, mode, custom in collections:
        result = choose_recommendation(name, movies, watched, mode, custom)
        if result is not None:
            recommendations.append(result)
    return recommendations
