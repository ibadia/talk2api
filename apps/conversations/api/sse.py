"""ASGI-native async SSE frame generators (zero Django 4.2 sync-iterator warnings)."""

from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Iterable


def format_sse_event(event_type: str, data: dict[str, Any]) -> str:
    """Serialize a structured event into a standard SSE wire frame."""
    safe_type = str(event_type or "message").replace("\n", "").replace("\r", "")
    payload = json.dumps(data, separators=(",", ":"), sort_keys=True, default=str)
    return f"event: {safe_type}\ndata: {payload}\n\n"


async def stream_events_async(
    events: Iterable[dict[str, Any]],
) -> AsyncIterator[bytes]:
    """Yield SSE event frames incrementally as an async generator for ASGI StreamingHttpResponse."""
    for event in events:
        event_type = str(event.get("type") or "message")
        frame = format_sse_event(event_type, event)
        yield frame.encode("utf-8")
        await asyncio.sleep(0)


async def stream_openai_chat_chunks_async(
    *,
    completion_id: str,
    created: int,
    model: str,
    text: str,
) -> AsyncIterator[bytes]:
    """Yield OpenAI-compatible chat.completion.chunk SSE frames followed by [DONE]."""
    role_chunk = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": {"role": "assistant"},
                "finish_reason": None,
            }
        ],
    }
    yield f"data: {json.dumps(role_chunk, separators=(',', ':'))}\n\n".encode("utf-8")
    await asyncio.sleep(0)

    if text:
        content_chunk = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "delta": {"content": text},
                    "finish_reason": None,
                }
            ],
        }
        yield f"data: {json.dumps(content_chunk, separators=(',', ':'))}\n\n".encode(
            "utf-8"
        )
        await asyncio.sleep(0)

    stop_chunk = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": {},
                "finish_reason": "stop",
            }
        ],
    }
    yield f"data: {json.dumps(stop_chunk, separators=(',', ':'))}\n\n".encode("utf-8")
    await asyncio.sleep(0)
    yield b"data: [DONE]\n\n"
