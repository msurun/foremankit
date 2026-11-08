# Codex (ChatGPT login) backend protocol - research spec

Compiled 2026-11-08 from public sources only. The backend is private and undocumented by OpenAI;
everything below can change without notice. No local secrets were read.
Markers: SOLID = confirmed in primary source (openai/codex source) or 2+ independent sources;
UNVERIFIED = single secondary source, sources disagree, or not confirmed.

Source keys:
- [CX] openai/codex repo, raw.githubusercontent.com/openai/codex/main/codex-rs/... (primary)
- [AUTHDOC] https://learn.chatgpt.com/docs/auth (OpenAI docs; developers.openai.com/codex/auth redirects here)
- [OCA] https://github.com/numman-ali/opencode-openai-codex-auth (raw: lib/auth/auth.ts, lib/request/fetch-helpers.ts, lib/request/request-transformer.ts)
- [LUNA] https://lunavod.github.io/codex-open-client/latest/dev/internals
- [IRON] https://docs.rs/crate/ironclaw/latest/source/src/llm/codex_chatgpt.rs
- [CLAUDECODEX] https://github.com/karem505/claudecodex (README only; wire details not in it, defers to raine/claude-code-proxy)
- [ISSUE9135] https://github.com/openai/codex/issues/9135

## 1. Endpoint and headers

- POST https://chatgpt.com/backend-api/codex/responses  - SOLID ([LUNA], [IRON] "chatgpt.com/backend-api/codex" + "/responses"; [CX] path "/responses" relative to provider base URL).
- GET https://chatgpt.com/backend-api/codex/models?client_version=X lists model slugs with fields slug, display_name, context_window, default_reasoning_level, supported_reasoning_levels, input_modalities, supports_parallel_tool_calls, priority ([LUNA], [IRON]). Single-source fields: UNVERIFIED in detail.
- WebSocket alternative wss://.../codex/responses exists ([LUNA], [CX] client.rs: OpenAI-Beta `responses_websockets=2026-02-06`, event type `response.create`). REST+SSE is enough; HTTP 426 on WS handshake makes clients fall back to REST ([LUNA]).
- Method POST, body JSON, `Accept: text/event-stream` ([CX] codex-api/src/endpoint/responses.rs; [IRON]; [OCA]). Body may be zstd compressed by official client (optional).
- `stream: true` mandatory: non-streaming not supported ([LUNA]). SOLID in practice (every client forces true; [OCA], [CX]).

Headers used by third-party clients (SOLID unless noted):
| Header | Value | Source |
|---|---|---|
| Authorization | `Bearer <access_token>` | [OCA], [LUNA], [IRON] |
| chatgpt-account-id | account id from JWT claim (section 4) | [OCA] createCodexHeaders, [LUNA] |
| OpenAI-Beta | `responses=experimental` | [OCA], [LUNA] (not visible in [CX] HTTP path excerpt: UNVERIFIED whether official CLI still sends it) |
| originator | `codex_cli_rs` | [OCA], [LUNA]. [CX] sets an originator header via add_originator_header (value not seen). Other clients use own values (secondary search result): UNVERIFIED whether non-codex values are accepted |
| session_id / conversation_id | same string as prompt_cache_key | [OCA] (sets both); [CX] build_session_headers sends session id + thread id, exact names not seen; x-client-request-id = thread id ([CX]) |
| Accept | text/event-stream | all |
| Content-Type | application/json | [IRON] |
| User-Agent / version | UNVERIFIED: no source in this research showed the exact value. Official CLI sends `codex_cli_rs/<ver>`-style UA (not confirmed); [ISSUE9135] only shows version banners. [IRON] uses client_version=0.111.0 for /models |

Other official-CLI headers seen in [CX] client.rs (optional for a proxy): x-codex-turn-state, x-codex-routing-hint, x-oai-attestation, x-openai-subagent, x-responsesapi-include-timing-metrics.
Do NOT send: x-api-key ([OCA] deletes it).

## 2. Request body

