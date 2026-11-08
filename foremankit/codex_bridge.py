"""Translate Anthropic messages to the Codex Responses protocol.
Keep transport and credentials outside this offline conversion layer.
"""
from __future__ import annotations

import codecs
import json
import re
from uuid import uuid4

# Budget bands are local policy, in tokens; the backend defines no conversion.
REASONING_BANDS = ((1024, "low"), (8192, "medium"), (24576, "high"))
DEFAULT_INSTRUCTIONS = "You are a helpful assistant."


def _text(content: str | list) -> str:
    """Flatten text blocks without replaying reasoning or cache metadata."""
    if isinstance(content, str):
        return content
    return "\n\n".join(block.get("text", "") for block in content if block.get("type") == "text")


def _strict(schema: object) -> object:
    """Copy schemas recursively while forbidding extra object properties."""
    if isinstance(schema, list):
        return [_strict(value) for value in schema]
    if not isinstance(schema, dict):
        return schema
    result = {key: _strict(value) for key, value in schema.items()}
    if schema.get("type") == "object" or "properties" in schema:
        result["additionalProperties"] = False
    return result


def _tool(tool: dict) -> dict:
    """Flatten one function definition without mutating its source schema."""
    return {"type": "function", "name": tool["name"],
            "description": tool.get("description", ""),
            "parameters": _strict(tool.get("input_schema", {"type": "object"}))}


def _choice(choice: dict) -> str | dict:
    """Map the documented Anthropic choices to Responses equivalents."""
    kind = choice.get("type", "auto")
    if kind == "tool":
        return {"type": "function", "name": choice["name"]}
    return {"any": "required", "none": "none", "auto": "auto"}.get(kind, "auto")


def _effort(thinking: dict) -> str:
    """Select a conservative default or a local budget band."""
    budget = thinking.get("budget_tokens")
    if budget is None:
        return "medium"
    return next((level for ceiling, level in REASONING_BANDS if budget <= ceiling), "xhigh")


def request_to_responses(data: dict, model: str) -> dict:
    """Convert an Anthropic request, dropping unsupported sampling and token limits."""
    choice = data.get("tool_choice") or {}
    result = {"model": model, "instructions": _text(data.get("system", "")) or DEFAULT_INSTRUCTIONS,
              "input": _inputs(data.get("messages", [])), "stream": True, "store": False,
              "include": ["reasoning.encrypted_content"], "tool_choice": _choice(choice),
              "parallel_tool_calls": not choice.get("disable_parallel_tool_use", False),
              "reasoning": {"effort": _effort(data.get("thinking") or {}), "summary": "auto"}}
    if data.get("tools") and choice.get("type") != "none":
        result["tools"] = [_tool(tool) for tool in data["tools"]]
    return result


def _inputs(messages: list) -> list:
    """Preserve turn and block order, demoting orphan outputs to user text."""
    items = []
    calls = set()
    for message in messages:
        content = message.get("content", "")
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        for block in blocks:
            item = _input_block(block, message["role"], calls)
            if item:
                items.append(item)
    return items


def _input_block(block: dict, role: str, calls: set) -> dict:
    """Convert one replayable block; reasoning identifiers must never be replayed."""
    kind = block.get("type")
    if kind == "tool_use":
        calls.add(block["id"])
        return {"type": "function_call", "call_id": block["id"], "name": block["name"],
                "arguments": json.dumps(block.get("input", {}))}
    if kind == "tool_result":
        output = _text(block.get("content", "")) or "(no output)"
        if block["tool_use_id"] in calls:
            return {"type": "function_call_output", "call_id": block["tool_use_id"],
                    "output": output}
        return _message("user", {"type": "input_text", "text": output})
    if kind == "image":
        return _message(role, {"type": "input_image", "image_url": _image_url(block["source"])})
    if kind == "text":
        text_type = "output_text" if role == "assistant" else "input_text"
        return _message(role, {"type": text_type, "text": block.get("text", "")})
    return {}


