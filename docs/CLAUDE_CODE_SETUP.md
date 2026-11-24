# Claude Code & Anthropic SDK Setup

WebChat Bridge exposes an Anthropic-compatible `/v1/messages` API so coding agents such as **Claude Code** and the official `@anthropic-ai/sdk` / `anthropic` Python SDK can send prompts and tool calls through the bridge.

---

## 1. Environment Variables for Claude Code

Point Claude Code at your bridge URL using `AGENT_API_KEY` (never `ADMIN_API_KEY` — admin keys are rejected with `403` on `/v1/*`).

You can copy these exact lines directly from the **Connect** tab of the Admin Dashboard or `GET /admin/connection`.

### bash / zsh (Linux & macOS)

```bash
export ANTHROPIC_BASE_URL="http://localhost:8000"
export ANTHROPIC_AUTH_TOKEN="dev-agent-key-change-me"
export ANTHROPIC_MODEL="web-bridge"
export ANTHROPIC_SMALL_FAST_MODEL="web-bridge"

claude
```

For a deployed HTTPS backend, replace `http://localhost:8000` with `https://bridge.example.com` and use your production `AGENT_API_KEY`.

### PowerShell (Windows)

```powershell
$env:ANTHROPIC_BASE_URL = "http://localhost:8000"
$env:ANTHROPIC_AUTH_TOKEN = "dev-agent-key-change-me"
$env:ANTHROPIC_MODEL = "web-bridge"
$env:ANTHROPIC_SMALL_FAST_MODEL = "web-bridge"

claude
```

---

## 2. Verification with `curl`

Before launching Claude Code, verify health, model listing, non-streaming replies, and SSE streaming.

Set shell variables first:

```bash
BASE_URL="http://localhost:8000"
AGENT_KEY="dev-agent-key-change-me"
```

### Health & Models

```bash
curl -fsS "$BASE_URL/healthz"
curl -fsS "$BASE_URL/readyz"
curl -fsS "$BASE_URL/v1/models" -H "x-api-key: $AGENT_KEY"
```

### Non-Streaming `POST /v1/messages`

```bash
curl -fsS -X POST "$BASE_URL/v1/messages" \
  -H "Content-Type: application/json" \
  -H "x-api-key: $AGENT_KEY" \
  -d '{
    "model": "web-bridge",
    "max_tokens": 512,
    "messages": [
      {"role": "user", "content": "Reply with exactly: BRIDGE_OK"}
    ]
  }'
```

### Streaming (`"stream": true`) `POST /v1/messages`

Pass `-N` (`--no-buffer`) to `curl` to observe Anthropic SSE events (`message_start`, `content_block_start`, `content_block_delta`, `content_block_stop`, `message_delta`, `message_stop`) in real time:

```bash
curl -N -X POST "$BASE_URL/v1/messages" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $AGENT_KEY" \
  -d '{
    "model": "web-bridge",
    "max_tokens": 512,
    "stream": true,
    "messages": [
      {"role": "user", "content": "Count from 1 to 3 briefly."}
    ]
  }'
```

### Token Counting (`POST /v1/messages/count_tokens`)

```bash
curl -fsS -X POST "$BASE_URL/v1/messages/count_tokens" \
  -H "Content-Type: application/json" \
  -H "x-api-key: $AGENT_KEY" \
  -d '{
    "model": "web-bridge",
    "messages": [{"role": "user", "content": "Hello world"}]
  }'
```

---

## 3. Notes & Limitations

- **Single-Browser Serialization (FIFO):** All requests share one persistent Playwright browser context protected by a single lock. Concurrent requests from multiple agents or sub-tasks are queued sequentially (up to `QUEUE_MAX_SIZE`, returning `529 overloaded_error` when full or paused).
- **Web Chat Latency:** Each turn waits for the web UI response to complete and stabilize (`REPLY_STABLE_SECONDS`), so responses typically take several seconds to ~1 minute depending on the target site and prompt size.
- **Text-Based Tool Protocol:** Declared `tools` are serialized into the prompt with strict `@@TOOL_CALL@@{...}@@END@@` formatting instructions. If the chat model produces malformed tool JSON or an undeclared tool name, the bridge performs **one** automatic correction retry before falling back to plain text.
- **Image Blocks Omitted:** Image content blocks in Anthropic message arrays are replaced with `[image omitted]` rather than uploaded to the web chat UI.
- **Estimated Token Usage:** `usage.input_tokens`, `usage.output_tokens`, and `/v1/messages/count_tokens` use a character-length heuristic (`max(1, chars // 4)`).
- **Key Isolation & Rotation:** Rotating the agent key in the Admin Dashboard (`POST /admin/keys/rotate-agent`) takes effect immediately and persists to `<DATA_DIR>/agent_key.txt`. Update `ANTHROPIC_AUTH_TOKEN` after rotating.
- **Pause on Auth/Captcha:** If the browser session logs out, hits a captcha, or is rate-limited, `/v1/messages` rejects requests with `529 overloaded_error` until you resolve the prompt via noVNC and resume the queue.
