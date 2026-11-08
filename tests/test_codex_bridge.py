"""Exercise the Codex bridge with synthetic protocol fixtures.
No transport or credential files are needed for these offline tests.
"""
import json

import pytest

from foremankit.codex_bridge import (
    ResponsesStream,
    collect_response,
    request_to_responses,
    upstream_error,
)


@pytest.fixture(autouse=True)
def isolated_codex_home(tmp_path, monkeypatch):
    """Prevent accidental access to a developer's Codex home."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))


def _frame(kind, **fields):
    """Build a synthetic backend SSE frame with literal Unicode."""
    return f"event: {kind}\ndata: {json.dumps({'type': kind, **fields}, ensure_ascii=False)}\n\n"


def _text_stream():
    """Return one complete response including multibyte characters and usage."""
    return (_frame("response.created")
            + _frame("response.output_text.delta", item_id="message", delta="hé🙂")
            + _frame("response.output_item.done", item={"id": "message", "type": "message"})
            + _frame("response.completed", response={"usage": {"input_tokens": 7,
                     "output_tokens": 3, "input_tokens_details": {"cached_tokens": 2}}}))


def _tool_item(identifier, name):
    """Use distinct server item and public call identifiers."""
    return {"id": identifier, "call_id": f"call_{identifier}", "name": name,
            "type": "function_call"}


def _parallel_stream():
    """Interleave argument fragments for two independent calls."""
    first, second = _tool_item("first", "read"), _tool_item("second", "write")
    return (_frame("response.output_item.added", item=first)
            + _frame("response.output_item.added", item=second)
            + _frame("response.function_call_arguments.delta", item_id="first", delta='{"a":')
            + _frame("response.function_call_arguments.delta", item_id="second", delta='{"b":2}')
            + _frame("response.function_call_arguments.delta", item_id="first", delta='1}')
            + _frame("response.output_item.done", item=second)
            + _frame("response.output_item.done", item=first)
            + _frame("response.completed", response={}))


def test_system_and_text_are_converted_in_order():
    """System blocks become instructions while turns keep their original order."""
    request = request_to_responses({"system": [{"type": "text", "text": "Rules"}],
                                   "messages": [{"role": "user", "content": "Hello"}],
                                   "max_tokens": 100}, "model")
    assert request["instructions"] == "Rules"
    assert request["input"][0]["content"] == [{"type": "input_text", "text": "Hello"}]
    assert request["stream"] is True
    assert request["store"] is False
    assert "max_output_tokens" not in request


def test_tool_calls_and_results_round_trip():
    """Collected calls can be replayed with matching results."""
    response = collect_response(_parallel_stream(), "model")
    request = request_to_responses({"messages": [response, {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "call_first", "content": "done"}]}]}, "model")
    assert request["input"][0]["arguments"] == '{"a": 1}'
    assert request["input"][2] == {"type": "function_call_output", "call_id": "call_first",
                                   "output": "done"}


@pytest.mark.parametrize("source, expected", [
    ({"type": "url", "url": "https://example.test/image"}, "https://example.test/image"),
    ({"type": "base64", "media_type": "image/png", "data": "AAAA"},
     "data:image/png;base64,AAAA"),
])
def test_images_keep_their_source(source, expected):
    """Both supported image sources become Responses input images."""
    request = request_to_responses({"messages": [{"role": "user", "content": [
        {"type": "image", "source": source}]}]}, "model")
    assert request["input"][0]["content"] == [{"type": "input_image", "image_url": expected}]


def test_tool_schemas_are_recursively_closed_without_mutating_the_source():
    """Nested objects reject extra properties without requiring optional fields."""
    schema = {"type": "object", "properties": {"nested": {"type": "object"}}}
    request = request_to_responses({"tools": [{"name": "read", "input_schema": schema}]}, "m")
    parameters = request["tools"][0]["parameters"]
    assert parameters["additionalProperties"] is False
    assert parameters["properties"]["nested"]["additionalProperties"] is False
    assert "additionalProperties" not in schema
    assert "required" not in parameters


@pytest.mark.parametrize("choice, expected", [
    ({"type": "auto"}, "auto"), ({"type": "any"}, "required"),
    ({"type": "tool", "name": "read"}, {"type": "function", "name": "read"}),
    ({"type": "none"}, "none"),
])
def test_tool_choices_are_mapped(choice, expected):
    """Responses uses flat named function choices."""
    assert request_to_responses({"tool_choice": choice}, "m")["tool_choice"] == expected


def test_disabling_tools_omits_their_definitions():
    """The none choice suppresses tool availability."""
    request = request_to_responses({"tools": [{"name": "read"}],
                                   "tool_choice": {"type": "none"}}, "m")
    assert "tools" not in request


def test_streamed_text_collects_usage_and_cache_counts():
    """Completed usage remains authoritative."""
    response = collect_response(_text_stream(), "model")
    assert response["content"] == [{"type": "text", "text": "hé🙂"}]
    assert response["usage"] == {"input_tokens": 7, "output_tokens": 3,
                                 "cache_read_input_tokens": 2}
    assert response["stop_reason"] == "end_turn"


def test_reasoning_summaries_stream_as_thinking_blocks():
    """Summary parts remain separate and encrypted reasoning is not exposed."""
    stream = (_frame("response.reasoning_summary_text.delta", item_id="reason", delta="Think",
                     summary_index=0)
              + _frame("response.reasoning_summary_text.delta", item_id="reason", delta="Again",
                       summary_index=1)
              + _frame("response.completed", response={}))
    assert collect_response(stream, "m")["content"] == [
        {"type": "thinking", "thinking": "Think"}, {"type": "thinking", "thinking": "Again"}]


def test_parallel_calls_keep_arguments_and_close_each_block_once():
    """Interleaving never sends argument fragments to the other call."""
    response = collect_response(_parallel_stream(), "m")
    assert response["content"] == [
        {"type": "tool_use", "id": "call_first", "name": "read", "input": {"a": 1}},
        {"type": "tool_use", "id": "call_second", "name": "write", "input": {"b": 2}}]
    assert response["stop_reason"] == "tool_use"


@pytest.mark.parametrize("kind", ["response.failed", "error"])
def test_failed_events_return_sanitized_anthropic_errors(kind):
    """Wire errors become error envelopes without echoing raw text."""
    error = {"error": {"code": "context_length_exceeded", "message": "secret-marker"}}
    fields = {"response": error} if kind == "response.failed" else error
    response = collect_response(_frame(kind, **fields), "m")
    assert response["error"]["type"] == "invalid_request_error"
    assert "secret-marker" not in str(response)


def test_incomplete_token_limits_become_max_tokens():
    """A truncated generation is represented by Anthropic's token stop reason."""
    stream = _frame("response.incomplete", response={"incomplete_details": {
        "reason": "max_output_tokens"}})
    assert collect_response(stream, "m")["stop_reason"] == "max_tokens"


