"""Secret-masked settings read/update and external connectivity test endpoints."""

from __future__ import annotations

import copy
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ValidationError

from backend.api.deps import AppState, get_state, reconfigure_state
from backend.core.config import AppConfig, is_masked_value, save_yaml_config
from backend.scanner.llm_parser import is_gemini_native

router = APIRouter(prefix="/api", tags=["settings"])

_SECRET_PATHS: tuple[tuple[str, str], ...] = (
    ("providers", "tmdb_read_token"),
    ("providers", "tmdb_api_key"),
    ("providers", "imvdb_api_key"),
    ("jellyfin", "api_key"),
    ("navidrome", "password"),
    ("llm", "api_key"),
)


class ConnectivityTestRequest(BaseModel):
    """Target integration to test from the Settings panel."""

    target: Literal["jellyfin", "navidrome", "tmdb", "proxy", "llm"]


def _merge_settings_preserving_secrets(
    incoming: dict[str, Any],
    current: AppConfig,
) -> dict[str, Any]:
    base = current.model_dump(mode="json")
    for section, val in incoming.items():
        if section in {
            "providers",
            "jellyfin",
            "navidrome",
            "music",
            "llm",
            "thresholds",
            "libraries",
        } and isinstance(val, dict):
            existing_sec = base.get(section)
            if isinstance(existing_sec, dict):
                merged_sec = copy.deepcopy(existing_sec)
                merged_sec.update(val)
                base[section] = merged_sec
            else:
                base[section] = val
        else:
            base[section] = val

    current_dump = current.model_dump(mode="json")
    for sec, field in _SECRET_PATHS:
        sec_obj = base.get(sec)
        if not isinstance(sec_obj, dict):
            continue
        candidate = sec_obj.get(field)
        if is_masked_value(candidate):
            sec_obj[field] = current_dump.get(sec, {}).get(field, "")
        elif candidate is None:
            sec_obj[field] = ""
    return base


def _persist_db_settings(state: AppState, new_config: AppConfig) -> None:
    dumped = new_config.model_dump(mode="json")
    secret_lookup = set(_SECRET_PATHS)
    for key in (
        "drives",
        "libraries",
        "proxy_url",
        "thresholds",
        "port",
        "scan_interval_minutes",
        "cleanup_orphans_on_sync",
    ):
        state.db.set_setting(key, dumped[key], is_secret=False)

    for sec in ("providers", "jellyfin", "navidrome", "music", "llm"):
        sec_data = dumped.get(sec, {})
        if isinstance(sec_data, dict):
            for field, val in sec_data.items():
                is_sec = (sec, field) in secret_lookup
                state.db.set_setting(f"{sec}.{field}", val, is_secret=is_sec)


@router.get("/settings")
async def get_settings(state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Return active configuration with all API keys and tokens safely masked."""
    return state.config.to_masked_dict()


@router.put("/settings")
async def update_settings(
    payload: dict[str, Any],
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Validate, persist, and hot-reload settings while preserving unchanged masked secrets."""
    merged = _merge_settings_preserving_secrets(payload, state.config)
    try:
        new_config = AppConfig.model_validate(merged)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=exc.errors(),
        ) from exc

    _persist_db_settings(state, new_config)
    if state.yaml_path is not None:
        save_yaml_config(new_config, state.yaml_path)

    await reconfigure_state(state, new_config)
    return new_config.to_masked_dict()


