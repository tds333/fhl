"""Anthropic Messages API over the standard library: URLs, headers, SSE assembly and model listing."""

import json
import urllib.request
from collections.abc import Callable, Iterable
from typing import Any

from . import auth as _auth

API_VERSION = "2023-06-01"
MODELS_LIMIT = 1000


class StreamError(Exception):
    """An Anthropic SSE error event, distinct from an HTTP error response."""

    def __init__(self, code: str | None, body: str, retry_after: float | None = None):
        super().__init__(f"{code or 'error'}: {body[:2000]}")
        self.code, self.body, self.retry_after = code, body, retry_after


def messages_url(api_base: str) -> str:
    return api_base.rstrip("/") + "/v1/messages"


def models_url(api_base: str) -> str:
    return api_base.rstrip("/") + f"/v1/models?limit={MODELS_LIMIT}"


def headers(token: str, *, accept: str = "application/json") -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "Accept": accept,
        "x-api-key": token,
        "anthropic-version": API_VERSION,
    }


def _retry_after(error: dict[str, Any]) -> float | None:
    raw = error.get("retry_after_ms")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw) / 1000
    return None


def _event_index(data: dict[str, Any], default: int) -> int | None:
    raw = data.get("index", default)
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        try:
            return int(raw)
        except ValueError:
            return None
    return None


def read_stream(
    events: Iterable[tuple[str | None, str]],
    on_update: Callable[[str, dict[str, Any]], None] | None = None,
    check_cancel: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Assemble streamed Messages API events into the message object a non-streamed call returns.

    *events* are `(event name, data line)` pairs from `iter_sse`. Updates use the normalized names the display
    understands; unknown events and deltas only check cancellation, as the SDK path did.
    """
    message: dict[str, Any] = {}
    blocks: dict[int, dict[str, Any]] = {}
    partial_json: dict[int, str] = {}
    kinds: dict[int, str] = {}

    def update(kind: str, data: dict[str, Any]) -> None:
        if on_update is not None:
            on_update(kind, data)

    def cancel() -> None:
        if check_cancel is not None:
            check_cancel()

    for name, raw in events:
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        kind = data.get("type") or name or ""
        if kind == "message_start":
            msg = data.get("message")
            if isinstance(msg, dict):
                message = dict(msg)
                content = msg.get("content")
                blocks = {}
                if isinstance(content, list):
                    for i, block in enumerate(content):
                        if isinstance(block, dict):
                            blocks[i] = dict(block)
                            kinds[i] = str(block.get("type") or "")
                message["content"] = []
            cancel()
        elif kind == "content_block_start":
            index = _event_index(data, len(blocks))
            if index is None:
                cancel()
                continue
            block = data.get("content_block")
            if isinstance(block, dict):
                blocks[index] = dict(block)
                kinds[index] = str(block.get("type") or "")
                partial_json[index] = ""
                if kinds[index] == "thinking":
                    update("response.reasoning_summary_part.added", {})
        elif kind == "content_block_delta":
            index = _event_index(data, 0)
            if index is None:
                cancel()
                continue
            delta = data.get("delta")
            if not isinstance(delta, dict):
                cancel()
                continue
            delta_type = delta.get("type")
            block = blocks.setdefault(index, {"type": kinds.get(index, "")})
            if delta_type == "text_delta":
                text = str(delta.get("text") or "")
                block["text"] = str(block.get("text") or "") + text
                update("response.output_text.delta", {"delta": text})
            elif delta_type == "thinking_delta":
                thinking = str(delta.get("thinking") or "")
                block["thinking"] = str(block.get("thinking") or "") + thinking
                update("response.reasoning_summary_text.delta", {"delta": thinking})
            elif delta_type == "signature_delta":
                block["signature"] = str(block.get("signature") or "") + str(delta.get("signature") or "")
                cancel()
            elif delta_type == "input_json_delta":
                partial_json[index] = partial_json.get(index, "") + str(delta.get("partial_json") or "")
                cancel()
            else:
                cancel()
        elif kind == "content_block_stop":
            index = _event_index(data, 0)
            if index is None:
                cancel()
                continue
            block = blocks.get(index, {})
            if kinds.get(index) == "tool_use" or block.get("type") == "tool_use":
                raw_json = partial_json.get(index, "")
                if raw_json:
                    try:
                        block["input"] = json.loads(raw_json)
                    except ValueError:
                        pass  # a stream cut inside tool input is rejected by the missing stop_reason
            update(
                "response.reasoning_summary_part.done"
                if kinds.get(index) == "thinking"
                else "response.output_item.done",
                {},
            )
        elif kind == "message_delta":
            delta = data.get("delta")
            if isinstance(delta, dict):
                message.update(delta)
            usage = data.get("usage")
            if isinstance(usage, dict):
                raw_usage = message.get("usage")
                existing: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
                message["usage"] = {**existing, **usage}
            cancel()
        elif kind == "message_stop":
            update("response.completed", {})
        elif kind == "ping":
            pass
        elif kind == "error":
            raw_error = data.get("error")
            error = raw_error if isinstance(raw_error, dict) else {"message": str(raw_error)}
            code = error.get("type") or error.get("code")
            raise StreamError(None if code is None else str(code), json.dumps({"error": error}), _retry_after(error))
        else:
            cancel()
    message["content"] = [blocks[i] for i in sorted(blocks)]
    message.setdefault("stop_reason", None)
    return message


def list_models(token: str, api_base: str, timeout: float = 60) -> list[dict[str, Any]]:
    """One `/v1/models` page, shaped for the models cache (the SDK pager's first page was all that was used)."""
    request = urllib.request.Request(
        models_url(api_base),
        headers={**headers(token, accept="application/json"), "User-Agent": _auth.USER_AGENT},
        method="GET",
    )
    with _auth.api_opener().open(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    models = []
    for item in items:
        if not isinstance(item, dict):
            continue
        models.append(
            {
                "slug": item.get("id"),
                "display_name": item.get("display_name"),
                "context_window": item.get("max_input_tokens"),
                "visibility": "list",
            }
        )
    return models
