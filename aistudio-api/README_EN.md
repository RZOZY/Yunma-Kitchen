# aistudio-api

<p align="center">
  <a href="https://github.com/DeconstructedCube/aistudio-api"><img src="https://img.shields.io/badge/API-Gemini%20v1beta-4285F4?style=flat-square&logo=google" alt="Gemini API"></a>
  <a href="https://deepwiki.com/DeconstructedCube/aistudio-api"><img src="https://img.shields.io/badge/DeepWiki-Docs-5B68E4?style=flat-square" alt="DeepWiki"></a>
  <a href="https://fastapi.tiangolo.com/"><img src="https://img.shields.io/badge/Framework-FastAPI-009688?style=flat-square&logo=fastapi" alt="FastAPI"></a>
  <a href="https://docs.astral.sh/uv/"><img src="https://img.shields.io/badge/Python-3.11%2B%20%7C%20uv-261230?style=flat-square&logo=python" alt="Python uv"></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-green?style=flat-square" alt="License"></a>
</p>

<p align="center">
  Headless engine for Yunma Kitchen with Gemini and OpenAI-compatible APIs.
</p>

<p align="center">
  <a href="./README.md">中文文档</a>
</p>

---

## Table of Contents

- [Features](#features)
- [Architecture & Documentation](#architecture--documentation)
- [Quick Start](#quick-start)
  - [Android (Termux)](#android-termux)
  - [Windows](#windows)
  - [Linux / macOS](#linux--macos)
  - [Docker Deployment](#docker-deployment)
- [Obtaining & Importing Account Credentials (Cookies)](#obtaining--importing-account-credentials-cookies)
- [Third-Party Client Setup Guide (NextChat / Cherry Studio)](#third-party-client-setup-guide-nextchat--cherry-studio--one-api)
- [Configuration & Environment Variables](#configuration--environment-variables)
- [API Usage Examples](#api-usage-examples)
  - [cURL](#curl)
  - [Python SDK (google-genai)](#python-sdk-google-genai)
  - [Function Calling](#function-calling)
- [Management API](#management-api)
- [Development & Testing](#development--testing)
- [Credits & Acknowledgments](#credits--acknowledgments)
- [License](#license)

---

## Features

| Feature | Description |
|---|---|
| **Gemini API Compatibility** | Supports `/v1beta/...` endpoints including Thinking, multimodal inputs, function calling, image generation, TTS audio synthesis, and video generation |
| **Dynamic Model Discovery** | Automatically synchronizes and discovers available models from upstream Google AI Studio |
| **Multi-Account Rotation** | Manages multiple accounts with automatic failover, per-model `HTTP 429` cooldown isolation, Pacific midnight reset, paid-tier preemption, and 7-minute periodic Cookie rotation (`RotateCookies`) |
| **Runtime State Persistence** | Model usage statistics (`stats.json`) and account `HTTP 429` cooldown & quota status (`rotator_state.json`) are automatically persisted to disk across restarts |
| **Downstream Parameter Fault Tolerance** | `drop_unsupported_params` automatically drops unsupported safety categories (e.g. `HARM_CATEGORY_CIVIC_INTEGRITY`) and tools to prevent `HTTP 400` errors |
| **Multi-Account Probing** | Extracts and verifies sub-accounts (`u/0`, `u/1`...) automatically when importing a multi-session Cookie |
| **Built-in Tools** | Supports official tools such as Google Search, Google Maps, URL Context, and Code Execution sandbox |
| **Local WAA IPC Signing** | Browserless architecture powered by local Go `waa-signer` (SpiderMonkey 152) over multiplexed stdio NDJSON IPC, with Firefox 152 headers and up to one authentication retry on `HTTP 403` |
| **Management API** | JSON endpoints for accounts, request metrics, rotation, quotas, and configuration |
> [!NOTE]
> **Memory Footprint**: Operating completely browserless, resident memory is only ~35 - 50 MB with sub-second cold start, running smoothly even on lightweight mobile Termux environments or entry-level servers.
## Architecture & Documentation

```
┌────────────────────────────────────────────────────────┐
│               Client (cURL / Python SDK)               │
└───────────────────────────┬────────────────────────────┘
                            │ /v1beta/models/...
┌───────────────────────────▼────────────────────────────┐
│              FastAPI HTTP Gateway (Port 8080)          │
├───────────────────────────┬────────────────────────────┤
│    Account Rotator        │    Chat & Wire Codec       │
│  (Sticky & 429 Isolation) │   (Protobuf-JSON / WAA)    │
└───────────────────────────┼────────────────────────────┘
                            │ Proof Mint & HTTP/2 Stream
┌───────────────────────────▼────────────────────────────┐
│       Browserless WAA Engine (waa-signer via stdio IPC)│
└───────────────────────────┬────────────────────────────┘
                            │ HTTPS / RPC
┌───────────────────────────▼────────────────────────────┐
│         Google AI Studio (alkalimakersuite-pa)         │
└────────────────────────────────────────────────────────┘
```

Technical reference documentation:

- [System Architecture Specification (ARCHITECTURE.md)](./docs/ARCHITECTURE.md): Layered architecture, request lifecycle, wire codec, and concurrency model.
- [Wire Protocol Reverse Engineering Specification (WIRE_SPECIFICATION.md)](./docs/WIRE_SPECIFICATION.md): Protobuf-JSON array mappings, field indices, multimodal Part structures, and Schema encoding.
- [BotGuard Verification Chain (BOTGUARD_VERIFICATION_CHAIN.md)](./docs/BOTGUARD_VERIFICATION_CHAIN.md): WAA challenge handshake, content hashing, snapshot signing, and upstream validation.
- [WAA VM Architecture & Signing Specification (WAA_VM_ARCHITECTURE.md)](./docs/WAA_VM_ARCHITECTURE.md): Polymorphic instruction set, 5-stage ARX stream key derivation, DOM probes, and `!proof` TLV schema.
- [Agent & Engineering Conventions (AGENT.md)](./AGENT.md): Strict type specifications, testing standards, and development guidelines.

---

## Quick Start

Run the following commands from the Yunma Kitchen repository root. After startup, check `GET http://127.0.0.1:8080/health` for `"status": "ok"`. The gateway serves the user portal at `/portal` and the admin console at `/admin/zy`. The engine serves API requests only.

### Android (Termux)

> [!TIP]
> **Download Notice**: Always install Termux from [F-Droid](https://f-droid.org/packages/com.termux/) or [GitHub Releases](https://github.com/termux/termux-app/releases). **Do NOT install from the Google Play Store** (the Play Store build is obsolete and will produce repository update errors).

Open Termux and run:

```bash
cd aistudio-api
bash install.sh
bash start.sh
```

For background operation, tap `Acquire Wakelock` in the Termux notification and disable battery optimization for Termux.

---

### Windows

Run these commands to install dependencies, build the signer, and start the engine.

```bat
cd aistudio-api
.\install.bat
.\start.bat
```

---

### Linux / macOS

```bash
cd aistudio-api
bash install.sh
bash start.sh
```

> Useful flags: `bash install.sh --start` (launch right after build), `bash install.sh --proxy http://127.0.0.1:7890`, `bash install.sh --rebuild`.

---

### Docker Deployment

Build the image from this checkout to run the headless engine. Publish the port on the loopback interface.

```bash
cd aistudio-api
docker build -t aistudio-api:local .
docker run -d \
  --name aistudio-api \
  --restart unless-stopped \
  -p 127.0.0.1:8080:8080 \
  -v aistudio-api-data:/app/data \
  aistudio-api:local
```

---

## Obtaining & Importing Account Credentials (Cookies)

In the gateway admin console at `/admin/zy`, use `yunma-kitchen-local-login.bat` or import existing cookies. Check the resulting account list through the engine's authenticated `GET /api/accounts` endpoint.

---

## Third-Party Client Setup Guide (NextChat / Cherry Studio / One API)

For local testing, use the configured API key and choose a model returned by the matching model list.

| Protocol | Local base URL | Model list |
|---|---|---|
| Gemini | `http://127.0.0.1:8080/v1beta` | `GET /v1beta/models` |
| OpenAI-compatible | `http://127.0.0.1:8080/v1` | `GET /v1/models` |

## Configuration & Environment Variables

### Environment Variables
| Variable | Type | Default | Description |
|---|---|---|---|
| `AISTUDIO_PORT` | int | `8080` | HTTP service listening port |
| `AISTUDIO_WEB_PASSWORD` | string | `""` | Password for authenticated management API calls |
| `AISTUDIO_PROXY` | string | `""` | Outbound proxy URL (`http://`, `https://`, or `socks5://`) |
| `AISTUDIO_DATA_DIR` | string | `data/` | Main data directory for persistent files (`/app/data` in Docker) |
| `AISTUDIO_ACCOUNTS_DIR` | string | `data/accounts` | Directory for storing account credentials |
| `AISTUDIO_STATS_FILE` | string | `data/stats.json` | Persistent storage file for model usage metrics |
| `AISTUDIO_ROTATOR_STATE_FILE` | string | `data/rotator_state.json` | Persistent storage file for account 429 cooldowns and dispatch states |
| `AISTUDIO_CONFIG_FILE` | string | `config.yaml` | Path to model rules and default tools configuration YAML |
| `AISTUDIO_PERSIST_STATS` | bool | `true` | Persist request and token usage metrics across service restarts |
| `AISTUDIO_PERSIST_ROTATOR` | bool | `true` | Persist account `HTTP 429` rate limit dates & cooldowns across restarts |
| `AISTUDIO_DEFAULT_TEXT_MODEL` | string | `gemini-3.7-flash` | Code default in `config.py`. Check the live model list for availability. |
| `AISTUDIO_STREAM_TIMEOUT_SEC` | int | `600` | Total streaming generation deadline in seconds |
| `AISTUDIO_TIMEZONE` | string | Auto | Wire protocol timezone (`America/Los_Angeles` by default) |
| `AISTUDIO_DUMP_REQUESTS` | bool | `false` | Dump API request/response exchanges to console logs (enabled via `DEBUG=1`) |
| `AISTUDIO_DUMP_FILE` | bool | `false` | Dump request/response exchanges to individual disk files |
| `AISTUDIO_DUMP_DIR` | string | `dumps/` | Target directory for dumped exchange files |

---

## API Usage Examples

The examples use `gemini-4-carbon`. Check `GET /v1beta/models` for available models. The default `AISTUDIO_STREAM_TIMEOUT_SEC=600` limits the full streaming generation to `600` seconds. Non-streaming generation has a separate `180`-second limit.

Supported authentication methods:
- Query param: `?key=YOUR_API_KEY`
- Header: `x-goog-api-key: YOUR_API_KEY`, `x-api-key: YOUR_API_KEY`, or `Authorization: Bearer YOUR_API_KEY`

### cURL

<details>
<summary><b>1. List Models</b></summary>

```bash
curl http://localhost:8080/v1beta/models \
  -H "x-goog-api-key: your-api-key"
```
</details>

<details>
<summary><b>2. Generate Content (Non-streaming)</b></summary>

```bash
curl http://localhost:8080/v1beta/models/gemini-4-carbon:generateContent \
  -H "x-goog-api-key: your-api-key" \
  -H "Content-Type: application/json" \
  -d '{
    "contents": [
      {
        "role": "user",
        "parts": [{"text": "Explain quantum computing in one sentence."}]
      }
    ]
  }'
```
</details>

<details>
<summary><b>3. Stream Generate Content (SSE)</b></summary>

```bash
curl http://localhost:8080/v1beta/models/gemini-4-carbon:streamGenerateContent?alt=sse \
  -H "x-goog-api-key: your-api-key" \
  -H "Content-Type: application/json" \
  -d '{
    "contents": [
      {
        "role": "user",
        "parts": [{"text": "Explain how Python asyncio works."}]
      }
    ]
  }'
```
</details>

---

### Python SDK (google-genai)

Using the official `google-genai` Python SDK:

```python
from google import genai

client = genai.Client(
    api_key="your-api-key",
    http_options={
        "api_version": "v1beta",
        "base_url": "http://localhost:8080",
    },
)

# 1. Streaming response
response = client.models.generate_content_stream(
    model="gemini-4-carbon",
    contents="What is reactive programming?",
)
for chunk in response:
    print(chunk.text, end="", flush=True)

# 2. Non-streaming response
result = client.models.generate_content(
    model="gemini-4-carbon",
    contents="Write a quicksort implementation in Python.",
)
print(result.text)
```

---

### Function Calling

```python
from google import genai
from google.genai import types

client = genai.Client(
    api_key="your-api-key",
    http_options={
        "api_version": "v1beta",
        "base_url": "http://localhost:8080",
    },
)

# Tool declaration
weather_tool = types.Tool(
    function_declarations=[
        types.FunctionDeclaration(
            name="get_current_weather",
            description="Get real-time weather conditions for a given location",
            parameters=types.Schema(
                type="OBJECT",
                properties={
                    "location": types.Schema(
                        type="STRING",
                        description="City name, e.g. 'San Francisco' or 'Tokyo'",
                    ),
                    "unit": types.Schema(
                        type="STRING",
                        enum=["celsius", "fahrenheit"],
                        description="Temperature unit",
                    ),
                },
                required=["location"],
            ),
        )
    ]
)

response = client.models.generate_content(
    model="gemini-4-carbon",
    contents="What is the weather in Tokyo right now?",
    config=types.GenerateContentConfig(tools=[weather_tool]),
)

if response.function_calls:
    for call in response.function_calls:
        print(f"Tool called: {call.name}")
        print(f"Arguments: {call.args}")
```

---

## Management API

Use `GET /auth/check` to check whether authentication is enabled. Send `Authorization: Bearer <AISTUDIO_WEB_PASSWORD>` with protected requests.

| Endpoint | Purpose |
|---|---|
| `GET /stats` | Usage statistics |
| `GET /api/requests` | Request history |
| `GET /rotation` | Account rotation status |
| `GET /rotation/tier-quotas`, `PUT /rotation/tier-quotas` | Read and update tier quotas |
| `GET /config` | Current engine settings |

---

## Development & Testing

Python quality checks and tests:

```bash
# Run code style & lint check
uv run ruff check .
# Run static type checking
uv tool run pyright src tests
# Run Python test suite
uv run pytest
# Run Go WAA signer unit tests
bash waa-signer/build.sh --test
```

---

## Credits & Acknowledgments

During reverse engineering, attestation protocol analysis, and gateway implementation, this project referenced and built upon the following open-source projects and community works:

- **[Mag1cFall/AIStudio2API](https://github.com/Mag1cFall/AIStudio2API)**: Provided the embedded SpiderMonkey 152 runtime and Firefox 152 DOM / WebIDL host environment implementation, along with the uTLS transport stack design. The standalone `waa-signer` module is extracted and adapted from its core logic.
- **[Lianues/aistudio-pg-bridge](https://github.com/Lianues/aistudio-pg-bridge)**: Pioneered the lightweight browserless WAA proof signing service concept and established the `/v1/proof/mint` API interface specification.
- **[spinsnow](https://waa.spinsnow.fun)**: Provided a public, stable Node.js VM WAA attestation relay service.
- **[Camoufox](https://github.com/daijro/camoufox)** & **[go-browserforge](https://github.com/brainplusplus/go-browserforge)**: Provided real-world browser fingerprint datasets and anti-fingerprinting generation algorithms.

---

## License

This project is licensed under the [MIT License](./LICENSE).
