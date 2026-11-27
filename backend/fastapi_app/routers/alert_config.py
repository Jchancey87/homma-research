"""
fastapi_app/routers/alert_config.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
GET and PUT endpoints for dynamic alert configurations and scoring.
"""
from __future__ import annotations

import logging
import asyncpg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..db import get_db
from fastapi_app.db.alert_config import (
    fetch_alert_configs,
    update_alert_config,
    fetch_alert_scoring_configs,
    update_alert_scoring_config
)
from services.alert_config_service import (
    get_global_alert_config,
    save_alert_config,
    set_alerts_disabled,
)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/alert-config", tags=["alert-config"])


class KillSwitchPayload(BaseModel):
    alerts_disabled: bool


@router.get("")
async def get_config(db: asyncpg.Connection = Depends(get_db)):
    """Fetch the active global alert configurations as a list of dicts."""
    return await fetch_alert_configs(db)


@router.get("/global")
async def get_global_config(db: asyncpg.Connection = Depends(get_db)):
    """Fetch the full global alert configuration dict for /alert-config UI."""
    return await get_global_alert_config(db)


@router.put("/global")
async def update_global_config(data: dict, db: asyncpg.Connection = Depends(get_db)):
    """Persist the full global alert configuration dict."""
    success = await save_alert_config(db, data)
    if not success:
        raise HTTPException(status_code=500, detail="Failed to save global configuration")
    return {"status": "success", "config": await get_global_alert_config(db)}


@router.get("/kill-switch")
async def get_kill_switch(db: asyncpg.Connection = Depends(get_db)):
    """Fetch the current runtime ALERTS_DISABLED kill-switch state."""
    cfg = await get_global_alert_config(db)
    return {"alerts_disabled": bool(cfg["alerts_disabled"])}


@router.put("/kill-switch")
async def update_kill_switch(payload: KillSwitchPayload, db: asyncpg.Connection = Depends(get_db)):
    """Toggle the runtime ALERTS_DISABLED kill-switch without restarting services."""
    try:
        res = await set_alerts_disabled(db, payload.alerts_disabled)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"status": "success", "alerts_disabled": bool(res["alerts_disabled"])}

@router.put("")
async def update_config(data: dict, db: asyncpg.Connection = Depends(get_db)):
    """Update a specific alert type's settings."""
    alert_type = data.get("alert_type")
    if not alert_type:
        raise HTTPException(status_code=400, detail="Missing alert_type parameter")
    success = await update_alert_config(db, alert_type, data)
    if not success:
        raise HTTPException(status_code=500, detail="Failed to save configuration")
    return {"status": "success"}

@router.get("/scoring")
async def get_scoring_config(db: asyncpg.Connection = Depends(get_db)):
    """Fetch the active scoring weights and thresholds."""
    return await fetch_alert_scoring_configs(db)

@router.put("/scoring")
async def update_scoring(data: dict, db: asyncpg.Connection = Depends(get_db)):
    """Update a specific scoring weight or threshold parameter."""
    key = data.get("key")
    value = data.get("value")
    if key is None or value is None:
        raise HTTPException(status_code=400, detail="Missing key or value parameter")
    success = await update_alert_scoring_config(db, key, value)
    if not success:
        raise HTTPException(status_code=500, detail="Failed to save scoring configuration")
    return {"status": "success"}
