from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Request
from sse_starlette.sse import EventSourceResponse

router = APIRouter()


@router.get("/events")
async def events(request: Request):
    bus = request.app.state.bus
    bus.bind_loop(asyncio.get_running_loop())
    q = bus.subscribe()

    async def stream():
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(q.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield {"event": "ping", "data": "{}"}  # keep the connection warm
                    continue
                yield {"event": event.get("type", "message"), "data": json.dumps(event, default=str)}
        finally:
            bus.unsubscribe(q)

    return EventSourceResponse(stream())
