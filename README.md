<h1 align="center">gemini-webapi-mcp</h1>

<p align="center">
  MCP server for Google Gemini — image generation/editing, chat and file analysis via browser cookies.<br>
  No API keys. Free.
</p>

<p align="center">
  <a href="https://github.com/AndyShaman/gemini-webapi-mcp/blob/main/LICENSE"><img src="https://img.shields.io/github/license/AndyShaman/gemini-webapi-mcp?style=flat-square&color=green" alt="License"></a>
  <img src="https://img.shields.io/badge/python-3.10+-blue?style=flat-square&logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/MCP-compatible-8A2BE2?style=flat-square" alt="MCP">
  <a href="https://github.com/AndyShaman/gemini-webapi-mcp/stargazers"><img src="https://img.shields.io/github/stars/AndyShaman/gemini-webapi-mcp?style=flat-square&color=yellow" alt="Stars"></a>
</p>

<p align="center">
  <a href="https://t.me/AI_Handler"><img src="https://img.shields.io/badge/Telegram-Author's_Channel-2CA5E0?style=for-the-badge&logo=telegram&logoColor=white" alt="Telegram"></a>
  &nbsp;
  <a href="https://www.youtube.com/channel/UCLkP6wuW_P2hnagdaZMBtCw"><img src="https://img.shields.io/badge/YouTube-Author's_Channel-FF0000?style=for-the-badge&logo=youtube&logoColor=white" alt="YouTube"></a>
</p>

---

## Fork notes (puppe1990)

This fork adds:

- **Full signed-in cookie jar.** Google now rejects `batchexecute` with HTTP 400 when only `__Secure-1PSID` / `__Secure-1PSIDTS` are sent. The server resolves every cookie the browser would send to `gemini.google.com` (`SID`, `HSID`, `SSID`, `APISID`, `SAPISID`, `OSID`, `COMPASS`, ...) and applies each cookie with its proper domain.
  - `GEMINI_BROWSER` — comma-separated browsers read via `browser-cookie3` (default `brave,chrome`).
  - `GEMINI_COOKIES` — explicit full `Cookie` header (takes priority over browsers).
  - `GEMINI_COOKIE_FILE` — optional cookie DB path for browsers supported by `browser-cookie3`.
- **Image CDN downloads (HTTP 403 fix).** `GeneratedImage.cookies` was coerced to a plain `dict` by Pydantic, making `Image.save()` rebuild every cookie under `.google.com` and leak `OSID`/`COMPASS` to the `lh3.google.com` redirect hop. The server now passes the client's domain-scoped `Cookies` jar explicitly to `image.save()`.
- **Watermark noise floor.** Reverse-alpha removal now ignores fitted opacity below `0.05` so clean images are not touched (measured real marks are `0.18–0.50`). The stale watermark tests were rewritten against the current shape-based API.
- **Python 3.12 pin** (`.python-version`) because `orjson 3.11.9` fails to build on Python 3.15.
- **Text request deadline.** `GEMINI_TEXT_TIMEOUT` configures the total time allowed for chat, file analysis and URL analysis, including retries. It defaults to 180 seconds. `GEMINI_WATCHDOG_TIMEOUT` (default 180) is also the curl HTTP timeout, so a dead stream fails in 180s instead of hanging on `curl: (28)` for 300s. After that timeout the cached client is dropped.
- **No cookie rotation.** `client.init` uses `auto_refresh=False` so the library does not POST `accounts.google.com/RotateCookies` every 9 minutes. That rotate invalidates `__Secure-1PSIDTS` on Google's side while Brave still holds the old cookie, which signs Gmail/YouTube out.
- **Usage quota.** `gemini_usage` reads the short (~5h) compute meter via BardChatUi `CheckGeminiQuota` (`rpcid qpEbW`) and overlays the official `/usage` weekly bar via `jSf9Qc` (kind 2). RPC error 7 (permission denied) recreates the client and retries once. If the weekly hop fails, `weekly` stays `null` and the 5h snapshot still returns.
- **Quota CLI.** `uv run python -m gemini_webapi_mcp.quota` (console script `gemini-usage`) prints one JSON object on stdout, the same shape as `gemini_usage`. Exit 0 on success; a short stderr line and a non-zero exit on failure. Cookie values never appear on stderr.

Run tests:

```bash
uv run --with pytest pytest -q
npm run ci
```

Fork: https://github.com/puppe1990/gemini-webapi-mcp · Upstream: https://github.com/AndyShaman/gemini-webapi-mcp

---

## Features

- **Image generation** from text descriptions (Nano Banana 2 with aspect ratio support)
- **2x resolution** — automatically downloads upscaled version (2048x2048 → 2816x1536 and above)
- **Image editing** — send an image + prompt to get a modified version
- **File analysis** — video, images, PDF, documents
- **Text chat** with Gemini (Flash, Pro, Flash-Thinking)
- **Auto watermark removal** — Gemini's sparkle mark is stripped by a built-in deterministic Reverse Alpha Blending pass (no external binaries, ML models, or downloads)
- **Auto-authentication** via Chrome browser cookies

