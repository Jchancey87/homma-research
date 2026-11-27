"""
WebSocket endpoint for real-time alert, quote, screener snapshot, market breadth,
and LLM job status streaming.

Subscribes to Redis Pub/Sub channels:
  - screener:alerts     (breakout alerts + MTF_SCANNER_UPDATE)
  - screener:quotes     (Level 1 quote ticks)
  - screener:snapshots  (live gainer screener snapshots)
  - market:breadth      (breadth_update, command_summary_update, momentum_breadth_update)
  - llm:jobs            (llm_job_update status/output pushes)
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Set

import redis.asyncio as aioredis
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from services.quote_schema import parse_redis_quote, serialize_ws_quote
from services.redis_cache import get_redis_url
from .security import authenticate_websocket

logger = logging.getLogger(__name__)

router = APIRouter()

# Connected WebSocket clients
connected_clients: Set[WebSocket] = set()

# Background task references
redis_subscriber_task = None
snapshot_broadcaster_task = None

_REDIS_CHANNELS = (
    "screener:alerts",
    "screener:quotes",
    "screener:snapshots",
    "market:breadth",
    "llm:jobs",
)


async def broadcast_text(payload: str) -> None:
    """Broadcast a JSON string to all connected WebSocket clients."""
    if not connected_clients:
        return
    disconnected: Set[WebSocket] = set()
    for client in list(connected_clients):
        try:
            await client.send_text(payload)
        except Exception:
            disconnected.add(client)
    if disconnected:
        connected_clients.difference_update(disconnected)


async def broadcast_json(data: dict) -> None:
    """Serialize dict and broadcast to all connected WebSocket clients."""
    if not connected_clients:
        return
    await broadcast_text(json.dumps(data, default=str))


async def redis_subscriber():
    """Subscribe to Redis Pub/Sub channels and broadcast to WebSocket clients."""
    try:
        redis = aioredis.from_url(
            get_redis_url(),
            decode_responses=True,
        )
        pubsub = redis.pubsub()
        await pubsub.subscribe(*_REDIS_CHANNELS)

        logger.info("Redis subscriber started for channels: %s", ", ".join(_REDIS_CHANNELS))

        async for message in pubsub.listen():
            if message["type"] != "message":
                continue

            channel = message["channel"]
            raw_data = message["data"]

            try:
                parsed_data = json.loads(raw_data)
                payload = None

                if channel == "screener:alerts":
                    if isinstance(parsed_data, dict) and parsed_data.get("type") == "MTF_SCANNER_UPDATE":
                        try:
                            from services.market_service import set_mtf_scanner_state
                            set_mtf_scanner_state(parsed_data.get("in_play", []))
                        except Exception as mtf_err:
                            logger.warning("Failed to update MTF scanner state in market_service: %s", mtf_err)
                        payload = json.dumps(parsed_data)
                    else:
                        msg_dict = {"type": "alert", "data": parsed_data}
                        if isinstance(parsed_data, dict):
                            if "symbol" in parsed_data:
                                msg_dict["symbol"] = parsed_data["symbol"]
                            if "alert_type" in parsed_data:
                                msg_dict["alert_type"] = parsed_data["alert_type"]
                        payload = json.dumps(msg_dict)

                elif channel == "screener:quotes":
                    if isinstance(parsed_data, dict):
                        try:
                            tick = parse_redis_quote(parsed_data)
                            payload = json.dumps(serialize_ws_quote(tick))
                        except ValueError as e:
                            logger.warning("Invalid quote tick: %s", e)

                elif channel == "screener:snapshots":
                    if isinstance(parsed_data, dict):
                        msg_dict = (
                            parsed_data
                            if parsed_data.get("type") == "screener_snapshot"
                            else {"type": "screener_snapshot", "data": parsed_data}
                        )
                        payload = json.dumps(msg_dict, default=str)

                elif channel == "market:breadth":
                    if isinstance(parsed_data, dict):
                        msg_dict = (
                            parsed_data
                            if "type" in parsed_data
                            else {"type": "breadth_update", "data": parsed_data}
                        )
                        payload = json.dumps(msg_dict, default=str)

                elif channel == "llm:jobs":
                    if isinstance(parsed_data, dict):
                        msg_dict = (
                            parsed_data
                            if parsed_data.get("type") == "llm_job_update"
                            else {"type": "llm_job_update", **parsed_data}
                        )
                        payload = json.dumps(msg_dict, default=str)

                if payload:
                    await broadcast_text(payload)
            except json.JSONDecodeError:
                logger.warning("Bad Redis message: %s", raw_data[:200])

        await pubsub.unsubscribe(*_REDIS_CHANNELS)
        await redis.close()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error("Redis subscriber error: %s", e)


async def ws_snapshot_broadcaster():
    """
    Periodic server-side push broadcaster active ONLY while WebSocket clients are connected.
    Eliminates per-client REST polling loops for screener snapshots and market breadth.
    """
    tick = 0
    try:
        while True:
            await asyncio.sleep(15)
            tick += 1
            if not connected_clients:
                continue

            # Every 15s: push latest live screener snapshot
            try:
                from services.live_screener import get_live_gainers
                snap = await asyncio.to_thread(get_live_gainers, False)
                if isinstance(snap, dict):
                    await broadcast_json({"type": "screener_snapshot", "data": snap})
            except Exception as exc:
                logger.debug("WS screener snapshot push skipped: %s", exc)

            # Every 60s (every 4th tick): push breadth & command summary
            if tick % 4 == 0:
                try:
                    from services import market_service
                    breadth = await market_service.get_market_breadth()
                    if isinstance(breadth, dict):
                        await broadcast_json({"type": "breadth_update", "data": breadth})
                except Exception as exc:
                    logger.debug("WS breadth push skipped: %s", exc)
    except asyncio.CancelledError:
        raise


async def start_redis_subscriber():
    """Start Redis subscriber and periodic WS push broadcaster on FastAPI startup."""
    global redis_subscriber_task, snapshot_broadcaster_task
    redis_subscriber_task = asyncio.create_task(redis_subscriber())
    snapshot_broadcaster_task = asyncio.create_task(ws_snapshot_broadcaster())
    logger.info("WebSocket alert & telemetry streaming enabled")


async def stop_redis_subscriber():
    """Stop Redis subscriber and broadcaster tasks on FastAPI shutdown."""
    global redis_subscriber_task, snapshot_broadcaster_task
    for task in (redis_subscriber_task, snapshot_broadcaster_task):
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    redis_subscriber_task = None
    snapshot_broadcaster_task = None
    logger.info("WebSocket alert & telemetry streaming disabled")


@router.websocket("/ws/alerts")
async def websocket_alerts(websocket: WebSocket):
    """
    Unified WebSocket endpoint for real-time alerts, Level 1 quotes, screener snapshots,
    market breadth updates, and LLM job status notifications.
    """
    identity = authenticate_websocket(websocket)
    if identity is None:
        logger.warning("Rejected unauthenticated WebSocket connection on /ws/alerts")
        await websocket.close(code=4401, reason="Authentication required")
        return

    await websocket.accept()
    connected_clients.add(websocket)
    logger.info("WebSocket client connected (%s). Total: %d", identity.subject, len(connected_clients))

    try:
        while True:
            data = await websocket.receive_text()
            try:
                msg = json.loads(data)
                if msg.get("type") == "ping":
                    await websocket.send_text(json.dumps({"type": "pong"}))
            except json.JSONDecodeError:
                pass
    except WebSocketDisconnect:
        connected_clients.discard(websocket)
        logger.info("WebSocket client disconnected. Total: %d", len(connected_clients))
    except Exception as e:
        connected_clients.discard(websocket)
        logger.error("WebSocket error: %s", e)
