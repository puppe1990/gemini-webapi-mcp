"""_resolve_cookies must load the signed-in Gemini cookie jar.

Google now rejects batchexecute with HTTP 400 when only __Secure-1PSID /
__Secure-1PSIDTS are sent; the request needs the full cookie header. It also
must only take cookies the browser would send to gemini.google.com (exact
`.google.com` and host-only `gemini.google.com` cookies, path /), never
foreign-domain sessions such as `.google.com.bd` or scope cookies like SNID
(/verify).
"""

import os
import sys
from http.cookiejar import Cookie, CookieJar

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from gemini_webapi_mcp import cookies as S  # noqa: E402


def _cookie(name, value, domain, path="/"):
    return Cookie(
        0,
        name,
        value,
        None,
        False,
        domain,
        True,
        domain.startswith("."),
        path,
        True,
        True,
        None,
        False,
        None,
        None,
        {},
    )


def _clear_env(monkeypatch):
    for key in (
        "GEMINI_COOKIES",
        "GEMINI_PSID",
        "GEMINI_PSIDTS",
        "GEMINI_BROWSER",
        "GEMINI_COOKIE_FILE",
        "CHROME_COOKIE_FILE",
    ):
        monkeypatch.delenv(key, raising=False)


def test_resolve_cookies_loads_full_jar_for_gemini_host(monkeypatch):
    import browser_cookie3

    _clear_env(monkeypatch)
    jar = CookieJar()
    jar.set_cookie(_cookie("__Secure-1PSID", "good-psid", ".google.com"))
    jar.set_cookie(_cookie("__Secure-1PSIDTS", "good-ts", ".google.com"))
    jar.set_cookie(_cookie("SID", "sid", ".google.com"))
    jar.set_cookie(_cookie("HSID", "hsid", ".google.com"))
    jar.set_cookie(_cookie("OSID", "osid", "gemini.google.com"))
    jar.set_cookie(_cookie("COMPASS", "compass", "gemini.google.com"))
    jar.set_cookie(_cookie("__Secure-1PSID", "bd-psid", ".google.com.bd"))
    jar.set_cookie(_cookie("SNID", "verify-only", ".google.com", path="/verify"))
    monkeypatch.setattr(browser_cookie3, "chrome", lambda **kw: jar)
    monkeypatch.setattr(browser_cookie3, "brave", lambda **kw: CookieJar())

    cookies = S._resolve_cookies()
    assert cookies == {
        "__Secure-1PSID": "good-psid",
        "__Secure-1PSIDTS": "good-ts",
        "SID": "sid",
        "HSID": "hsid",
        "OSID": "osid",
        "COMPASS": "compass",
    }


def test_resolve_cookies_prefers_gemini_cookies_env(monkeypatch):
    import browser_cookie3

    _clear_env(monkeypatch)
    monkeypatch.setenv(
        "GEMINI_COOKIES",
        "__Secure-1PSID=env-psid; __Secure-1PSIDTS=env-ts; SID=env-sid; OSID=env-osid",
    )

    def boom(**kw):
        raise AssertionError("browser must not be read when GEMINI_COOKIES is set")

    monkeypatch.setattr(browser_cookie3, "chrome", boom)
    assert S._resolve_cookies() == {
        "__Secure-1PSID": "env-psid",
        "__Secure-1PSIDTS": "env-ts",
        "SID": "env-sid",
        "OSID": "env-osid",
    }


def test_resolve_cookies_falls_back_from_chrome_to_brave(monkeypatch):
    import browser_cookie3

    _clear_env(monkeypatch)
    monkeypatch.setattr(browser_cookie3, "chrome", lambda **kw: CookieJar())
    brave = CookieJar()
    brave.set_cookie(_cookie("__Secure-1PSID", "brave-psid", ".google.com"))
    brave.set_cookie(_cookie("__Secure-1PSIDTS", "brave-ts", ".google.com"))
    brave.set_cookie(_cookie("OSID", "brave-osid", "gemini.google.com"))
    monkeypatch.setattr(browser_cookie3, "brave", lambda **kw: brave)

    cookies = S._resolve_cookies()
    assert cookies["__Secure-1PSID"] == "brave-psid"
    assert cookies["OSID"] == "brave-osid"


def test_resolve_cookies_prefers_brave_when_chrome_also_has_psid(monkeypatch):
    """Stale Chrome Google cookies must not win over a live Brave Gemini session."""
    import browser_cookie3

    _clear_env(monkeypatch)
    chrome = CookieJar()
    chrome.set_cookie(_cookie("__Secure-1PSID", "chrome-psid", ".google.com"))
    chrome.set_cookie(_cookie("SID", "chrome-sid", ".google.com"))
    brave = CookieJar()
    brave.set_cookie(_cookie("__Secure-1PSID", "brave-psid", ".google.com"))
    brave.set_cookie(_cookie("OSID", "brave-osid", "gemini.google.com"))
    monkeypatch.setattr(browser_cookie3, "chrome", lambda **kw: chrome)
    monkeypatch.setattr(browser_cookie3, "brave", lambda **kw: brave)

    cookies = S._resolve_cookies()
    assert cookies["__Secure-1PSID"] == "brave-psid"
    assert cookies["OSID"] == "brave-osid"


def test_resolve_cookies_explicit_brave_skips_chrome(monkeypatch):
    import browser_cookie3

    _clear_env(monkeypatch)
    monkeypatch.setenv("GEMINI_BROWSER", "brave")

    def boom(**kw):
        raise AssertionError("chrome must not be read when GEMINI_BROWSER=brave")

    monkeypatch.setattr(browser_cookie3, "chrome", boom)
    brave = CookieJar()
    brave.set_cookie(_cookie("__Secure-1PSID", "brave-psid", ".google.com"))
    monkeypatch.setattr(browser_cookie3, "brave", lambda **kw: brave)

    assert S._resolve_cookies()["__Secure-1PSID"] == "brave-psid"


def test_resolve_cookies_keeps_legacy_psid_env(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("GEMINI_PSID", "legacy-psid")
    monkeypatch.setenv("GEMINI_PSIDTS", "legacy-ts")
    assert S._resolve_cookies() == {
        "__Secure-1PSID": "legacy-psid",
        "__Secure-1PSIDTS": "legacy-ts",
    }


def test_resolve_cookies_errors_with_actionable_options(monkeypatch):
    import browser_cookie3

    _clear_env(monkeypatch)
    monkeypatch.setattr(browser_cookie3, "chrome", lambda **kw: CookieJar())
    monkeypatch.setattr(browser_cookie3, "brave", lambda **kw: CookieJar())
    with pytest.raises(RuntimeError, match="GEMINI_COOKIES"):
        S._resolve_cookies()


def test_apply_cookies_sets_host_specific_domains():
    from curl_cffi.requests import Cookies

    class FakeClient:
        cookies = Cookies()

    client = FakeClient()
    S._apply_cookies(
        client,
        {
            "__Secure-1PSID": "psid",
            "SID": "sid",
            "OSID": "osid",
            "COMPASS": "compass",
        },
    )
    domains = {cookie.name: cookie.domain for cookie in client.cookies.jar}
    assert domains["__Secure-1PSID"] == ".google.com"
    assert domains["SID"] == ".google.com"
    assert domains["OSID"] == "gemini.google.com"
    assert domains["COMPASS"] == "gemini.google.com"
