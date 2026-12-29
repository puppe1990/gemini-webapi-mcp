# gemini-webapi-mcp — regras pra agentes

Fork de `AndyShaman/gemini-webapi-mcp` (`puppe1990/gemini-webapi-mcp`): MCP stdio (Python) para a conta logada no Gemini web (`gemini.google.com`) — chat single/multi-turn, geração/edição de imagem (Nano Banana 2), upload/análise de arquivos e análise de URL, usando cookies do navegador (sem API key).

## Comandos

```bash
uv sync --extra dev
uv run --with pytest pytest -q     # 45 testes (cookies, stream request, image save, watermark, quota)
npm run ci                         # prettier + eslint + ruff + pytest (pre-commit Husky)
uv run gemini-webapi-mcp           # MCP stdio
```

Python 3.12 é obrigatório neste ambiente por causa de `orjson 3.11.9` (exige rustc >= 1.95 no 3.15). `.python-version` fixa 3.12.

## Autenticação

- O Gemini web atual rejeita `batchexecute` com HTTP 400 se forem enviados só `__Secure-1PSID`/`__Secure-1PSIDTS`. O servidor carrega o Cookie header completo da sessão (SID, HSID, SSID, APISID, SAPISID, OSID, COMPASS...) e aplica cada cookie no domínio correto.
- Prioridade em `server._resolve_cookies()`: `GEMINI_COOKIES` (Cookie header completo) → `GEMINI_PSID`/`GEMINI_PSIDTS` (legado, pode dar 400) → `browser-cookie3` (`GEMINI_BROWSER`, default `chrome,brave`; use `GEMINI_BROWSER=brave`; `GEMINI_COOKIE_FILE` opcional).
- Cookies vêm do Brave do Matheus via `.google.com` + `gemini.google.com` (path `/`). Nunca logue/imprima valores de cookie, `SID`, `HSID`, `SAPISID`, `OSID` nem `at`.
- `gemini_reset` re-resolve os cookies e recria o cliente.
- `gemini_usage` lê o medidor curto (~5h) via batchexecute `qpEbW` (`CheckGeminiQuota`, `[[[1,2]]]`). A barra semanal de `/usage` é outro hop (UsagePageSurface) e vem como `weekly: null`. Nunca logue/imprima `at`.

## Fixes do fork (não regredir)

- `_save_generated_image`: passa `cookies=client.cookies` (jar com domínios preservados) para `image.save()`. `GeneratedImage.cookies` é coagido a `dict` pelo Pydantic; sem isso o `Image.save()` recria tudo em `.google.com`, vaza OSID/COMPASS para o hop `lh3.google.com` e o CDN devolve 403.
- `StreamGenerate` (chat): o `gemini-webapi` do xob0t usava ids `gemini-3.0-*` aposentados e payload esparso de 73 posições; o Google manda o primeiro frame parcial e trava. `_resolve_model` mapeia `gemini-auto` (padrão; id `8c46e95b1a07cecc`, capacity 4, model 6), `gemini-4-hydrogen` (imagem; id `56fdd199312815e2`, capacity 4, model 1) e aliases antigos. `_patch_client` reescreve todo POST `StreamGenerate` para o payload atual de 81 posições, `hl`, headers `x-goog-ext-525001261/525005358/73010989/73010990-jspb` e UUIDs (texto e imagem). `_new_client` inicializa com `impersonate=chrome145` (evita DBSC), `auto_refresh=False` (sem `RotateCookies` a cada 9 min — isso derruba o Gmail no Brave) e watchdog configurável por `GEMINI_WATCHDOG_TIMEOUT` (default 180s; o timeout HTTP do curl_cffi usa o mesmo valor — senão um stream morto espera 300s no `curl: (28)` e o `asyncio.wait_for` não aborta o curl). `gemini_chat` / upload / URL descartam o cliente cacheado depois de timeout/`curl: (28)`. `gemini_usage` no código 7 (permissão recusada) recria o cliente e tenta de novo uma vez.
- Watermark: `_remove_watermark` ignora opacidade ajustada `< _MIN_ALPHA` (`0.05`) — imagem limpa ajusta ~0.01–0.03 e não deve ser alterada. Marcas reais medidas ficam em 0.18–0.50. Os dois anchors são margem 96 e 32 com logo 48px (96px e margens 192/64 no upscale 2x).
- `tests/test_cookies.py`, `tests/test_stream_request.py`, `tests/test_image_save.py`, `tests/test_watermark.py` e `tests/test_quota.py` cobrem isso. Rode `uv run --with pytest pytest -q` antes de commitar.

## Teste ao vivo

```bash
GEMINI_BROWSER=brave uv run gemini-webapi-mcp   # MCP stdio; logs em stderr
```

Testado ao vivo em 2026-12-15: `gemini_chat` (ok), multi-turn (`gemini_start_chat` + 2 mensagens), `gemini_generate_image` (salvou imagem 756×1344 via `=s2048`; c8o8Fe não retornou URL e caiu no fallback), `gemini_upload_file`, `gemini_reset`.

Testado ao vivo em 2026-12-16: `gemini_chat` com cookies novos do Brave (`gemini-auto`, `GEMINI_LANGUAGE=pt`) respondeu corretamente após o patch do `StreamGenerate` (watchdog 45s; primeiro frame parcial chega antes do frame completo).

Testado ao vivo em 2026-12-17: `gemini_usage` (`qpEbW` compute) devolveu 16% / 199 de 1200, reset `2026-12-17T14:51:58Z`, `window=short`, `weekly=null`.

## Git

- Fork: `origin` = https://github.com/puppe1990/gemini-webapi-mcp · `upstream` = https://github.com/AndyShaman/gemini-webapi-mcp
- Licença AGPL-3.0. Commits com trailer `Co-authored-by: CommandCodeBot <noreply@commandcode.ai>`. Nunca commite cookies, `.venv`, `uv.lock` ou imagens geradas.
