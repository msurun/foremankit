"""Adapt the subscription Responses transport for the Anthropic gateway.
Keep credential failures and backend errors out of raw gateway error logs.
"""
from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
from starlette.background import BackgroundTask
from starlette.responses import JSONResponse, Response, StreamingResponse

from foremankit import codex_bridge


def auth_error() -> JSONResponse:
    """Return fixed login guidance without exposing an exception's contents."""
    return JSONResponse({"type": "error", "error": {
        "type": "authentication_error",
        "message": "Codex credentials unavailable; run codex login and retry.",
    }}, status_code=401)


async def translate_stream(response: httpx.Response, model: str) -> AsyncIterator[bytes]:
    """Translate fragmented SSE and close the connection even on cancellation."""
    converter = codex_bridge.ResponsesStream(model)
    try:
        async for chunk in response.aiter_bytes():
            for event in converter.feed(chunk):
                yield event
        for event in converter.finish():
            yield event
    finally:
        await response.aclose()


async def error_response(response: httpx.Response) -> JSONResponse:
    """Preserve HTTP status and safe retry hints without forwarding raw error data."""
    try:
        body = (await response.aread()).decode("utf-8", "replace")
    finally:
        await response.aclose()
    error = codex_bridge.upstream_error(response.status_code, body)
    headers = {}
    delay = error.get("retry_after_s")
    if delay is not None:
        headers["retry-after"] = str(delay)
    # Keep 429 visible to the caller's existing quota/cooldown handling.
    return JSONResponse({"type": "error", "error": {
        "type": error["type"], "message": error["message"],
    }}, status_code=response.status_code, headers=headers)


async def answer(response: httpx.Response, model: str, streaming: bool) -> Response:
    """Return translated SSE or collect it for clients that requested JSON."""
    if response.status_code != 200:
        return await error_response(response)
    if streaming:
        return StreamingResponse(translate_stream(response, model), media_type="text/event-stream",
                                 background=BackgroundTask(response.aclose))
    try:
        body = (await response.aread()).decode("utf-8", "replace")
        return JSONResponse(codex_bridge.collect_response(body, model))
    finally:
        await response.aclose()
