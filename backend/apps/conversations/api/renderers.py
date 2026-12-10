"""DRF renderer for Server-Sent Events (SSE) content negotiation (Prototype 1 Variant C)."""

from __future__ import annotations

import json
from typing import Any

from rest_framework.renderers import BaseRenderer


class EventStreamRenderer(BaseRenderer):
    """Allow DRF APIViews to accept Accept: text/event-stream without 406 Not Acceptable."""

    media_type = "text/event-stream"
    format = "sse"
    charset = "utf-8"
    render_style = "binary"

    def render(
        self,
        data: Any,
        accepted_media_type: str | None = None,
        renderer_context: dict[str, Any] | None = None,
    ) -> bytes:
        if isinstance(data, bytes):
            return data
        if isinstance(data, str):
            return data.encode(self.charset)
        payload = json.dumps(data, separators=(",", ":"), sort_keys=True, default=str)
        return f"event: error\ndata: {payload}\n\n".encode(self.charset)