Struct in [CX] codex-api/src/common.rs `ResponsesApiRequest` (serialization order): model, stream, service_tier?, input, tools?, tool_choice (string), parallel_tool_calls (bool), reasoning?, store, stream_options?, include (array), prompt_cache_key?, prompt_cache_options?, text?, client_metadata?, access_programs?.
Note: [CX] struct excerpt shows no `instructions` field in this newest main (it appears to move instructions elsewhere, e.g. developer message / "Responses Lite"); older and all third-party clients send `instructions` and [LUNA] says it is REQUIRED. Treat `instructions` as required: SOLID for proxies, UNVERIFIED for newest official CLI.

Fields a proxy should send:
- model: slug string. Accepted names seen: gpt-5.1, gpt-5.1-codex, gpt-5.1-codex-mini, gpt-5.1-codex-max, gpt-5.2, gpt-5.2-codex, codex-mini-latest ([OCA] normalizeModel). Newer slugs (gpt-5.x, "GPT-5.6 Sol" with 372K context per [CLAUDECODEX]) exist: UNVERIFIED. Authoritative list = GET /models for the logged-in plan. Non-codex-plan models (e.g. gpt-4.1) are not accepted: UNVERIFIED.
- instructions: string, non-empty ([LUNA], [OCA] sets from codex prompt). [IRON]: Anthropic/system messages are joined with blank lines into `instructions`, never into `input`.
- input: LIST of items, never a plain string ([LUNA]).
- stream: true. store: false ("ChatGPT backend REQUIRES store=false": [OCA], [LUNA], [IRON], [CX] store=false).
- tools: array of `{type:"function", name, description, parameters}` (flat, not nested under `function`) ([IRON]); omit key when no tools. Every parameters schema should have `"additionalProperties": false` or the backend returns 400 ([LUNA]; single source, UNVERIFIED for non-strict relaxations).
- tool_choice: `"auto"` (official client always sends "auto" [CX]; [IRON] default auto). Other values (required / {type:function,name}): UNVERIFIED on this backend.
- parallel_tool_calls: bool; [CX] sends prompt.parallel_tool_calls. Model supports flag in /models.
- reasoning: `{effort, summary}`. summary default "auto" ([OCA]); effort values low/medium/high/xhigh; some models reject some values: codex-mini only medium/high, xhigh->high where unsupported, none->low, minimal->low ([OCA] getReasoningConfig). [CX] also has reasoning.context (auto/current_turn/all_turns), UNVERIFIED relevance.
- include: `["reasoning.encrypted_content"]` ([CX], [OCA] always appends it).
- text: `{verbosity: "low"|"medium"|"high"}` default medium ([CX], [OCA]); optional `format` json_schema.
- prompt_cache_key: string (stable per conversation) enables caching ([CX], [OCA]); also sent as session_id/conversation_id headers ([OCA]). Caching effect: UNVERIFIED beyond that.
- service_tier: optional, skip.

Fields to REMOVE/avoid: max_output_tokens, max_completion_tokens ([OCA] unsets them: backend rejects/ignores - SOLID per [OCA] only), temperature/top_p (not in [CX] struct; UNVERIFIED rejection), previous_response_id (store=false makes it unusable; CLIProxyAPI deletes it - source file not read: UNVERIFIED), item `id` fields and `item_reference` items ([OCA] strips ids/references because nothing is stored).

Input item shapes ([IRON], [CX] ResponseItem):
- `{type:"message", role:"user", content:[{type:"input_text",text}, {type:"input_image", image_url}]}`
- `{type:"message", role:"assistant", content:[{type:"output_text",text}]}`
- `{type:"message", role:"developer"|"system"...}` developer role used by [OCA]; system content better in `instructions`.
- `{type:"function_call", call_id, name, arguments:"<json string>"}`
- `{type:"function_call_output", call_id, output:"<string>"}`
- reasoning items `{type:"reasoning", summary:[...], encrypted_content}`: see pitfalls (section 5).
Orphaned function_call_output (no matching call) is rejected -> [OCA] converts such to messages (normalizeOrphanedToolOutputs).

## 3. Streaming (SSE)

