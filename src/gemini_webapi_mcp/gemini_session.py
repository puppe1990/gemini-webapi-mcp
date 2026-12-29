"""GeminiClient construction, cookie apply, impersonate and auto_refresh=False."""

from __future__ import annotations

import asyncio
import logging
import os

from gemini_webapi import GeminiClient

from gemini_webapi_mcp import cookies as cookies_mod
from gemini_webapi_mcp.stream_patch import _patch_client

logger = logging.getLogger("gemini_mcp")


class _GeminiClient(GeminiClient):
    def __init__(self, *, impersonate, **kwargs):
        super().__init__(impersonate=impersonate, **kwargs)
        self._impersonate = impersonate

    async def init(self, *args, **kwargs):
        # The SDK consumes this setting when it creates the HTTP session.
        if not self._running:
            self.kwargs["impersonate"] = self._impersonate
        await super().init(*args, **kwargs)
        # gemini_webapi can replace its HTTP session on a stream retry.
        _patch_client(self)


async def _new_client():
    """Create, authenticate and patch a GeminiClient for the resolved cookie jar."""
    jar = await asyncio.wait_for(asyncio.to_thread(cookies_mod._resolve_cookies), timeout=30)
    psid = jar.get("__Secure-1PSID")
    if not psid:
        raise RuntimeError("Resolved Gemini cookies are missing __Secure-1PSID")
    psidts = jar.get("__Secure-1PSIDTS") or None
    account_index = int(os.environ.get("GEMINI_ACCOUNT_INDEX", "0"))
    if account_index:
        logger.info("Using Google account index: %d", account_index)
    client = _GeminiClient(
        secure_1psid=psid,
        secure_1psidts=psidts,
        account_index=account_index,
        impersonate=os.environ.get("GEMINI_IMPERSONATE", "chrome145"),
    )
    cookies_mod._apply_cookies(client, jar)
    watchdog_timeout = float(os.environ.get("GEMINI_WATCHDOG_TIMEOUT", "180"))
    try:
        await asyncio.wait_for(
            client.init(
                timeout=watchdog_timeout,
                watchdog_timeout=watchdog_timeout,
                auto_close=False,
                auto_refresh=False,
            ),
            timeout=30,
        )
    except (Exception, asyncio.CancelledError):
        await client.close()
        raise
    return client


def _is_stale_transport(exc: Exception) -> bool:
    from gemini_webapi import RequestTimeoutError

    if isinstance(exc, (TimeoutError, RequestTimeoutError)):
        return True
    msg = str(exc)
    return "curl: (28)" in msg or "Operation too slow" in msg
