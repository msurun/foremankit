# ChatGPT/Codex subscription as an 'external' model: contract (owner approved 2026-11-08, personal local use only)
Protocol facts and sources: docs/codex-backend-spec.md (READ IT; UNVERIFIED items must be handled defensively and listed in your reply).
Existing pattern to imitate: foremankit/openai_bridge.py (Anthropic Messages <-> chat completions, AnthropicStream) and gateway `format: openai` upstreams.
New upstream format `chatgpt` = the ChatGPT backend Responses API (streaming only). Hard rules: tokens are NEVER written, logged, echoed or put in an exception text;
auth.json is READ ONLY for us (refresh tokens rotate: refreshing ourselves would log the owner out of the real Codex CLI).

## foremankit/codex_bridge.py  (pure functions, no network)
  request_to_responses(data: dict, model: str) -> dict       Anthropic Messages body -> Responses body (instructions from system, input items for text/tool_use/tool_result/images, flat function tools with additionalProperties:false, tool_choice mapping, reasoning effort from thinking budget or default, stream True, store False, include ["reasoning.encrypted_content"], max_output_tokens only if the spec allows it)
  class ResponsesStream(model, message_id=None)               .feed(chunk: str) -> list[bytes]   .finish() -> list[bytes]   same contract as openai_bridge.AnthropicStream: emits Anthropic SSE events (message_start, content_block_start/delta/stop for text, thinking summary and tool_use with input_json_delta, message_delta with stop_reason and usage, message_stop); failed/incomplete/error events become an Anthropic error event or stop_reason max_tokens
  collect_response(sse_text: str, model: str) -> dict         non-streaming Anthropic request: the backend only streams, so collect the events into one Anthropic message dict
  upstream_error(status: int, body: str) -> dict | None       map usage-limit / rate-limit / auth errors to {"type","message","retry_after_s"|None}; unknown shapes return a generic error; never raise
## foremankit/codex_auth.py  (read-only credentials)
  class CodexAuthError(RuntimeError)
  auth_path() -> Path                    $CODEX_HOME/auth.json or ~/.codex/auth.json
  load_credentials() -> dict             {"access_token","account_id","expires_at"(float epoch)}: account_id from tokens.account_id or the JWT claim 'https://api.openai.com/auth'.chatgpt_account_id; expires_at from the JWT exp (no signature check); raises CodexAuthError (no secrets in the message) when the file is missing, auth_mode is not a ChatGPT login or fields are absent
  ensure_fresh(refresher=None, margin_s=120) -> dict    load; if it expires within margin_s call refresher() (default refresher: run the official Codex binary headless with a trivial prompt through foremankit.agent_codex / agent_runner so the CLI refreshes auth.json itself; bounded timeout), then reload; never write auth.json
  request_headers(credentials, session_id=None) -> dict  Authorization Bearer, chatgpt-account-id, originator, OpenAI-Beta, Accept text/event-stream, Content-Type, as in the spec
## gateway wiring (later task): upstream `format: chatgpt` + `auth: codex` (no key_env), base_url https://chatgpt.com/backend-api/codex, path /responses, cost 0 (subscription).
