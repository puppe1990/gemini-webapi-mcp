"""Resolve the signed-in Gemini cookie jar. Values are never logged."""

from __future__ import annotations

import logging
import os

logger = logging.getLogger("gemini_mcp")

_GEMINI_HOST = "gemini.google.com"
_GEMINI_HOST_COOKIES = {"OSID", "__Secure-OSID", "COMPASS"}


def _cookie_domain_for(name: str) -> str:
    """Cookie domain Gemini itself uses for this cookie name."""
    return _GEMINI_HOST if name in _GEMINI_HOST_COOKIES else ".google.com"


def _parse_cookie_header(raw: str) -> dict[str, str]:
    """Parse a Cookie request header into a name→value mapping."""
    cookies: dict[str, str] = {}
    for part in raw.split(";"):
        name, sep, value = part.strip().partition("=")
        name = name.strip()
        if not (sep and name and value):
            continue
        if len(value) >= 2 and value[0] == value[-1] == '"':
            value = value[1:-1]
        if value:
            cookies[name] = value
    return cookies


def _cookie_matches_gemini(cookie) -> bool:
    """True when the browser would send this cookie to gemini.google.com."""
    domain = str(getattr(cookie, "domain", "") or "").lstrip(".").lower()
    if not domain or not (domain == _GEMINI_HOST or _GEMINI_HOST.endswith("." + domain)):
        return False
    path = str(getattr(cookie, "path", "/") or "/")
    # StreamGenerate/batchexecute live under /_/; path-scoped cookies such as
    # SNID (/verify) are not part of the signed-in app request.
    if path not in ("", "/"):
        return False
    return bool(getattr(cookie, "value", ""))


def _browser_cookies(browser: str) -> dict[str, str]:
    """Read matching Gemini cookies from one local browser via browser-cookie3."""
    import browser_cookie3

    reader = getattr(browser_cookie3, browser, None)
    if not callable(reader):
        raise ValueError(f"browser desconhecido: {browser}")
    cookie_file = os.environ.get("GEMINI_COOKIE_FILE") or (
        os.environ.get("CHROME_COOKIE_FILE") if browser == "chrome" else None
    )
    kwargs: dict[str, object] = {"domain_name": "google.com"}
    if cookie_file:
        kwargs["cookie_file"] = cookie_file
    cookies: dict[str, str] = {}
    for cookie in reader(**kwargs):
        if not _cookie_matches_gemini(cookie):
            continue
        cookies[cookie.name] = cookie.value
    return cookies


def _resolve_cookies() -> dict[str, str]:
    """Resolve the signed-in Gemini cookie jar.

    Priority:
      1. GEMINI_COOKIES — full Cookie header (explicit override).
      2. GEMINI_PSID / GEMINI_PSIDTS — legacy pair (Google may still 400).
      3. GEMINI_BROWSER (comma-separated, default "chrome,brave") read via
         browser-cookie3, filtered to cookies sent to gemini.google.com.
    """
    raw = os.environ.get("GEMINI_COOKIES", "").strip()
    if raw:
        cookies = _parse_cookie_header(raw)
        if cookies.get("__Secure-1PSID"):
            logger.info("Using Gemini cookies from GEMINI_COOKIES (%d cookies)", len(cookies))
            return cookies
        logger.warning("GEMINI_COOKIES set but missing __Secure-1PSID")

    psid = os.environ.get("GEMINI_PSID", "")
    if psid:
        return _legacy_psid_cookies(psid)

    requested = os.environ.get("GEMINI_BROWSER", "").strip().lower()
    browsers = [b.strip() for b in requested.split(",") if b.strip()] or ["chrome", "brave"]
    for browser in browsers:
        try:
            cookies = _browser_cookies(browser)
        except ImportError:
            logger.warning("browser-cookie3 not installed — cannot read browser cookies")
            break
        except ValueError as exc:
            logger.warning("%s", exc)
            continue
        except Exception as exc:
            logger.warning(
                "browser-cookie3: failed to read %s cookies — %s",
                browser,
                type(exc).__name__,
            )
            continue
        if cookies.get("__Secure-1PSID"):
            logger.info("Using Gemini cookies from %s browser (%d cookies)", browser, len(cookies))
            return cookies
        logger.warning("browser-cookie3: no signed-in Gemini cookies found in %s", browser)

    raise RuntimeError(
        "Gemini cookies not found. Options:\n"
        "  1. Log into gemini.google.com in Chrome or Brave (or set GEMINI_BROWSER), or\n"
        "  2. Set GEMINI_COOKIES to the full Cookie header of a signed-in gemini.google.com request, or\n"
        "  3. Set GEMINI_PSID and GEMINI_PSIDTS (Google may require the full cookie jar)."
    )


def _legacy_psid_cookies(psid: str) -> dict[str, str]:
    cookies = {"__Secure-1PSID": psid}
    psidts = os.environ.get("GEMINI_PSIDTS", "")
    if psidts:
        cookies["__Secure-1PSIDTS"] = psidts
    logger.warning(
        "Using only GEMINI_PSID/GEMINI_PSIDTS — Google may reject partial cookies "
        "with HTTP 400; prefer GEMINI_COOKIES or browser cookies"
    )
    return cookies


def _apply_cookies(client, cookies: dict[str, str]) -> None:
    """Populate the GeminiClient curl_cffi cookie jar with domain-accurate cookies."""
    for name, value in cookies.items():
        client.cookies.set(
            name,
            value,
            domain=_cookie_domain_for(name),
            path="/",
            secure=True,
        )
