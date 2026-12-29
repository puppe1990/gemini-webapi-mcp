# gemini-webapi-mcp — regras pra agentes

Fork `puppe1990/gemini-webapi-mcp` de `AndyShaman/gemini-webapi-mcp`. MCP stdio (Python 3.12) da conta logada no Gemini web. Sem API key. Cookies do Brave. AGPL-3.0.

## Comandos

```bash
uv sync --extra dev
uv run --with pytest pytest -q
npm run ci                         # prettier + eslint + ruff + pytest
uv run gemini-webapi-mcp
uv run python -m gemini_webapi_mcp.quota   # JSON quota for Code Usage (`gemini-usage`)
```

`.python-version` fixa 3.12 (`orjson 3.11.9` não builda no 3.15).

## Code style

- Functions: 4-20 lines. Split if longer.
- Files: under 500 lines. Split by responsibility (see Structure).
- One thing per function, one responsibility per module (SRP).
- Names: specific and unique. Avoid `data`, `handler`, `Manager`.
- Types: explicit. No untyped public functions.
- No code duplication. Extract shared logic into a function/module.
- Early returns over nested ifs. Max 2 levels of indentation for control flow.
- Exception messages must include the offending value and expected shape.

## Comments

- Keep intent/provenance comments. Don't strip them on refactor.
- Write WHY, not WHAT. Skip comments that restate the next line.
- Docstrings on public tools: intent + one usage example.
- Reference issue numbers / commit SHAs when a line exists because of a specific bug or upstream constraint.

## Tests

- Tests run with a single command: `uv run --with pytest pytest -q` (gate: `npm run ci`).
- Every new function gets a test. Bug fixes get a regression test.
- Mock Gemini I/O with named fake classes (`FakeClient`, `FakeSession`, `FakeImage`), not inline stubs.
- Tests must be F.I.R.S.T. Do not hit gemini.google.com from pytest.

## Dependencies

- Inject Gemini HTTP via the patched `GeminiClient` session; do not hardcode a second curl client.
- Wrap StreamGenerate / image parse / c8o8Fe in the project modules below — do not patch `gemini_webapi` from a tool function.
- Config is env (`GEMINI_*`) read in the module that uses it.

## Structure

```
src/gemini_webapi_mcp/
  server.py           MCP tools + lifespan
  models.py           model ids / aliases / jspb header
  cookies.py          signed-in jar (full Cookie, never PSID-only in prod)
  gemini_session.py   client init; auto_refresh=False
  stream_patch.py     81-slot StreamGenerate rewrite
  image_parsers.py    dict [12][0]["8"] + download tokens
  image_download.py   save with client.cookies; c8o8Fe 2x
  image_generate.py   generate/edit pipeline
  watermark.py        reverse-alpha ✦ (noise floor 0.05)
  quota.py            qpEbW 5h + jSf9Qc weekly; gemini-usage CLI
  settings.py         IMAGES_DIR + timeouts
tests/test_<module>.py mirrors the owner module.
```

## Formatting

- ruff (py) + prettier (js/md/yml). Don't discuss style. `npm run ci`.

## Logging

- stderr only (stdout is MCP stdio). Logger name `gemini_mcp`. Never log cookie values, `SID`, `SAPISID`, `OSID`, `at`.

## Defensive programming

- Timeouts: `GEMINI_WATCHDOG_TIMEOUT` (default 180, also curl HTTP timeout), `GEMINI_TEXT_TIMEOUT` 180, `GEMINI_GEN_TIMEOUT` 600, `GEMINI_DOWNLOAD_TIMEOUT` 60.
- Retry once: `gemini_usage` on QuotaRpcError code 7 after `_invalidate_client`.
- Stale transport (`TimeoutError` / `curl: (28)` / `Operation too slow`): drop the cached client.
- Fallback: image 2x `c8o8Fe` → `=s2048` preview URL. Do not regenerate on 2x miss.
- `auto_refresh=False`: do not POST `accounts.google.com/RotateCookies` (signs Gmail out of Brave).

## Auth (não regredir)

- Full jar: `GEMINI_COOKIES` → legacy PSID pair (may 400) → `browser-cookie3` (`GEMINI_BROWSER=brave`).
- `_save_generated_image` passes `cookies=client.cookies` (Pydantic dict leaks OSID/COMPASS → CDN 403).
- `_new_client` impersonate `chrome145`. StreamGenerate uses current 81-slot payload + `gemini-auto` / `gemini-4-hydrogen` ids.

## Git

- origin `puppe1990/gemini-webapi-mcp`, upstream `AndyShaman/gemini-webapi-mcp`.
- Never commit cookies, `.venv`, `uv.lock` or generated images.
