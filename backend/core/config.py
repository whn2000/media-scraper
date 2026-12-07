"""Application configuration loading, precedence merging, and secret masking."""

from __future__ import annotations

import copy
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from backend.core.models import MediaCategory


class LibraryConfig(BaseModel):
    """Source/target directory layout and Jellyfin library name for one category."""

    source_rel: str
    target_rel: str
    jellyfin_library_name: str


class ProvidersConfig(BaseModel):
    """Online metadata provider settings and credentials."""

    tmdb_read_token: str = ""
    tmdb_api_key: str = ""
    imvdb_api_key: str = ""
    tmdb_languages: list[str] = Field(default_factory=lambda: ["zh-CN", "zh-HK", "en-US", "ja-JP"])
    cache_ttl_days: int = 30


class JellyfinConfig(BaseModel):
    """Jellyfin 12.4+ API connectivity settings."""

    url: str = ""
    api_key: str = ""
    refresh_after_sync: bool = True


class LLMConfig(BaseModel):
    """Optional LLM fallback parser configuration."""

    enabled: bool = False
    provider: Literal["openai_compatible", "gemini"] = "openai_compatible"
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = "gpt-4o-mini"


class ThresholdsConfig(BaseModel):
    """Confidence and cross-category classification thresholds."""

    auto_approve_score: float = 0.85
    concert_duration_min_sec: int = 1080


def _default_libraries() -> dict[str, LibraryConfig]:
    return {
        MediaCategory.BD.value: LibraryConfig(
            source_rel="bd",
            target_rel="link/bd",
            jellyfin_library_name="BD原盘",
        ),
        MediaCategory.CONCERTS.value: LibraryConfig(
            source_rel="media/live",
            target_rel="link/concerts",
            jellyfin_library_name="演唱会",
        ),
        MediaCategory.MV.value: LibraryConfig(
            source_rel="mv",
            target_rel="link/mv",
            jellyfin_library_name="MV",
        ),
    }


def mask_secret(value: str | None) -> str:
    """Mask sensitive tokens while keeping at most the last 4 characters visible."""
    if not value:
        return ""
    if len(value) <= 4:
        return "***"
    return f"***{value[-4:]}"


def is_masked_value(value: str | None) -> bool:
    """Return True if a value looks like a masked placeholder emitted by mask_secret."""
    return bool(value and value.startswith("***"))