def _message(role: str, content: dict) -> dict:
    """Wrap content in the Responses message envelope."""
    return {"type": "message", "role": role, "content": [content]}


def _image_url(source: dict) -> str:
    """Encode inline images or preserve remote URLs."""
    if source.get("type") == "url":
        return source["url"]
    return f"data:{source['media_type']};base64,{source['data']}"


def _event(kind: str, data: dict) -> bytes:
    """Serialize an Anthropic SSE frame including its payload type."""
    return f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n".encode()


def _payload(frame: str) -> dict:
    """Parse SSE data lines; comments and unknown fields carry no payload."""
    value = "\n".join(line[5:].lstrip() for line in frame.splitlines() if line.startswith("data:"))
    if not value or value == "[DONE]":
        return {}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as error:
        raise ValueError("Invalid Responses SSE JSON; check the upstream stream.") from error
    return parsed if isinstance(parsed, dict) else {}


class ResponsesStream:
    """Incrementally translate Responses SSE, including fragmented UTF-8 bytes."""

    def __init__(self, model: str, message_id: str | None = None) -> None:
        """Create independent parser and block state for one response."""
        self._message = {"id": message_id or f"msg_{uuid4().hex}", "type": "message",
                         "role": "assistant", "model": model, "content": [],
                         "stop_reason": None, "stop_sequence": None,
                         "usage": {"input_tokens": 0, "output_tokens": 0}}
        self._decoder = codecs.getincrementaldecoder("utf-8")()
        self._buffer = ""
        self._blocks = {}
        self._closed = set()
        self._started = False
        self._finished = False
        self._reason = "end_turn"

    def feed(self, chunk: str | bytes) -> list[bytes]:
        """Consume any fragment, retaining partial frames and UTF-8 sequences."""
        if self._finished:
            return []
        self._buffer += self._decoder.decode(chunk) if isinstance(chunk, bytes) else chunk
        events = []
        # Normalize only for finding separators: a CRLF may itself span chunks.
        while re.search(r"\r?\n\r?\n", self._buffer):
            separator = re.search(r"\r?\n\r?\n", self._buffer)
            frame, self._buffer = self._buffer[:separator.start()], self._buffer[separator.end():]
            events.extend(self._process(_payload(frame)))
        return events

    def _start(self) -> list[bytes]:
        """Emit exactly one message header, even for empty completions."""
        if self._started:
            return []
        self._started = True
        return [_event("message_start", {"message": self._message.copy()})]

    def _process(self, data: dict) -> list[bytes]:
        """Dispatch known wire events and ignore forward-compatible additions."""
        if self._finished or not data:
            return []
        kind = data.get("type", "")
        if kind in ("response.failed", "error"):
            return self._fail(data.get("response", data))
        if kind in ("response.completed", "response.incomplete"):
            return self._complete(data)
        if kind == "response.created":
            return self._start()
        if kind == "response.output_item.added" and data["item"]["type"] == "function_call":
            return self._open(data["item"]["id"], _tool_block(data["item"]))
        if kind == "response.output_item.done":
            return self._item_done(data["item"])
        if kind == "response.reasoning_summary_text.done":
            key = f"{data.get('item_id', 'message')}:summary:{data.get('summary_index', 0)}"
            return self._close(key) if key in self._blocks else []
        if kind.endswith(".delta"):
            return self._delta(data)
        return []

    def _open(self, key: str, block: dict) -> list[bytes]:
        """Assign a stable block index; parallel items remain independently open."""
        if key in self._blocks:
            return []
        events = self._start()
        self._blocks[key] = {"index": len(self._blocks), "block": block, "arguments": ""}
        if block["type"] == "tool_use":
            self._reason = "tool_use"
        return events + [_event("content_block_start", {"index": self._blocks[key]["index"],
                                                       "content_block": block})]

    def _delta(self, data: dict) -> list[bytes]:
        """Route fragments by server item id rather than tool call id."""
        kind = data["type"]
        key = data.get("item_id", "message")
        if kind == "response.function_call_arguments.delta":
            return self._arguments(key, data["delta"])
        if kind == "response.output_text.delta":
            block, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": data["delta"]}
        elif kind == "response.reasoning_summary_text.delta":
            key = f"{key}:summary:{data.get('summary_index', 0)}"
            block = {"type": "thinking", "thinking": ""}
            delta = {"type": "thinking_delta", "thinking": data["delta"]}
        else:
            return []
        events = self._open(key, block)
        return events + [self._block_delta(key, delta)]

    def _block_delta(self, key: str, delta: dict) -> bytes:
        """Attach the stable Anthropic index to a content fragment."""
        return _event("content_block_delta", {"index": self._blocks[key]["index"], "delta": delta})

    def _arguments(self, key: str, arguments: str) -> list[bytes]:
        """Retain argument fragments so final snapshots do not duplicate them."""
        if key not in self._blocks:
            raise ValueError("Tool arguments arrived before their item; check upstream ordering.")
        self._blocks[key]["arguments"] += arguments
        return [self._block_delta(key, {"type": "input_json_delta", "partial_json": arguments})]

    def _item_done(self, item: dict) -> list[bytes]:
        """Close an item and supply arguments when the server sent only a snapshot."""
        key = item.get("id", "message")
        events = []
        if item.get("type") == "function_call":
            events.extend(self._open(key, _tool_block(item)))
            if not self._blocks[key]["arguments"] and item.get("arguments"):
                events.extend(self._arguments(key, item["arguments"]))
        for block_key in self._blocks:
            if block_key == key or block_key.startswith(f"{key}:summary:"):
                events.extend(self._close(block_key))
        return events

    def _close(self, key: str) -> list[bytes]:
        """Stop an open block once, after all its deltas."""
        if key in self._closed:
            return []
        self._closed.add(key)
        return [_event("content_block_stop", {"index": self._blocks[key]["index"]})]

    def _complete(self, data: dict) -> list[bytes]:
        """Record authoritative usage and convert terminal status."""
        response = data.get("response") or {}
        usage = response.get("usage") or {}
        self._message["usage"] = {"input_tokens": usage.get("input_tokens", 0),
                                  "output_tokens": usage.get("output_tokens", 0)}
        cached = (usage.get("input_tokens_details") or {}).get("cached_tokens")
        if cached is not None:
            self._message["usage"]["cache_read_input_tokens"] = cached
        if data["type"] == "response.incomplete":
            if (response.get("incomplete_details") or {}).get("reason") == "content_filter":
                return self._fail({"error": {"code": "content_filter"}})
            self._reason = "max_tokens"
        return self._finish_events()

    def _fail(self, response: dict) -> list[bytes]:
        """Emit a sanitized terminal error without echoing backend bodies."""
        error = upstream_error(500, json.dumps(response))
        self._finished = True
        return [_event("error", {"error": {"type": error["type"], "message": error["message"]}})]

    def finish(self) -> list[bytes]:
        """Flush an unterminated frame and close all blocks exactly once."""
        if self._finished:
            return []
        self._buffer += self._decoder.decode(b"", final=True)
        events = []
        if self._buffer.strip():
            frame, self._buffer = self._buffer, ""
            events.extend(self._process(_payload(frame)))
            if self._finished:
                return events
        return events + self._finish_events()

    def _finish_events(self) -> list[bytes]:
        """Close the Anthropic envelope without parsing trailing upstream frames."""
        events = []
        events.extend(self._start())
        for key in self._blocks:
            events.extend(self._close(key))
        events.append(_event("message_delta", {"delta": {"stop_reason": self._reason,
                            "stop_sequence": None}, "usage": self._message["usage"]}))
        events.append(_event("message_stop", {}))
        self._finished = True
        return events