## Quick Start

### 1. Log into Gemini

Open Chrome, go to [gemini.google.com](https://gemini.google.com) and sign in.

### 2. Install the MCP server

**From GitHub (no clone needed):**

```bash
uv run --with "gemini-webapi-mcp @ git+https://github.com/AndyShaman/gemini-webapi-mcp.git" gemini-webapi-mcp
```

**Local install:**

```bash
git clone https://github.com/AndyShaman/gemini-webapi-mcp.git
cd gemini-webapi-mcp
uv sync
uv run gemini-webapi-mcp
```

### 3. Add MCP config

<details>
<summary><b>Claude Code</b></summary>

```bash
claude mcp add-json gemini '{"command":"uv","args":["run","--with","gemini-webapi-mcp @ git+https://github.com/AndyShaman/gemini-webapi-mcp.git","gemini-webapi-mcp"]}'
```

Or add manually to `.mcp.json` in your project root:

```json
{
  "mcpServers": {
    "gemini": {
      "command": "uv",
      "args": [
        "run",
        "--with",
        "gemini-webapi-mcp @ git+https://github.com/AndyShaman/gemini-webapi-mcp.git",
        "gemini-webapi-mcp"
      ]
    }
  }
}
```

</details>

<details>
<summary><b>Claude Desktop</b></summary>

Add to Claude Desktop config:

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

```json
{
  "mcpServers": {
    "gemini": {
      "command": "uv",
      "args": [
        "run",
        "--with",
        "gemini-webapi-mcp @ git+https://github.com/AndyShaman/gemini-webapi-mcp.git",
        "gemini-webapi-mcp"
      ]
    }
  }
}
```

</details>

<details>
<summary><b>Other MCP clients</b></summary>

Use the standard MCP stdio config:

```json
{
  "mcpServers": {
    "gemini": {
      "command": "uv",
      "args": [
        "run",
        "--with",
        "gemini-webapi-mcp @ git+https://github.com/AndyShaman/gemini-webapi-mcp.git",
        "gemini-webapi-mcp"
      ]
    }
  }
}
```

Config file path depends on your MCP client.

</details>
**Local install (after cloning)** — replace args with:

```json
"args": ["--directory", "/path/to/gemini-webapi-mcp", "run", "gemini-webapi-mcp"]
```

### 4. Install the skill for Claude Code (optional)

The [`skill/`](skill/) folder contains a Claude Code skill — prompting tips, tool documentation and an image generation guide. The skill auto-activates when working with Gemini.

```bash
cp -r skill ~/.claude/skills/gemini-mcp
```

### 5. Verify

Run the server manually — if it initializes without errors, everything works:

```bash
uv run --with "gemini-webapi-mcp @ git+https://github.com/AndyShaman/gemini-webapi-mcp.git" gemini-webapi-mcp
```

Then open Claude Code or Claude Desktop and try: _"Generate a watercolor cat image with Gemini"_.

## Authentication

The server reads cookies from Chrome automatically via `browser-cookie3`.

> **Multiple Google accounts?** Set `GEMINI_ACCOUNT_INDEX` — the account number from Chrome (0 = first, 1 = second, ...). Check the order by clicking your avatar on gemini.google.com.

> **Gemini answers "Are you signed in?" or error 1096 while Chrome is logged in?** The server takes cookies from the `.google.com` domain only (since 2026-09-21); on an older version, cookies of Google country domains in Chrome (`.google.com.bd`, `.google.co.uk` …) break auth — update the server.

If cookie auto-detection fails, set them manually:

1. Open Chrome DevTools on gemini.google.com → Application → Cookies
2. Copy `__Secure-1PSID` and `__Secure-1PSIDTS` values
3. Add to your MCP config:

```json
{
  "mcpServers": {
    "gemini": {
      "command": "uv",
      "args": [
        "run",
        "--with",
        "gemini-webapi-mcp @ git+https://github.com/AndyShaman/gemini-webapi-mcp.git",
        "gemini-webapi-mcp"
      ],
      "env": {
        "GEMINI_PSID": "your__Secure-1PSID_value",
        "GEMINI_PSIDTS": "your__Secure-1PSIDTS_value"
      }
    }
  }
}
```

## Environment Variables

| Variable               | Description                                      | Default          |
| ---------------------- | ------------------------------------------------ | ---------------- |
| `GEMINI_PSID`          | Cookie value `__Secure-1PSID`                    | auto from Chrome |
| `GEMINI_PSIDTS`        | Cookie value `__Secure-1PSIDTS`                  | auto from Chrome |
| `GEMINI_LANGUAGE`      | Gemini response language (`ru`, `en`, `ja`, ...) | `en`             |
| `GEMINI_ACCOUNT_INDEX` | Google account index (0, 1, 2, ...)              | `0`              |

## High Resolution (2x)

The server automatically requests an upscaled version of each generated image — the same mechanism used by the "Download" button in Gemini's web interface. Google performs server-side upscaling, delivering images at 2x resolution:

| Model                 | Native    | 2x (downloaded) |
| --------------------- | --------- | --------------- |
| Flash-Thinking (16:9) | 1408x768  | 2816x1536       |
| Flash-Thinking (9:16) | 768x1376  | 1536x2752       |
| Flash-Thinking (1:1)  | 1024x1024 | 2048x2048       |

If the 2x version is unavailable (timeout, network error), the server automatically falls back to native resolution.

## Watermark Removal

Gemini adds a sparkle watermark (4-point star) to the bottom-right corner of generated images. The server removes it with a built-in reverse alpha-blend — `original = (L − A·shape·255) / (1 − A·shape)` — with no external binaries, ML models, or downloads.

The mark is always stamped at one of two fixed corner anchors — **96 px** or **32 px** from the bottom-right (absolute offsets that don't depend on resolution; the logo is 48 px, ×2 when 2x-upscaled). The server does **not** detect the mark by a correlation threshold — that's unreliable on bright backgrounds, where a faint translucent star barely contrasts. Instead it deterministically processes **both anchors**:

1. **per-image opacity** — the mark's strength is fit from the frame itself (`L = bg + A·shape·(255−bg)`, least-squares); on an empty anchor `A ≈ 0`, so the subtraction is a no-op;
2. **reverse alpha-blend** at the anchor;
3. **|corr| self-check** — a subtraction is accepted only if it _reduces_ the correlation with the star shape; otherwise it is reverted. It can never damage an empty, textured, or coloured-content anchor.

The approach hard-codes no resolution-dependent values, so it works at any native resolution or aspect ratio — on light, dark, and coloured backgrounds alike.

The only calibrated invariant is the star shape in `src/gemini_webapi_mcp/assets/wm_alpha_edit.npy`. Set `GEMINI_WM_KEEP=1` to disable removal (keep the raw watermark).

## Tools

| Tool                    | Description                                                  |
| ----------------------- | ------------------------------------------------------------ |
| `gemini_generate_image` | Generate new or edit existing images                         |
| `gemini_upload_file`    | Analyze files — video, images, PDF, documents                |
| `gemini_analyze_url`    | Analyze URLs — YouTube videos, webpages, articles            |
| `gemini_chat`           | Text chat (single or multi-turn)                             |
| `gemini_start_chat`     | Start a multi-turn session                                   |
| `gemini_usage`          | Usage quota (short ~5h compute window + weekly `/usage` bar) |
| `gemini_reset`          | Re-initialize client on auth errors                          |

## Models

| Model               | Default for         | Notes                                                                                 |
| ------------------- | ------------------- | ------------------------------------------------------------------------------------- |
| `gemini-auto`       | chat, file analysis | Default for chat; legacy `gemini-3.0-flash`/`gemini-3.0-pro` accepted as aliases      |
| `gemini-4-hydrogen` | image generation    | Nano Banana 2, supports aspect ratios; legacy `gemini-3.0-flash-thinking` is an alias |

## Usage Examples

Once configured, Claude calls the right tools automatically. Just ask in chat:

| Task                 | What to tell Claude                                                 |
| -------------------- | ------------------------------------------------------------------- |
| Generate an image    | _"Generate a watercolor cat with Gemini"_                           |
| Edit an image        | _"Edit /path/to/cat.png with Gemini — make the cat gray"_           |
| Iterative refinement | _"Now make the background darker"_ (same conversation)              |
| Analyze a video      | _"Analyze this video with Gemini: https://youtube.com/watch?v=..."_ |
| Analyze a file       | _"Upload /path/to/doc.pdf to Gemini and summarize it"_              |

Tools that Claude will call:

```
gemini_generate_image(prompt="a cat in watercolor style")
gemini_generate_image(prompt="make it gray", files=["/path/to/cat.png"])
gemini_generate_image(prompt="make the background darker", conversation_id=["c_abc", "r_123", "rc_456"])
gemini_analyze_url(url="https://youtube.com/watch?v=...", prompt="Summarize this video")
gemini_upload_file(file_path="/path/to/doc.pdf", prompt="Summarize key points")
```

## Acknowledgements

This project is built on top of [gemini-webapi](https://github.com/HanaokaYuzu/Gemini-API) by [@HanaokaYuzu](https://github.com/HanaokaYuzu) (fork by [@xob0t](https://github.com/xob0t/Gemini-API) with curl_cffi support) — a reverse-engineered async Python wrapper for the Google Gemini web app. Licensed under AGPL-3.0.

The watermark-removal algorithm (Reverse Alpha Blending) was originally inspired by [`gwt-mini`](https://github.com/allenk/GeminiWatermarkTool) by [@allenk](https://github.com/allenk) (Allen Kuo, MIT License) and [gemini-watermark-remover](https://github.com/GargantuaX/gemini-watermark-remover) by [@GargantuaX](https://github.com/GargantuaX) (MIT License). The current version uses its own built-in implementation and calibrated alpha maps — no external binaries required.

## License

[AGPL-3.0](LICENSE) — free to use, modify, and distribute, provided the source code remains open.

**[@AndyShaman](https://github.com/AndyShaman)** · [gemini-webapi-mcp](https://github.com/AndyShaman/gemini-webapi-mcp)
