# MCP Tools Reference

## gemini_chat

Text prompt to Gemini. Supports multi-turn and thinking mode.

**Parameters:**

| Param        | Required | Default       | Description               |
| ------------ | -------- | ------------- | ------------------------- |
| `prompt`     | yes      | —             | Text prompt               |
| `model`      | no       | `gemini-auto` | Model to use              |
| `session_id` | no       | —             | Session ID for multi-turn |

```
gemini_chat(prompt="Explain quantum computing")
```

Multi-turn:

```
gemini_chat(prompt="Now simpler", session_id="abc123")
```

Thinking mode (shows reasoning):

```
gemini_chat(prompt="Solve step by step: ...", model="gemini-4-hydrogen")
```

## gemini_start_chat

Start multi-turn session. Returns `session_id` for use in `gemini_chat`.

**Parameters:**

| Param   | Required | Default       | Description       |
| ------- | -------- | ------------- | ----------------- |
| `model` | no       | `gemini-auto` | Model for session |

```
gemini_start_chat()
gemini_start_chat(model="gemini-auto")
```

## gemini_generate_image

Generate new images or edit existing ones. Watermark removed automatically (built-in,
deterministic — see Output).

**Parameters:**

| Param             | Required | Default             | Description                                                    |
| ----------------- | -------- | ------------------- | -------------------------------------------------------------- |
| `prompt`          | yes      | —                   | Image description or editing instruction                       |
| `files`           | no       | —                   | List of file paths for image editing                           |
| `model`           | no       | `gemini-4-hydrogen` | Image model (Nano Banana 2, supports aspect ratios)            |
| `conversation_id` | no       | —                   | `[cid, rid, rcid]` from previous call for iterative refinement |

**Generate:**

```
gemini_generate_image(prompt="a serene mountain lake at sunset, oil painting style")
```

**Edit existing image:**

```
gemini_generate_image(prompt="make the sky purple", files=["/path/to/image.png"])
```

**Iterative refinement** (continue from previous generation):

```
gemini_generate_image(prompt="make it more dramatic", conversation_id=["c_xxx", "r_xxx", "rc_xxx"])
```

**Editing your OWN previous output — prefer `conversation_id` over re-passing `files`.**
To change something in an image Gemini just generated, pass back its `conversation_id`
instead of re-uploading the PNG via `files`. The model edits its own last output in place
(better fidelity). Use `files` only when the source is an ORIGINAL photo Gemini has not
produced.

**Output:** PNG saved to `~/Pictures/gemini/`, 2x upscaled resolution. Returns
`conversation_id` for continuation. The Gemini ✦ sparkle is removed automatically by the
server (built-in deterministic reverse alpha-blend; clean on any background). Both fixed
corner anchors (96 px and 32 px from the bottom-right) are processed every time with a
per-image opacity fit and a self-check that reverts any subtraction which does not reduce
the star correlation — no modes, no detection thresholds, no per-conversation state.
Set `GEMINI_WM_KEEP=1` to keep the watermark for diagnostics.

**Resolution (2x upscale):**

- 16:9: 2816x1536 (native 1408x768, auto-upscaled 2x)
- 9:16: 1536x2816 (native 768x1408, auto-upscaled 2x)
- 1:1: 2048x2048 (native 1024x1024, auto-upscaled 2x)
- Fallback to native if 2x unavailable

**Aspect ratio:** Include in prompt naturally: "wide landscape 16:9", "tall portrait 9:16". Do NOT specify model explicitly — the server picks the best image model automatically.

## gemini_upload_file

Upload file and ask Gemini about it. Supports video, images, PDF, documents.

**Parameters:**

| Param       | Required | Default                 | Description             |
| ----------- | -------- | ----------------------- | ----------------------- |
| `file_path` | yes      | —                       | Absolute path to file   |
| `prompt`    | no       | `"Describe this file."` | Question or instruction |
| `model`     | no       | `gemini-auto`           | Model to use            |

```
gemini_upload_file(file_path="/path/to/image.png", prompt="What is in this image?")
```

> For **image editing**, use `gemini_generate_image` with the `files` parameter instead.

## gemini_analyze_url

Analyze URL — YouTube videos, webpages, articles.

**Parameters:**

| Param    | Required | Default                     | Description                |
| -------- | -------- | --------------------------- | -------------------------- |
| `url`    | yes      | —                           | URL to analyze             |
| `prompt` | no       | `"Summarize this content."` | Question about the content |
| `model`  | no       | `gemini-auto`               | Model to use               |

```
gemini_analyze_url(url="https://youtube.com/watch?v=...", prompt="Summarize this video")
```

## gemini_usage

