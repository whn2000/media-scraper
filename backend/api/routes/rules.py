"""Artist alias dictionary and persistent manual override management routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from backend.api.deps import AppState, get_state

router = APIRouter(prefix="/api", tags=["rules"])


class AliasCreateRequest(BaseModel):
    """Create or update an artist alias mapping."""

    alias: str = Field(min_length=1, max_length=120)
    canonical_name: str = Field(min_length=1, max_length=120)
    note: str | None = Field(default=None, max_length=240)


@router.get("/aliases")
async def list_aliases(state: AppState = Depends(get_state)) -> list[dict[str, Any]]:
    """Return all saved artist alias -> canonical name mappings."""
    return [row.model_dump(mode="json") for row in state.db.list_aliases()]


@router.post("/aliases")
async def create_or_update_alias(
    body: AliasCreateRequest,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Create or update an artist alias entry."""
    rec = state.db.upsert_alias(
        body.alias.strip(),
        body.canonical_name.strip(),
        note=body.note.strip() if body.note else None,
    )
    return rec.model_dump(mode="json")


@router.delete("/aliases/{alias_id}")
async def delete_alias(
    alias_id: int,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Delete an artist alias by numeric ID."""
    deleted = state.db.delete_alias(alias_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Alias not found")
    return {"deleted": True, "id": alias_id}


@router.get("/overrides")
async def list_overrides(state: AppState = Depends(get_state)) -> list[dict[str, Any]]:
    """Return all saved manual review and ignore overrides."""
    return [row.model_dump(mode="json") for row in state.db.list_overrides()]


@router.delete("/overrides/{source_key:path}")
async def delete_override(
    source_key: str,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Delete a saved manual override by its source_key."""
    deleted = state.db.delete_override(source_key)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Override not found")
    return {"deleted": True, "source_key": source_key}