def _tool_block(item: dict) -> dict:
    """Expose the call id, never the server's transient item id."""
    return {"type": "tool_use", "id": item["call_id"], "name": item["name"], "input": {}}


def upstream_error(status: int, body: str) -> dict | None:
    """Map untrusted errors to safe messages; never echo credentials or raw bodies."""
    if status < 400:
        return None
    try:
        parsed = json.loads(body)
    except (ValueError, TypeError):
        parsed = {}
    error = parsed.get("error", parsed) if isinstance(parsed, dict) else {}
    error = error if isinstance(error, dict) else {}
    description = f"{error.get('code', '')} {error.get('type', '')} {error.get('message', '')}"
    if re.search(r"usage_limit|usage_not_included|usage limit|insufficient_quota", description):
        return _error("rate_limit_error", "Codex usage limit reached; wait for the plan to reset.")
    if status == 429 or re.search(r"rate_limit|slow_down", description):
        delay = re.search(r"(?:after|in)\s+(\d+(?:\.\d+)?)\s+seconds", description)
        return _error("rate_limit_error", "Codex rate limit reached; retry later.",
                      float(delay[1]) if delay else None)
    return _other_error(status, description)


def _error(kind: str, message: str, retry_after_s: float | None = None) -> dict:
    """Build the stable gateway error shape; delay is in seconds."""
    return {"type": kind, "message": message, "retry_after_s": retry_after_s}