Each frame: `event: <type>` + `data: {json}` where json.type == event name (standard Responses API). Unknown events should be ignored ([IRON], [CX]).
Events handled by official client ([CX] codex-api/src/sse/responses.rs, SOLID):
- response.created; response.in_progress (ignored)
- response.output_item.added / response.output_item.done (item = message | reasoning | function_call | custom_tool_call ...)
- response.output_text.delta {delta, item_id}
- response.reasoning_summary_part.added {summary_index}; response.reasoning_summary_text.delta {delta, summary_index}; response.reasoning_summary_text.done {text}; response.reasoning_text.delta {delta, content_index}
- Function calls: output_item.added with item {type:"function_call", id, call_id, name} then response.function_call_arguments.delta {item_id, delta} (deltas carry item_id, NOT call_id: [IRON]) then response.function_call_arguments.done; official client ignores the args deltas and uses output_item.done item (full arguments string). A proxy may stream deltas ([IRON]) or wait for output_item.done.
- response.completed: response {id, usage{input_tokens, output_tokens, total_tokens, input_tokens_details{cached_tokens, cache_write_tokens?}, output_tokens_details{reasoning_tokens}}} ([CX], [IRON]).
- response.incomplete: response.incomplete_details.reason (content_filter -> filtered; interrupted -> completed with end_turn false; other e.g. max tokens) ([CX]).
- response.failed: response.error {code, message}. Codes seen: context_length_exceeded (fatal), insufficient_quota (fatal), rate_limit_exceeded (retry delay parsed from message text), slow_down, usage_not_included, invalid_prompt, cyber_policy, bio_policy ([CX] sse/responses.rs tests, protocol/src/error.rs).
- `error` event (top-level) is also handled ([CX]).
- codex.rate_limits event {type:"codex.rate_limits", ...} carries rate-limit snapshot ([CX] rate_limits.rs). Ignorable.
- Response headers with limits: x-codex-primary-used-percent, x-codex-primary-window-minutes, x-codex-primary-reset-at, x-codex-secondary-* (same three), x-codex-credits-has-credits/unlimited/balance, x-codex-promo-message, x-codex-rate-limit-reached-type ([CX] rate_limits.rs). Useful for a usage indicator.

