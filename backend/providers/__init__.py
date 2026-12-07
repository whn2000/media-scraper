"""Pluggable metadata providers, caching HTTP client, and confidence aggregator."""

from backend.providers.aggregator import MetadataAggregator, normalize_tokens, score_candidate
from backend.providers.base import BaseProvider, MetadataCandidate, MetadataRecord, SearchQuery
from backend.providers.http_client import DEFAULT_MIN_INTERVALS, ProviderHttpClient
from backend.providers.imvdb import IMVDbProvider
from backend.providers.itunes import ITunesProvider
from backend.providers.local_art import extract_local_artwork
from backend.providers.musicbrainz import MusicBrainzProvider
from backend.providers.tmdb import TMDBProvider
from backend.providers.vgmdb import VGMdbProvider

__all__ = [
    "BaseProvider",
    "DEFAULT_MIN_INTERVALS",
    "IMVDbProvider",
    "ITunesProvider",
    "MetadataAggregator",
    "MetadataCandidate",
    "MetadataRecord",
    "MusicBrainzProvider",
    "ProviderHttpClient",
    "SearchQuery",
    "TMDBProvider",
    "VGMdbProvider",
    "extract_local_artwork",
    "normalize_tokens",
    "score_candidate",
]
