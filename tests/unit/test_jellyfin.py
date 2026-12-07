"""Unit tests for Jellyfin 12.4+ API client authentication and refresh calls."""

from __future__ import annotations

import httpx
import pytest
import respx

from backend.output.jellyfin import JellyfinClient


@pytest.mark.asyncio
async def test_jellyfin_client_uses_mediabrowser_token_only() -> None:
    client = JellyfinClient(base_url="http://127.0.0.1:8097", api_key="test-jf-key")
    with respx.mock(assert_all_called=True) as mock_http:
        health_route = mock_http.get("http://127.0.0.1:8097/System/Info").mock(
            return_value=httpx.Response(200, json={"Version": "12.4.0", "ServerName": "Test-NAS"})
        )
        libs_route = mock_http.get("http://127.0.0.1:8097/Library/VirtualFolders").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "Name": "BD原盘",
                        "ItemId": "id-bd",
                        "CollectionType": "movies",
                        "Locations": ["/mnt/storage/link/bd"],
                    },
                    {
                        "Name": "演唱会",
                        "ItemId": "id-live",
                        "CollectionType": "movies",
                        "Locations": ["/mnt/storage/link/concerts"],
                    },
                    {
                        "Name": "MV",
                        "ItemId": "id-mv",
                        "CollectionType": "musicvideos",
                        "Locations": ["/mnt/storage/link/mv"],
                    },
                ],
            )
        )
        refresh_route = mock_http.post("http://127.0.0.1:8097/Items/id-live/Refresh").mock(
            return_value=httpx.Response(204)
        )
        updated_route = mock_http.post("http://127.0.0.1:8097/Library/Media/Updated").mock(
            return_value=httpx.Response(204)
        )

        status = await client.health_check()
        assert status.ok is True
        assert status.version == "12.4.0"

        ok_refresh = await client.refresh_library("演唱会")
        assert ok_refresh is True

        ok_notify = await client.notify_media_updated(["/mnt/storage/link/concerts/Concert (2024)"])
        assert ok_notify is True

        for route in (health_route, libs_route, refresh_route, updated_route):
            for call in route.calls:
                auth = call.request.headers.get("authorization", "")
                assert auth == 'MediaBrowser Token="test-jf-key"'
                assert "x-emby-token" not in call.request.headers

    await client.aclose()


@pytest.mark.asyncio
async def test_should_bypass_proxy_for_local_lan_tailscale_and_docker_hosts() -> None:
    from backend.output.jellyfin import should_bypass_proxy

    for url in (
        "http://192.168.1.100:8097",
        "http://127.0.0.1:8097",
        "http://localhost:8097",
        "http://host.docker.internal:8097",
        "http://100.64.0.10:8097",
        "http://10.0.0.5:8097",
        "http://jellyfin:8097",
        "http://nas.local:8097",
    ):
        assert should_bypass_proxy(url) is True

    assert should_bypass_proxy("https://jf.example.com") is False


@pytest.mark.asyncio
async def test_jellyfin_client_bypasses_proxy_for_lan_url() -> None:
    lan_client = JellyfinClient(
        "http://192.168.1.100:8097",
        "test-key",
        proxy_url="http://host.docker.internal:20171",
    )
    assert lan_client.effective_proxy is None
    await lan_client.aclose()

    ext_client = JellyfinClient(
        "https://jf.example.com",
        "test-key",
        proxy_url="http://host.docker.internal:20171",
    )
    assert ext_client.effective_proxy == "http://host.docker.internal:20171"
    await ext_client.aclose()