HTTP errors:
- 400: missing model/input list/instructions/store, non-strict tool schema ([LUNA]).
- 401: access token expired -> refresh once and retry ([IRON], [CX] auth manager).
- 429 plain rate limit: body `{"error":{"message":"...try again after 60.6 seconds.","type":"invalid_request_error","param":null,"code":"rate_limit_exceeded"}}` - retry delay only in message text ([ISSUE9135]; that log was an API-style 429).
- Subscription usage limit (5h / weekly window): codes `usage_limit_reached`, `usage_not_included` appear in error.code/type; [OCA] notes the backend sometimes answers these with HTTP 404 and remaps to 429 (regex `usage_limit_reached|usage_not_included|rate_limit_exceeded|usage limit`). Body fields plan_type / resets_at / resets_in_seconds: UNVERIFIED (the CLI's UsageLimitReachedError holds plan_type, resets_at, limit_window_minutes [CX protocol/src/error.rs], but the wire JSON shape was not seen; no source confirmed `resets_in_seconds`). Treat usage limit as non-retryable ([CX] retry_delay None). Parse error.code + error.message defensively; also read x-codex-* headers.

## 4. Auth

auth.json ([AUTHDOC], [CX] login/src/auth/storage.rs):
- Path `$CODEX_HOME/auth.json`, CODEX_HOME defaults `~/.codex`. Storage mode setting cli_auth_credentials_store = file | keyring | auto | ephemeral; with keyring the file may not exist.
- Top-level field names: `auth_mode`, `OPENAI_API_KEY`, `tokens`, `last_refresh`, plus newer optional `agent_identity`, `personal_access_token`, `bedrock_api_key`, `bedrock_access_keys`.
- `tokens` field names: `id_token`, `access_token`, `refresh_token`, `account_id`; newer optional `oauth_provenance` {issuer, client_id}, `login_owner_id` ([CX] token_data.rs).
- OpenAI says treat auth.json like a password; copying it to a headless machine is a documented fallback ([AUTHDOC]).

Refresh ([CX] login/src/auth/manager.rs, [OCA] auth.ts):
- POST https://auth.openai.com/oauth/token (override env CODEX_REFRESH_TOKEN_URL_OVERRIDE) - SOLID.
- client_id `app_EMoamEEZ73f0CkXaXp7hrann` (public Codex CLI client id; override env CODEX_APP_SERVER_LOGIN_CLIENT_ID) - SOLID ([CX], [OCA], [LUNA]).
- Body: [OCA] form-urlencoded `grant_type=refresh_token&refresh_token=<rt>&client_id=<id>`; official CLI sends JSON (TokenEncoding::Json, 45 s timeout) with refresh_token (+ grant_type/client_id inside crate::oauth, not seen). Both encodings: UNVERIFIED which the server insists on; form encoding is proven by [OCA]. Optional `scope` not required.
- Response: new access_token, id_token, refresh_token (rotating; persist the new refresh_token and `last_refresh` atomically, serialize refreshes with a lock to avoid racing the same refresh token - [IRON]).
- Timing: official CLI refreshes proactively when token age > TOKEN_REFRESH_INTERVAL = 8 (days, per last_refresh; unit not stated in excerpt - UNVERIFIED) and treats access token as near expiry within 5 minutes of JWT `exp` ([CX] CHATGPT_ACCESS_TOKEN_REFRESH_WINDOW_MINUTES=5). Robust approach: decode access_token exp, refresh if < 5 min left, and on any 401 refresh once and retry.
- If the CLI itself also uses the same auth.json, refreshing from a proxy can invalidate the CLI's copy (rotating refresh token); [CLAUDECODEX] therefore keeps its own separate login. Recommend the same, or only read-refresh with a lock.

Account id: JWT (id_token, also present in access_token payload) base64url-decode middle segment, claim namespace `https://api.openai.com/auth`, field `chatgpt_account_id` ([CX] token_data.rs, [LUNA], secondary search). Other fields there: chatgpt_plan_type, chatgpt_user_id (fallback user_id), chatgpt_account_is_fedramp. No signature check needed. `tokens.account_id` in auth.json is the same value (UNVERIFIED equality in all cases).

Login flow (only if ForemanKit needs its own): PKCE authorize https://auth.openai.com/oauth/authorize, redirect http://localhost:1455/auth/callback, scope `openid profile email offline_access`, extra params id_token_add_organizations=true, codex_cli_simplified_flow=true, originator=codex_cli_rs; code exchange grant_type=authorization_code with code_verifier ([OCA], [LUNA]). Device-code flow exists (`codex login --device-auth` style; [CLAUDECODEX] "auth device").

## 5. Mapping Anthropic Messages <-> Responses (design notes)

Request:
- system (string or text blocks) -> `instructions` (join with blank lines) [IRON]. Strip Claude-Code-specific cache_control.
- user text block -> message role user, content input_text. image block (base64/url) -> input_image {image_url: "data:<mime>;base64,..." or URL} [IRON].
- assistant text -> message role assistant, output_text. assistant tool_use -> function_call {call_id=tool_use.id, name, arguments=json.dumps(input)}.
- user tool_result -> function_call_output {call_id=tool_use_id, output=string}. Flatten content blocks to text; empty result -> send a non-empty placeholder such as "(no output)" (empty output rejected/orphan risk: UNVERIFIED but proxy authors report it; [OCA] orphan handling). Preserve order: output must follow its call. Orphan outputs (call trimmed from history) -> convert to plain user message.
- tools: `{name, description, input_schema}` -> `{type:"function", name, description, parameters: input_schema}` with additionalProperties:false added on every object level (recursive) [LUNA]. If original schema has optional properties, strict-mode style `required` handling is UNVERIFIED (this backend is NOT confirmed to enforce strict:true; [IRON] sends no `strict`). gpt-5.2-codex fills optional params with empty strings: strip "" values recursively before returning tool_use input [IRON].
- tool_choice: auto -> "auto"; any/tool -> UNVERIFIED (try "required"/{type:"function",name}); none -> omit tools.
- thinking {budget_tokens} -> reasoning.effort (map budget bands to low/medium/high/xhigh), reasoning.summary "auto"; always include reasoning.encrypted_content.
- max_tokens, stop_sequences, temperature, top_p, top_k: drop (not supported; [OCA] removes max_output_tokens). Enforce max_tokens/stop sequences client side by truncating the stream if desired.
- metadata, anthropic-beta, cache_control: drop. Use stable prompt_cache_key (e.g. hash of session) for caching.
- Reasoning replay: with store=false, reasoning items have server ids that cannot be referenced; [LUNA]/[OCA] drop reasoning items and all ids from replayed input. Official CLI instead replays reasoning items carrying encrypted_content (include=reasoning.encrypted_content) - possible for better quality, UNVERIFIED for a proxy (needs Anthropic thinking-block signature round trip: store encrypted_content in the thinking block `signature` field).

Streaming back (Anthropic SSE):
- response.created -> message_start (usage input_tokens placeholder 0).
- first output_text.delta -> content_block_start text, then content_block_delta text_delta; output_item.done message -> content_block_stop.
- reasoning_summary_text.delta -> content_block_start thinking + thinking_delta; summary_part.added with summary_index>0 -> new line/new block; close on done.
- output_item.added function_call -> content_block_start tool_use {id=call_id, name, input:{}}; function_call_arguments.delta -> input_json_delta (key by item_id); output_item.done -> content_block_stop.
- response.completed -> message_delta {stop_reason: "tool_use" if any function_call else "end_turn", usage{input_tokens, output_tokens}} + message_stop. cached_tokens -> cache_read_input_tokens.
- response.incomplete -> stop_reason "max_tokens" (reason max) or error for content_filter. response.failed / error -> Anthropic `event: error` {type:"error", error:{type, message}}; map rate_limit/usage_limit to rate_limit_error (HTTP 429), context_length_exceeded to invalid_request_error "prompt is too long", 401 to authentication_error.
- Pitfalls from authors: delta events use item_id not call_id [IRON]; non-strict schema 400 [LUNA]; ids must be stripped [OCA]; backend sometimes returns 404 for usage limit [OCA]; context cap 372K tokens on newest model ([CLAUDECODEX]); token refresh race [IRON]; upgrading/relogin resets login 401 ([CLAUDECODEX]); idle timeout per SSE event needed [IRON].
- Additional hints from CLIProxyAPI / @pikoloo/codex-proxy: NOT fetched successfully in this research (source file for header/body details was only a stub). UNVERIFIED.

## 6. Terms of service and risk

- OpenAI primary doc [AUTHDOC]: ChatGPT sign-in is for Codex CLI/IDE/cloud; for programmatic/CI use "continue using Platform API keys"; Enterprise admins may create Codex access tokens for trusted scripts. No statement permitting or forbidding third-party proxies using the ChatGPT login. SOLID that no explicit permission exists in that doc.
- Secondary (UNVERIFIED, not OpenAI primary): a New Stack article dated 2026-09-29 reports OpenAI making it easier to use ChatGPT subscriptions in third-party tools (Amp, Devin, Lovable, OpenClaw) drawing from plan usage. Another analysis (yage.ai/share/chatgpt-subscription-oauth-en-20261013.html) says terms neither permit nor forbid; tolerance not commitment. Unverified claim of partnerships with OpenCode/RooCode (zenn.dev article).
- Proxy author warnings: [CLAUDECODEX] "gray area", personal local use only, never expose as public API or resell; [IRON] "may violate scope/ToS, may break without notice"; [LUNA] backend undocumented; one wrapper warns of possible account action.
- Contrast: Anthropic (Feb 2026 per puter.com tutorial, secondary) forbids subscription OAuth in third-party tools; OpenAI has no such change in sources found.
- Practical risks: private endpoint churn, refresh-token rotation conflicts with the real CLI, rate/usage limits shared with Codex usage on the plan, account action risk. Mitigate: personal use, own login copy, low concurrency, honest originator/UA, kill switch.

## Gaps to close before building (open questions)
1. Exact wire shape of subscription usage-limit error body (resets_at / resets_in_seconds) - capture one real 429.
2. Whether `instructions` is still mandatory on the newest backend and which model slugs the owner's plan lists in /models.
3. Exact UA/version/session header names the current CLI sends; whether originator must be codex_cli_rs.
4. Refresh body encoding (form vs JSON) - test both; form is proven by [OCA].
5. tool_choice other than auto; temperature/top_p handling; non-strict schema leniency.