class AppConfig(BaseModel):
    """Top-level validated application configuration."""

    drives: list[str] = Field(default_factory=lambda: ["/mnt/hc620", "/mnt/hc6202"])
    libraries: dict[str, LibraryConfig] = Field(default_factory=_default_libraries)
    proxy_url: str | None = None
    providers: ProvidersConfig = Field(default_factory=ProvidersConfig)
    jellyfin: JellyfinConfig = Field(default_factory=JellyfinConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    thresholds: ThresholdsConfig = Field(default_factory=ThresholdsConfig)
    data_dir: Path = Path("./data")
    port: int = 8765
    scan_interval_minutes: int = 0
    cleanup_orphans_on_sync: bool = False

    @property
    def db_path(self) -> Path:
        """Return the SQLite database file path under data_dir."""
        return self.data_dir / "media_scraper.db"

    def get_library(self, category: MediaCategory | str) -> LibraryConfig:
        """Return library configuration for a category."""
        key = category.value if isinstance(category, MediaCategory) else str(category)
        if key not in self.libraries:
            raise KeyError(f"Unknown library category: {key}")
        return self.libraries[key]

    def to_masked_dict(self) -> dict[str, Any]:
        """Serialize configuration with all secret fields safely masked."""
        data = self.model_dump(mode="json")
        data["providers"]["tmdb_read_token"] = mask_secret(self.providers.tmdb_read_token)
        data["providers"]["tmdb_api_key"] = mask_secret(self.providers.tmdb_api_key)
        data["providers"]["imvdb_api_key"] = mask_secret(self.providers.imvdb_api_key)
        data["jellyfin"]["api_key"] = mask_secret(self.jellyfin.api_key)
        data["llm"]["api_key"] = mask_secret(self.llm.api_key)
        return data


def _deep_merge(base: dict[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, val in override.items():
        if "." in key:
            parts = key.split(".")
            cursor = merged
            for part in parts[:-1]:
                node = cursor.get(part)
                if not isinstance(node, dict):
                    node = {}
                    cursor[part] = node
                cursor = node
            cursor[parts[-1]] = copy.deepcopy(val)
            continue
        if isinstance(val, Mapping) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def _parse_bool(raw: str) -> bool:
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_csv(raw: str) -> list[str]:
    return [part.strip() for part in raw.split(",") if part.strip()]


def _env_overrides(env: Mapping[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    str_mappings = {
        "MS_PROXY_URL": "proxy_url",
        "MS_DATA_DIR": "data_dir",
        "MS_TMDB_READ_TOKEN": "providers.tmdb_read_token",
        "MS_TMDB_API_KEY": "providers.tmdb_api_key",
        "MS_IMVDB_API_KEY": "providers.imvdb_api_key",
        "MS_JELLYFIN_URL": "jellyfin.url",
        "MS_JELLYFIN_API_KEY": "jellyfin.api_key",
        "MS_LLM_PROVIDER": "llm.provider",
        "MS_LLM_BASE_URL": "llm.base_url",
        "MS_LLM_API_KEY": "llm.api_key",
        "MS_LLM_MODEL": "llm.model",
    }
    int_mappings = {
        "MS_PORT": "port",
        "MS_CACHE_TTL_DAYS": "providers.cache_ttl_days",
        "MS_SCAN_INTERVAL_MINUTES": "scan_interval_minutes",
        "MS_CONCERT_DURATION_MIN_SEC": "thresholds.concert_duration_min_sec",
    }
    bool_mappings = {
        "MS_JELLYFIN_REFRESH_AFTER_SYNC": "jellyfin.refresh_after_sync",
        "MS_LLM_ENABLED": "llm.enabled",
        "MS_CLEANUP_ORPHANS_ON_SYNC": "cleanup_orphans_on_sync",
    }

    for env_key, dotted_key in str_mappings.items():
        if env_key in env:
            val = env[env_key]
            out[dotted_key] = val if (val or env_key != "MS_PROXY_URL") else None
    for env_key, dotted_key in int_mappings.items():
        if env_key in env and env[env_key].strip():
            out[dotted_key] = int(env[env_key])
    for env_key, dotted_key in bool_mappings.items():
        if env_key in env and env[env_key].strip():
            out[dotted_key] = _parse_bool(env[env_key])
    if "MS_AUTO_APPROVE_SCORE" in env and env["MS_AUTO_APPROVE_SCORE"].strip():
        out["thresholds.auto_approve_score"] = float(env["MS_AUTO_APPROVE_SCORE"])
    if "MS_DRIVES" in env:
        out["drives"] = _parse_csv(env["MS_DRIVES"])
    if "MS_TMDB_LANGUAGES" in env:
        out["providers.tmdb_languages"] = _parse_csv(env["MS_TMDB_LANGUAGES"])
    return out


def load_config(
    yaml_path: Path | None = None,
    db_settings: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> AppConfig:
    """Load AppConfig merging defaults < YAML < DB settings < MS_* env vars."""
    merged: dict[str, Any] = AppConfig().model_dump(mode="json")

    if yaml_path is not None and yaml_path.is_file():
        loaded = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        if isinstance(loaded, Mapping):
            merged = _deep_merge(merged, loaded)

    if db_settings:
        merged = _deep_merge(merged, db_settings)

    env_map = os.environ if env is None else env
    env_data = _env_overrides(env_map)
    if env_data:
        merged = _deep_merge(merged, env_data)

    return AppConfig.model_validate(merged)


def save_yaml_config(config: AppConfig, yaml_path: Path) -> None:
    """Persist AppConfig cleanly to a YAML file."""
    yaml_path.parent.mkdir(parents=True, exist_ok=True)
    payload = config.model_dump(mode="json")
    yaml_path.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