def test_content_filter_incompleteness_becomes_an_error():
    """Filtering must not look like a successful answer."""
    stream = _frame("response.incomplete", response={"incomplete_details": {
        "reason": "content_filter"}})
    assert collect_response(stream, "m")["type"] == "error"


@pytest.mark.parametrize("body", [
    '{"error":{"code":"usage_limit_reached","resets_in_seconds":20}}',
    '{"error":{"type":"usage_not_included"}}',
])
def test_subscription_limits_are_non_retryable_even_with_http_404(body):
    """Unverified reset fields do not become automatic retry delays."""
    error = upstream_error(404, body)
    assert error["type"] == "rate_limit_error"
    assert error["retry_after_s"] is None


def test_rate_limit_delays_are_parsed_in_seconds():
    """Fractional retry delays preserve their unit and precision."""
    error = upstream_error(429, '{"error":{"message":"try again after 60.6 seconds."}}')
    assert error["retry_after_s"] == 60.6


@pytest.mark.parametrize("body", ["not json", "null", "[]", '{"error":null}'])
def test_unknown_errors_always_return_a_generic_error(body):
    """Unexpected backend shapes never escape as parsing failures."""
    assert upstream_error(500, body)["type"] == "api_error"


def _feed_fragments(fragments):
    """Collect converter events using a fixed id for byte-exact comparisons."""
    converter = ResponsesStream("model", "msg_fixture")
    events = []
    for fragment in fragments:
        events.extend(converter.feed(fragment))
    return events + converter.finish()


@pytest.mark.parametrize("boundary", range(len(_text_stream().encode()) + 1))
def test_every_byte_boundary_preserves_the_same_events(boundary):
    """A split inside UTF-8 or an SSE delimiter preserves event bytes."""
    encoded = _text_stream().encode()
    assert _feed_fragments([encoded[:boundary], encoded[boundary:]]) == _feed_fragments([encoded])


def test_one_byte_chunks_preserve_multibyte_text():
    """Repeated splits also retain incremental decoder state."""
    encoded = _text_stream().encode()
    assert _feed_fragments(map(bytes, zip(encoded))) == _feed_fragments([encoded])


def test_finish_is_idempotent_for_empty_streams():
    """An empty response still emits a complete Anthropic envelope once."""
    converter = ResponsesStream("m")
    assert len(converter.finish()) == 3
    assert converter.finish() == []