@router.post("/settings/test")
async def test_connectivity(
    body: ConnectivityTestRequest,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Test live connectivity for Jellyfin 12.4, TMDB, HTTP proxy, or optional LLM."""
    cfg = state.config
    if body.target == "jellyfin":
        if not state.orchestrator.jellyfin.configured:
            return {"target": "jellyfin", "ok": False, "detail": "Jellyfin URL 或 API Key 未配置"}
        jf = await state.orchestrator.jellyfin.health_check()
        detail = (
            f"Jellyfin {jf.version or ''} ({jf.server_name or 'connected'})".strip()
            if jf.ok
            else (jf.error or "连接失败")
        )
        return {"target": "jellyfin", "ok": jf.ok, "detail": detail}

    if body.target == "navidrome":
        if not state.orchestrator.navidrome.configured:
            return {"target": "navidrome", "ok": False, "detail": "Navidrome URL 或账号密码未配置"}
        nv = await state.orchestrator.navidrome.health_check()
        detail = (
            f"Navidrome {nv.server_version or ''} ({nv.type or 'connected'})".strip()
            if nv.ok
            else (nv.error or "连接失败")
        )
        return {"target": "navidrome", "ok": nv.ok, "detail": detail}

    if body.target == "tmdb":
        read_tok = cfg.providers.tmdb_read_token.strip()
        api_key = cfg.providers.tmdb_api_key.strip()
        if not read_tok and not api_key:
            return {"target": "tmdb", "ok": False, "detail": "TMDB Read Token / API Key 未配置"}
        headers: dict[str, str] = {}
        params: dict[str, str] = {}
        if read_tok:
            headers["Authorization"] = f"Bearer {read_tok}"
        else:
            params["api_key"] = api_key
        try:
            resp = await state.orchestrator.http_client._client.get(
                "https://api.themoviedb.org/3/configuration",
                headers=headers,
                params=params,
            )
            ok = resp.status_code == 200
            return {
                "target": "tmdb",
                "ok": ok,
                "detail": "TMDB 连接正常" if ok else f"TMDB 返回 HTTP {resp.status_code}",
            }
        except httpx.HTTPError as exc:
            return {"target": "tmdb", "ok": False, "detail": f"网络错误: {type(exc).__name__}"}

    if body.target == "proxy":
        if not cfg.proxy_url:
            return {"target": "proxy", "ok": False, "detail": "未配置代理地址"}
        try:
            resp = await state.orchestrator.http_client._client.get(
                "https://itunes.apple.com/search",
                params={"term": "KAF", "limit": 1},
            )
            ok = resp.status_code < 400
            return {
                "target": "proxy",
                "ok": ok,
                "detail": "代理访问外部网络正常" if ok else f"HTTP {resp.status_code}",
            }
        except httpx.HTTPError as exc:
            return {"target": "proxy", "ok": False, "detail": f"代理失败: {type(exc).__name__}"}

    # target == "llm"
    if not cfg.llm.enabled:
        return {"target": "llm", "ok": False, "detail": "LLM 兜底解析当前处于关闭状态"}
    if not cfg.llm.api_key.strip():
        return {"target": "llm", "ok": False, "detail": "LLM API Key 未配置"}
    base_url = cfg.llm.base_url.rstrip("/")
    try:
        if is_gemini_native(cfg.llm.provider, base_url):
            gemini_base = base_url[:-7] if base_url.lower().endswith("/openai") else base_url
            resp = await state.orchestrator.http_client._client.get(
                f"{gemini_base}/models",
                params={"pageSize": 1000},
                headers={"x-goog-api-key": cfg.llm.api_key.strip()},
            )
            if resp.status_code >= 400:
                return {
                    "target": "llm",
                    "ok": False,
                    "detail": f"Gemini 返回 HTTP {resp.status_code}",
                }
            payload = resp.json() if resp.content else {}
            raw_models = payload.get("models") if isinstance(payload, dict) else []
            available: list[str] = []
            display_map: dict[str, str] = {}
            for m in raw_models or []:
                if not isinstance(m, dict) or not m.get("name"):
                    continue
                mid = str(m["name"]).removeprefix("models/")
                available.append(mid)
                disp = str(m.get("displayName") or "").strip().lower()
                if disp:
                    display_map[disp] = mid
            model = cfg.llm.model.strip().removeprefix("models/")
            if available and model not in available:
                matched_id = display_map.get(cfg.llm.model.strip().lower())
                ranked = sorted(
                    available,
                    key=lambda name: (
                        name != matched_id,
                        "gemini" not in name.lower(),
                        "flash" not in name.lower(),
                        name,
                    ),
                )[:5]
                return {
                    "target": "llm",
                    "ok": False,
                    "detail": (
                        f"API Key 认证成功，但模型 '{cfg.llm.model}' 不可用；可用示例: {', '.join(ranked)}"
                    ),
                }
            return {"target": "llm", "ok": True, "detail": f"Gemini 接口可用 ({model or 'connected'})"}

        headers = {"Authorization": f"Bearer {cfg.llm.api_key.strip()}"}
        resp = await state.orchestrator.http_client._client.get(f"{base_url}/models", headers=headers)
        ok = resp.status_code < 400
        return {
            "target": "llm",
            "ok": ok,
            "detail": f"LLM 接口可用 ({cfg.llm.model})" if ok else f"LLM 返回 HTTP {resp.status_code}",
        }
    except httpx.HTTPError as exc:
        return {"target": "llm", "ok": False, "detail": f"连接失败: {type(exc).__name__}"}
