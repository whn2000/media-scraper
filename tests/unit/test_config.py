"""Unit tests for configuration loading, precedence, and secret masking."""

from __future__ import annotations

from pathlib import Path

from backend.core.config import AppConfig, load_config, mask_secret, save_yaml_config


def test_default_app_config_matches_spec() -> None:
    cfg = AppConfig()
    assert cfg.drives == ["/mnt/hc620", "/mnt/hc6202"]
    assert cfg.libraries["bd"].source_rel == "bd"
    assert cfg.libraries["bd"].target_rel == "link/bd"
    assert cfg.libraries["bd"].jellyfin_library_name == "BD原盘"
    assert cfg.libraries["concerts"].source_rel == "media/live"
    assert cfg.libraries["concerts"].target_rel == "link/concerts"
    assert cfg.libraries["concerts"].jellyfin_library_name == "演唱会"
    assert cfg.libraries["mv"].source_rel == "mv"
    assert cfg.libraries["mv"].target_rel == "link/mv"
    assert cfg.libraries["mv"].jellyfin_library_name == "MV"
    assert cfg.port == 8765
    assert cfg.llm.enabled is False
    assert cfg.thresholds.auto_approve_score == 0.85
    assert cfg.thresholds.concert_duration_min_sec == 1080
    assert cfg.cleanup_orphans_on_sync is False


def test_load_config_example_yaml() -> None:
    example_path = Path(__file__).resolve().parents[2] / "config.example.yaml"
    cfg = load_config(yaml_path=example_path, env={})
    assert cfg.proxy_url == "http://127.0.0.1:20171"
    assert cfg.providers.tmdb_languages == ["zh-CN", "zh-HK", "en-US", "ja-JP"]
    assert cfg.jellyfin.url == "http://127.0.0.1:8097"


def test_config_precedence_env_over_db_over_yaml(tmp_path: Path) -> None:
    yaml_path = tmp_path / "config.yaml"
    yaml_path.write_text(
        """
drives:
  - "/tmp/drive1"
proxy_url: "http://127.0.0.1:1080"
port: 9000
providers:
  tmdb_read_token: "yaml-token-1234"
jellyfin:
  url: "http://127.0.0.1:8096"
  api_key: "yaml-jf-abcd"
""".strip(),
        encoding="utf-8",
    )

    db_settings = {
        "proxy_url": "http://127.0.0.1:20171",
        "providers.tmdb_read_token": "db-token-5678",
        "llm.enabled": True,
    }
    env = {
        "MS_PROXY_URL": "socks5://127.0.0.1:20170",
        "MS_JELLYFIN_API_KEY": "env-jf-secret-9999",
        "MS_PORT": "8766",
        "MS_DATA_DIR": str(tmp_path / "custom_data"),
        "MS_DRIVES": "/mnt/d1, /mnt/d2",
    }

    cfg = load_config(yaml_path=yaml_path, db_settings=db_settings, env=env)
    assert cfg.drives == ["/mnt/d1", "/mnt/d2"]
    assert cfg.proxy_url == "socks5://127.0.0.1:20170"
    assert cfg.providers.tmdb_read_token == "db-token-5678"
    assert cfg.jellyfin.api_key == "env-jf-secret-9999"
    assert cfg.llm.enabled is True
    assert cfg.port == 8766
    assert cfg.data_dir == tmp_path / "custom_data"


def test_secret_masking_and_save_yaml(tmp_path: Path) -> None:
    assert mask_secret("") == ""
    assert mask_secret(None) == ""
    assert mask_secret("abc") == "***"
    assert mask_secret("super-secret-token-4321") == "***4321"

    cfg = AppConfig(
        proxy_url="http://127.0.0.1:20171",
        data_dir=tmp_path / "data",
    )
    cfg.providers.tmdb_read_token = "secret-tmdb-9876"
    cfg.providers.tmdb_api_key = "secret-v3-5555"
    cfg.providers.imvdb_api_key = "secret-imvdb-1111"
    cfg.jellyfin.api_key = "secret-jf-2222"
    cfg.llm.api_key = "secret-llm-3333"

    masked = cfg.to_masked_dict()
    assert masked["providers"]["tmdb_read_token"] == "***9876"
    assert masked["providers"]["tmdb_api_key"] == "***5555"
    assert masked["providers"]["imvdb_api_key"] == "***1111"
    assert masked["jellyfin"]["api_key"] == "***2222"
    assert masked["llm"]["api_key"] == "***3333"
    assert "secret-tmdb-9876" not in str(masked)

    out_yaml = tmp_path / "saved.yaml"
    save_yaml_config(cfg, out_yaml)
    reloaded = load_config(yaml_path=out_yaml, env={})
    assert reloaded.providers.tmdb_read_token == "secret-tmdb-9876"
    assert reloaded.data_dir == tmp_path / "data"
