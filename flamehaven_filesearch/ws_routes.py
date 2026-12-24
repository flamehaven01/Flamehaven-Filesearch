"""
WebSocket streaming endpoint for FLAMEHAVEN FileSearch v2.0.

Provides real-time token-by-token search results over WebSocket.

Protocol (client -> server, first message):
    {"token": "sk_live_...", "query": "...", "store": "default",
     "model": "...", "max_tokens": 1000, "temperature": 0.7}

Protocol (server -> client, streamed):
    {"type": "chunk",   "text": "...partial answer..."}
    {"type": "done",    "query": "...", "store": "...", "total_chars": 123}
    {"type": "error",   "message": "..."}
    {"type": "auth_error", "message": "Invalid or missing token"}
"""

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Optional

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, ValidationError

from .auth import APIKeyInfo, get_key_manager
from .exceptions import FileSearchException
from .security import (
    client_address,
    enforce_limits,
    has_permission,
    record_key,
    refuse_guessing,
    require_store,
)
from .validators import validate_search_request

if TYPE_CHECKING:
    from .core import FlamehavenFileSearch

logger = logging.getLogger(__name__)

router = APIRouter(tags=["WebSocket"])

# Injected by api.py after searcher initialisation
_searcher: Optional["FlamehavenFileSearch"] = None


def set_searcher(searcher: "FlamehavenFileSearch") -> None:
    """Register the shared FlamehavenFileSearch instance."""
    global _searcher
    _searcher = searcher


class _Question(BaseModel):
    """What a client may ask for; the limits are those of POST /api/search."""

    query: str = ""
    store: str = "default"
    model: Optional[str] = None
    max_tokens: Optional[int] = Field(None, ge=0, le=8192)
    temperature: Optional[float] = Field(None, ge=0.0, le=2.0)


def _reason(error: Exception) -> str:
    if isinstance(error, HTTPException):
        return str(error.detail)
    if isinstance(error, ValidationError):
        first = error.errors()[0]
        return f"{first['loc'][0]}: {first['msg']}"
    return str(error)


def _validate_token(token: Any, address: str) -> Optional[APIKeyInfo]:
    """Return the key the token belongs to, None if it may not search."""
    if not token or not isinstance(token, str):
        return None
    refuse_guessing(address, token)
    info = get_key_manager().validate_key(token)
    record_key(address, token, right=info is not None)
    return info if info is not None and has_permission(info, "search") else None


@router.websocket("/ws/search")
async def ws_search(websocket: WebSocket):
    """
    Stream search results over WebSocket.

    Connect, then send a single JSON message with 'token' and 'query'.
    Receive streaming chunks until a 'done' or 'error' message.
    """
    await websocket.accept()

    try:
        # --- Auth handshake ---
        try:
            init = await asyncio.wait_for(websocket.receive_json(), timeout=10.0)
        except asyncio.TimeoutError:
            await websocket.send_json(
                {"type": "auth_error", "message": "Handshake timeout"}
            )
            await websocket.close(code=1008)
            return

        if not isinstance(init, dict):
            init = {}
        try:
            api_key = _validate_token(init.get("token"), client_address(websocket))
        except HTTPException as exc:
            await websocket.send_json({"type": "auth_error", "message": exc.detail})
            await websocket.close(code=1008)
            return
        if api_key is None:
            await websocket.send_json(
                {"type": "auth_error", "message": "Invalid or missing token"}
            )
            await websocket.close(code=1008)
            return

        try:
            enforce_limits(api_key)
        except HTTPException as exc:
            await websocket.send_json({"type": "error", "message": exc.detail})
            await websocket.close(code=1008)
            return

        if _searcher is None:
            await websocket.send_json(
                {"type": "error", "message": "Service not initialised"}
            )
            await websocket.close(code=1011)
            return

        try:
            asked = _Question(**init)
            query, _ = validate_search_request(asked.query)
            require_store(api_key, asked.store)
        except (FileSearchException, ValidationError, HTTPException) as exc:
            await websocket.send_json({"type": "error", "message": _reason(exc)})
            await websocket.close(code=1003)
            return
        store = asked.store

        # --- Stream via thread executor ---
        queue: asyncio.Queue = asyncio.Queue()
        loop = asyncio.get_event_loop()

        def _run_stream():
            try:
                for chunk_text in _searcher.search_stream(
                    query=query,
                    store_name=store,
                    model=asked.model or None,
                    max_tokens=asked.max_tokens or None,
                    temperature=asked.temperature,
                ):
                    asyncio.run_coroutine_threadsafe(
                        queue.put(("chunk", chunk_text)), loop
                    )
                asyncio.run_coroutine_threadsafe(queue.put(("done", None)), loop)
            except ValueError as exc:  # such as an unknown store
                asyncio.run_coroutine_threadsafe(queue.put(("error", str(exc))), loop)
            except Exception as exc:
                logger.error("[WS] Search failed: %s", exc)
                message = "Search failed (the server log has the reason)"
                asyncio.run_coroutine_threadsafe(queue.put(("error", message)), loop)

        loop.run_in_executor(None, _run_stream)

        total_chars = 0
        while True:
            kind, payload = await queue.get()

            if kind == "chunk":
                total_chars += len(payload)
                await websocket.send_json({"type": "chunk", "text": payload})

            elif kind == "done":
                await websocket.send_json(
                    {
                        "type": "done",
                        "query": query,
                        "store": store,
                        "total_chars": total_chars,
                    }
                )
                break

            elif kind == "error":
                await websocket.send_json({"type": "error", "message": payload})
                break

    except WebSocketDisconnect:
        logger.info("[WS] Client disconnected")
    except Exception as exc:
        logger.error("[WS] Unexpected error: %s", exc)
        try:
            await websocket.send_json(
                {"type": "error", "message": "Internal server error"}
            )
        except Exception as send_exc:
            logger.debug("[WS] send_json failed during error cleanup: %s", send_exc)
    finally:
        try:
            await websocket.close()
        except Exception as close_exc:
            logger.debug("[WS] close() failed: %s", close_exc)