def _other_error(status: int, description: str) -> dict:
    """Classify remaining failures with actionable, fixed text."""
    if status in (401, 403) or re.search(r"auth|token_expired", description):
        return _error("authentication_error", "Codex authentication failed; sign in with Codex CLI.")
    if "context_length_exceeded" in description:
        return _error("invalid_request_error", "Prompt is too long; shorten the conversation.")
    if status == 400 or "content_filter" in description:
        return _error("invalid_request_error", "Codex rejected the request; revise the prompt.")
    return _error("api_error", "Codex request failed; check the upstream service.")


def collect_response(sse_text: str, model: str) -> dict:
    """Collect a backend stream into one Anthropic message or an error envelope."""
    converter = ResponsesStream(model)
    events = converter.feed(sse_text) + converter.finish()
    message, blocks = {}, {}
    for event in events:
        payload = _payload(event.decode())
        if payload["type"] == "error":
            return payload
        _collect_event(payload, message, blocks)
    message["content"] = [blocks[index] for index in sorted(blocks)]
    return message


def _collect_event(payload: dict, message: dict, blocks: dict) -> None:
    """Apply a single translated event to collection state."""
    kind = payload["type"]
    if kind == "message_start":
        message.update(payload["message"])
        return
    if kind == "content_block_start":
        blocks[payload["index"]] = payload["content_block"]
        return
    if kind == "content_block_delta":
        _collect_delta(blocks[payload["index"]], payload["delta"])
        return
    if kind == "content_block_stop":
        _finish_input(blocks[payload["index"]])
        return
    if kind == "message_delta":
        message.update(payload["delta"])
        message["usage"] = payload["usage"]


def _collect_delta(block: dict, delta: dict) -> None:
    """Accumulate text, summary or JSON without mixing parallel blocks."""
    if delta["type"] == "input_json_delta":
        block["_arguments"] = block.get("_arguments", "") + delta["partial_json"]
    else:
        key = "thinking" if delta["type"] == "thinking_delta" else "text"
        block[key] += delta[key]


def _finish_input(block: dict) -> None:
    """Validate completed tool JSON rather than silently executing empty arguments."""
    if block["type"] != "tool_use":
        return
    try:
        arguments = json.loads(block.pop("_arguments", "{}"))
    except json.JSONDecodeError as error:
        raise ValueError("Invalid tool arguments; retry the Codex response.") from error
    if not isinstance(arguments, dict):
        raise TypeError("Tool arguments must be an object; check the tool schema.")
    block["input"] = arguments