Read the signed-in Gemini web usage meter (short ~5h compute window plus weekly `/usage` bar). No parameters.

Calls BardChatUi `CheckGeminiQuota` (`rpcid qpEbW`) for the 5h meter and `jSf9Qc` (source-path `/usage`, kind 2) for the weekly bar. If the weekly hop fails, `weekly` stays `null`.

```
gemini_usage()
```

**Output JSON:**

| Field            | Meaning                                                           |
| ---------------- | ----------------------------------------------------------------- |
| `percent_used`   | RPC percent (Plus live 16 matched UI 17% after rounding 199/1200) |
| `used`           | `limit - remaining`                                               |
| `remaining`      | remaining in the window                                           |
| `limit`          | window cap (the larger of the two trailing numbers)               |
| `resets_at`      | UTC `YYYY-MM-DDTHH:MM:SSZ`                                        |
| `resets_at_unix` | reset epoch seconds                                               |
| `window`         | `short` if reset is within 6h, else `weekly`                      |
| `weekly`         | official `/usage` bar from `jSf9Qc` kind 2, else `null`           |

Never echo cookies, `SID`, `SAPISID`, `OSID`, or `at`.

## gemini_reset

Re-initialize client when cookies expire. No parameters.

```
gemini_reset()
```

**When to use:** Auth errors, 401/403 responses, "cookie expired" messages.

## Models

| Model               | Best for                  | Notes                                                                            |
| ------------------- | ------------------------- | -------------------------------------------------------------------------------- |
| `gemini-auto`       | Text chat, analysis       | Default for chat; legacy `gemini-3.0-flash`/`gemini-3.0-pro` accepted as aliases |
| `gemini-4-hydrogen` | Image generation, editing | Default for images; legacy `gemini-3.0-flash-thinking` is an alias               |

## Troubleshooting

| Problem                                      | Solution                                                                                                                                                          |
| -------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Auth error / cookies expired                 | `gemini_reset`                                                                                                                                                    |
| `gemini_usage` código 7 / permissão recusada | MCP recreates the client and retries once. If it repeats, log in at gemini.google.com in Brave and call `gemini_reset`.                                           |
| Stream interrupted / timeout                 | Curl and watchdog share `GEMINI_WATCHDOG_TIMEOUT` (default 180s). Chat/upload/URL drop the cached client after `curl: (28)` so the next call reopens the session. |
| Gmail/YouTube keep signing out               | The MCP used to rotate `__Secure-1PSIDTS` every 9 min (`auto_refresh`). That is now off. Reload `/mcps` so the running server picks it up.                        |
| No images in response                        | Prompt may violate content policy, rephrase. For file editing: update server (`git pull && uv sync`)                                                              |
| Square image despite aspect ratio            | Include "16:9" or "9:16" in prompt text                                                                                                                           |
| Error 1052 / image generation fails          | Google rotated model IDs. Update server to latest version: `git pull && uv sync`                                                                                  |

## Environment Variables

| Variable                  | Default        | Description                                                                                                       |
| ------------------------- | -------------- | ----------------------------------------------------------------------------------------------------------------- |
| `GEMINI_COOKIES`          | —              | Full signed-in Cookie header for gemini.google.com (takes priority; Google now requires the full jar)             |
| `GEMINI_BROWSER`          | `brave,chrome` | Comma-separated browsers read via `browser-cookie3` (e.g. `brave` or `chrome`)                                    |
| `GEMINI_COOKIE_FILE`      | —              | Explicit cookie DB path for `browser-cookie3`                                                                     |
| `GEMINI_PSID`             | —              | Override `__Secure-1PSID` cookie (legacy; may still 400 without the full jar)                                     |
| `GEMINI_PSIDTS`           | —              | Override `__Secure-1PSIDTS` cookie                                                                                |
| `GEMINI_ACCOUNT_INDEX`    | `0`            | Google account index (for multi-account browser profiles)                                                         |
| `GEMINI_LANGUAGE`         | `en`           | Language for Gemini responses                                                                                     |
| `GEMINI_WATCHDOG_TIMEOUT` | `180`          | Seconds without stream progress before retrying, and the curl_cffi HTTP timeout (a hung stream used to wait 300s) |

**Cookie auth:**

By default, cookies are read from local Chrome/Brave via `browser-cookie3`; the resolver filters to cookies the browser sends to `gemini.google.com` and applies the proper cookie domains. Google now rejects requests carrying only `__Secure-1PSID`/`__Secure-1PSIDTS`, so prefer browser cookies or `GEMINI_COOKIES`. On headless servers, pass `GEMINI_COOKIES` from a signed-in `gemini.google.com` request as one Cookie header. Never log or commit cookie values.
