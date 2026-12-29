"""
MCP Server for Google Gemini via browser cookies.

Uses gemini_webapi library to access Gemini Web App for free,
without requiring paid API keys. Authentication is done through
browser cookies (__Secure-1PSID and __Secure-1PSIDTS).
"""

import asyncio
import json
import logging
import os
import random
import re
import string
import sys
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache
from pathlib import Path

from gemini_webapi import GeminiClient
from mcp.server.fastmcp import Context, FastMCP

from gemini_webapi_mcp.quota import QuotaRpcError, fetch_quota

# ---------------------------------------------------------------------------
# Logging (stderr only — stdout reserved for MCP stdio transport)
# ---------------------------------------------------------------------------
logger = logging.getLogger("gemini_mcp")
logger.addHandler(logging.StreamHandler(sys.stderr))
logger.setLevel(logging.INFO)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
IMAGES_DIR = Path.home() / "Pictures" / "gemini"
DEFAULT_MODEL = "gemini-auto"
DEFAULT_IMAGE_MODEL = "gemini-4-hydrogen"

_GEMINI_MODELS = {
    "gemini-auto": {"model_id": "8c46e95b1a07cecc", "capacity": 4, "model_number": 6},
    "gemini-4-hydrogen": {"model_id": "56fdd199312815e2", "capacity": 4, "model_number": 1},
}

_MODEL_ALIASES = {
    "gemini-auto": "gemini-auto",
    "auto": "gemini-auto",
    "gemini-3.0-flash": "gemini-auto",
    "gemini-3.0-pro": "gemini-auto",
    "gemini-4-hydrogen": "gemini-4-hydrogen",
    "4-hydrogen": "gemini-4-hydrogen",
    "4 hydrogen": "gemini-4-hydrogen",
    "gemini-ajuda-no-dia-a-dia": "gemini-4-hydrogen",
    "56fdd199312815e2": "gemini-4-hydrogen",
    "gemini-3.0-flash-thinking": "gemini-4-hydrogen",
}

_MODEL_CAPABILITIES = [4, 5, 6, 8]


def _model_header_json(
    model_id: str, capacity: int, model_number: int, session_id: str | None = None
) -> str:
    payload = [
        1,
        None,
        None,
        None,
        model_id,
        None,
        None,
        0,
        list(_MODEL_CAPABILITIES),
        None,
        None,
        capacity,
        None,
        None,
        model_number,
    ]
    if session_id is not None:
        payload.extend([1, session_id])
    return json.dumps(payload, separators=(",", ":"))


def _resolve_model(model: str | None = None) -> dict:
    requested = (model or DEFAULT_MODEL).strip().lower()
    canonical = _MODEL_ALIASES.get(requested)
    if canonical is None:
        available = ", ".join(sorted(_GEMINI_MODELS))
        raise ValueError(f"Unknown model name: {model!r}. Available models: {available}")
    spec = _GEMINI_MODELS[canonical]
    return {
        "model_name": canonical,
        "model_header": {
            "x-goog-ext-525001261-jspb": _model_header_json(
                spec["model_id"], spec["capacity"], spec["model_number"]
            ),
        },
    }


def _model_spec_from_headers(headers: dict) -> tuple[str, int, int]:
    raw = headers.get("x-goog-ext-525001261-jspb")
    if isinstance(raw, str):
        try:
            header = json.loads(raw)
            if (
                isinstance(header, list)
                and len(header) >= 15
                and isinstance(header[4], str)
                and isinstance(header[11], int)
                and isinstance(header[14], int)
            ):
                return header[4], header[11], header[14]
        except (TypeError, ValueError, IndexError):
            pass
    spec = _GEMINI_MODELS["gemini-auto"]
    return spec["model_id"], spec["capacity"], spec["model_number"]


# Hard ceiling for a single image-generation call (seconds). The StreamGenerate
# response via gemini_webapi is erratically slow (measured 22s..345s for the
# same prompt) while the same account generates in ~10s in the browser — the
# library's stall-watchdog + @running(retry=5) backoff can otherwise stretch a
# call to minutes. We cap the whole call so it either returns or fails fast with
# a clear message instead of hanging the MCP client. This is an upper bound;
# fast generations still return as soon as Gemini responds.
#
# 600s is sized for the worst case: image-edit on a portrait reference with a
# dense layout (text/logos/details). Such edits routinely stall 3–4× × 45s
# inside Nano Banana 2 before yielding the result (~210s wall-time observed).
# Override with GEMINI_GEN_TIMEOUT.
GEN_TIMEOUT = float(os.environ.get("GEMINI_GEN_TIMEOUT", "600"))
TEXT_TIMEOUT = float(os.environ.get("GEMINI_TEXT_TIMEOUT", "180"))
# Per-network-op timeout for image download in image.save() (seconds). Without
# this the CDN fetch of the full-size (=s0, ~4.5MB) image can hang forever.
DOWNLOAD_TIMEOUT = float(os.environ.get("GEMINI_DOWNLOAD_TIMEOUT", "60"))

# Optional stage timing: set GEMINI_DEBUG_TIMING=1 to log per-stage wall-time.
_DEBUG_TIMING = os.environ.get("GEMINI_DEBUG_TIMING") == "1"
# c8o8Fe 2x-upscale RPC gives full-resolution downloads (~1792×2390 for portrait
# vs ~896×1200 preview). Costs ~20s/image extra; disable with GEMINI_SKIP_2X=1.
_SKIP_2X = os.environ.get("GEMINI_SKIP_2X", "0") != "0"
# Skip the model-id remap + version bump in patched_request (which forces the
# slow thinking-advanced model). Set to "1" to send the requested model as-is.
_NO_REMAP = os.environ.get("GEMINI_NO_REMAP") == "1"


def _stage(label: str, t0: float) -> float:
    """Log elapsed seconds since t0 for a named stage when timing is enabled."""
    import time

    now = time.monotonic()
    if _DEBUG_TIMING:
        logger.info("[timing] %s: %.2fs", label, now - t0)
    return now


# ---------------------------------------------------------------------------
# Watermark removal — self-calibrating reverse alpha-blend.
#
# Gemini stamps a small neutral-white "✦" sparkle near the bottom-right corner.
# Its POSITION (margin from the corner), SIZE and OPACITY are NOT fixed — they
# drift with the generation pipeline AND with the model's auto-chosen native
# resolution. (txt2img landscape frames now carry the mark at margin≈96 /
# alpha≈0.27 — the slot the edit pipeline uses — while older portrait frames sat
# at margin≈32 / alpha≈0.50.) Hardcoding those constants stamped a dark ✦ ghost
# the moment Google moved the mark, so we no longer assume them.
#
# Instead we MEASURE everything from the frame, using the one invariant — the ✦
# SHAPE (assets/wm_alpha_edit.npy, normalized to 0..1):
#   1. localize — scan shape-correlation over position + scale in the corner;
#   2. estimate — least-squares fit the per-image opacity A of the white overlay
#      (L = bg + A·shape·(255-bg); background from a plane fit);
#   3. subtract — reverse the alpha-blend with alpha_map = shape·A, premult =
#      alpha_map·255  →  original = (watermarked - premult) / (1 - alpha_map);
#   4. self-check — if the spot now holds an inverse ghost, revert.
# Background-independent (clean on charcoal AND white) and resolution-independent
# (any native aspect ratio). Honours GEMINI_WM_KEEP=1 as a diagnostics kill-switch.
# ---------------------------------------------------------------------------
_ASSETS_DIR = Path(__file__).resolve().parent / "assets"
_WHITE = 255.0  # the ✦ is a neutral-white overlay
_ANCHOR_MARGINS = (96, 32)  # the two corner slots Gemini stamps the ✦ at
_MIN_ALPHA = 0.05  # fitted noise floor (clean images fit ≈0.01–0.03)
_CORR_GHOST = -0.30  # post-removal corr below this → revert (would ghost)
_CORR_WORSE = 0.10  # post-removal |corr| may not grow beyond this
_wm_shape = None  # cache: normalized ✦ shape (0..1)


def _load_wm_shape():
    """Normalized ✦ shape (0..1) — the single calibrated invariant."""
    global _wm_shape
    import numpy as np

    if _wm_shape is None:
        alpha = np.load(_ASSETS_DIR / "wm_alpha_edit.npy").astype(np.float32)
        _wm_shape = alpha / float(alpha.max())
    return _wm_shape


def _shape_at(logo):
    """The ✦ shape bilinearly resized to `logo` px."""
    import numpy as np
    from PIL import Image

    shape = _load_wm_shape()
    if logo == shape.shape[0]:
        return shape
    return (
        np.asarray(
            Image.fromarray((shape * 255).astype("uint8")).resize((logo, logo), Image.BILINEAR),
            np.float32,
        )
        / 255.0
    )


def _plane_bg(g, shape):
    """Least-squares background plane fit over pixels outside the ✦ (shape≈0)."""
    import numpy as np

    m = shape < 0.06
    ys, xs = np.mgrid[0 : g.shape[0], 0 : g.shape[1]]
    A = np.c_[xs[m], ys[m], np.ones(int(m.sum()))]
    coef, *_ = np.linalg.lstsq(A, g[m], rcond=None)
    return coef[0] * xs + coef[1] * ys + coef[2]


def _star_corr(box, shape):
    """Correlation of background-subtracted luminance with the ✦ shape.

    ~+1 = bright sparkle present, ~0 = clean background, strongly negative = a
    dark ghost (e.g. over-subtraction). Background-robust via a plane fit.
    """
    import numpy as np

    g = box.mean(2)
    d = g - _plane_bg(g, shape)
    core = shape > 0.15
    dv = d[core] - d[core].mean()
    sv = shape[core] - shape[core].mean()
    denom = float(np.sqrt((dv**2).sum() * (sv**2).sum()))
    return float((dv * sv).sum() / denom) if denom > 1e-9 else 0.0


def _reverse_at(arr, x0, y0, logo, alpha, premult):
    """Reverse the alpha-blend in arr[y0:y0+logo, x0:x0+logo] in place."""
    import numpy as np

    box = arr[y0 : y0 + logo, x0 : x0 + logo]
    inv = np.clip(1.0 - alpha, 1e-3, 1.0)[..., None]
    arr[y0 : y0 + logo, x0 : x0 + logo] = np.clip((box - premult) / inv, 0, 255)


def _estimate_alpha(arr, x0, y0, logo):
    """Least-squares per-image opacity A of the white ✦ overlay, from the frame.

    Model: L = bg + A·shape·(255-bg)  ⇒  A = <k, L-bg> / <k, k>, k = shape·(255-bg).
    Fits over all star pixels (shape>0) so partial-coverage edges constrain A too.
    """
    import numpy as np

    sh = _shape_at(logo)
    L = arr[y0 : y0 + logo, x0 : x0 + logo].mean(2)
    bg = _plane_bg(L, sh)
    k = sh * (_WHITE - bg)
    m = sh > 0.02
    denom = float((k[m] ** 2).sum())
    if denom < 1e-6:
        return None
    A = float((k[m] * (L[m] - bg[m])).sum() / denom)
    return float(np.clip(A, 0.0, 0.97))


def _remove_watermark(image_path: str, upscaled: bool = False) -> bool | None:
    """Remove the Gemini ✦ from image_path in place by reverse alpha-blend.

    The mark is stamped at one of two fixed corner anchors (margin 96 or 32 from
    the bottom-right) — absolute offsets that don't depend on resolution. We
    process BOTH anchors deterministically rather than detecting the mark by
    correlation: a weak ✦ on a bright/textured background (e.g. snow) has a tiny
    correlation that no threshold can separate from false matches, but its
    per-image opacity still measures correctly. On the empty anchor the fitted
    opacity is ≈0, so the subtraction is a near no-op (below _MIN_ALPHA it is
    treated as noise). A self-check reverts any anchor whose removal would ghost
    (dark inverse) or otherwise grow |corr| — so subtracting at an empty/textured
    anchor can never make things worse.

    upscaled doubles the anchors/logo for 2x frames. Returns True if anything was
    removed, else None. Honours GEMINI_WM_KEEP=1.
    """
    if os.environ.get("GEMINI_WM_KEEP") == "1":
        return None
    try:
        import numpy as np
        from PIL import Image
    except Exception as exc:
        logger.warning("numpy/PIL unavailable — watermark NOT removed: %s", exc)
        return None
    try:
        img = Image.open(image_path).convert("RGB")
        w, h = img.size
        arr = np.asarray(img, np.float32).copy()
    except Exception as exc:
        logger.warning("watermark removal failed to open %s: %s", image_path, exc)
        return None

    try:
        logo = 96 if upscaled else 48
        margins = [m * 2 for m in _ANCHOR_MARGINS] if upscaled else list(_ANCHOR_MARGINS)
        sh = _shape_at(logo)
        removed = False
        for margin in margins:
            x0, y0 = w - margin - logo, h - margin - logo
            if x0 < 0 or y0 < 0:
                continue
            box = arr[y0 : y0 + logo, x0 : x0 + logo]
            if box.shape[0] != logo or box.shape[1] != logo:
                continue
            A = _estimate_alpha(arr, x0, y0, logo)
            if A is None or A < _MIN_ALPHA:
                continue  # no overlay here (below noise floor)
            before_corr = _star_corr(box, sh)
            before = arr.copy()
            alpha = sh * A
            premult = (alpha * _WHITE)[..., None]
            _reverse_at(arr, x0, y0, logo, alpha, premult)
            after = _star_corr(arr[y0 : y0 + logo, x0 : x0 + logo], sh)
            if after < _CORR_GHOST or abs(after) > abs(before_corr) + _CORR_WORSE:
                arr[:] = before  # would ghost/worsen — revert this anchor
                logger.info(
                    "✦ anchor m%d reverted (corr %.2f→%.2f): %s",
                    margin,
                    before_corr,
                    after,
                    image_path,
                )
                continue
            removed = True
            logger.info(
                "✦ removed at m%d (logo %d A %.2f, corr %.2f→%.2f): %s",
                margin,
                logo,
                A,
                before_corr,
                after,
                image_path,
            )
        if removed:
            Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8)).save(image_path)
            return True
        return None
    except Exception as exc:
        logger.warning("watermark removal failed on %s: %s", image_path, exc)
        return None


# ---------------------------------------------------------------------------
# Cookie resolution: env vars → browser cookies → error
# ---------------------------------------------------------------------------
#
# Google now rejects batchexecute with HTTP 400 when the request carries only
# __Secure-1PSID/__Secure-1PSIDTS. A signed-in gemini.google.com request needs
# the full cookie set (SID, HSID, SSID, APISID, SAPISID, OSID, COMPASS, ...),
# so _resolve_cookies() returns every matching cookie as a name→value mapping.
# Values are never logged.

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
        cookies = {"__Secure-1PSID": psid}
        psidts = os.environ.get("GEMINI_PSIDTS", "")
        if psidts:
            cookies["__Secure-1PSIDTS"] = psidts
        logger.warning(
            "Using only GEMINI_PSID/GEMINI_PSIDTS — Google may reject partial cookies "
            "with HTTP 400; prefer GEMINI_COOKIES or browser cookies"
        )
        return cookies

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


def _make_gen_id() -> str:
    """Generate a client-side gen_id for c8o8Fe RPC (16-char repeating pattern)."""
    base = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
    return (base * 3)[:16]


# ---------------------------------------------------------------------------
# Lifespan: initialise GeminiClient once, reuse across all tool calls
# ---------------------------------------------------------------------------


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
    cookies = await asyncio.wait_for(asyncio.to_thread(_resolve_cookies), timeout=30)
    psid = cookies.get("__Secure-1PSID")
    if not psid:
        raise RuntimeError("Resolved Gemini cookies are missing __Secure-1PSID")
    psidts = cookies.get("__Secure-1PSIDTS") or None
    account_index = int(os.environ.get("GEMINI_ACCOUNT_INDEX", "0"))
    if account_index:
        logger.info("Using Google account index: %d", account_index)
    client = _GeminiClient(
        secure_1psid=psid,
        secure_1psidts=psidts,
        account_index=account_index,
        impersonate=os.environ.get("GEMINI_IMPERSONATE", "chrome145"),
    )
    _apply_cookies(client, cookies)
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


@asynccontextmanager
async def app_lifespan(server):
    state = {"gemini_client": None, "client_lock": asyncio.Lock(), "chat_sessions": {}}
    try:
        yield state
    finally:
        if state["gemini_client"] is not None:
            await state["gemini_client"].close()


mcp = FastMCP("gemini-webapi-mcp", lifespan=app_lifespan)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _get_client(ctx: Context):
    state = ctx.request_context.lifespan_context
    if state["gemini_client"] is None:
        async with state["client_lock"]:
            if state["gemini_client"] is None:
                state["gemini_client"] = await _new_client()
    return state["gemini_client"]


async def _invalidate_client(ctx: Context) -> None:
    state = ctx.request_context.lifespan_context
    async with state["client_lock"]:
        old = state["gemini_client"]
        state["gemini_client"] = None
        state["chat_sessions"].clear()
        if old is not None:
            try:
                await old.close()
            except Exception:
                logger.warning("closing stale Gemini client failed", exc_info=True)


def _is_stale_transport(exc: Exception) -> bool:
    from gemini_webapi import RequestTimeoutError

    if isinstance(exc, (TimeoutError, RequestTimeoutError)):
        return True
    msg = str(exc)
    return "curl: (28)" in msg or "Operation too slow" in msg


async def _await_text(ctx: Context, generation):
    try:
        return await asyncio.wait_for(generation, timeout=TEXT_TIMEOUT)
    except Exception as exc:
        if _is_stale_transport(exc):
            await _invalidate_client(ctx)
        raise


def _get_sessions(ctx: Context) -> dict:
    return ctx.request_context.lifespan_context["chat_sessions"]


_image_lock = asyncio.Lock()


@dataclass
class _ImageGeneration:
    tokens: dict[str, str] = field(default_factory=dict)
    metadata: list = field(default_factory=list)


_image_generation: ContextVar[_ImageGeneration | None] = ContextVar(
    "image_generation", default=None
)


def _patch_client(gemini_client):
    """Patch GeminiClient for current StreamGenerate format, images and 2x downloads.

    1. Rewrite StreamGenerate requests to the current 81-slot Gemini web shape.
    2. Use registered model ids (gemini-auto / gemini-4-hydrogen) and browser headers.
    3. Intercept response parsing to capture image download tokens for c8o8Fe RPC.
    """
    http = gemini_client.client  # curl_cffi.AsyncSession
    if getattr(http, "_gemini_mcp_patched", False):
        return

    _IMAGE_MODEL_ID = os.environ.get(
        "GEMINI_IMAGE_MODEL_ID", _GEMINI_MODELS[DEFAULT_IMAGE_MODEL]["model_id"]
    )
    _IMAGE_MODEL_CAPACITY = _GEMINI_MODELS[DEFAULT_IMAGE_MODEL]["capacity"]
    _IMAGE_MODEL_NUMBER = _GEMINI_MODELS[DEFAULT_IMAGE_MODEL]["model_number"]

    _IMAGE_BODY_PARAMS = {
        1: [os.environ.get("GEMINI_LANGUAGE", "en")],
        6: [1],
        7: 1,
        10: 1,
        11: 0,
        17: [[1]],
        18: 0,
        27: 1,
        30: [4],
        41: [1],
        53: 0,
        61: [],
        68: 2,
    }

    _orig_request = http.request
    _session_uuid = str(uuid.uuid4()).upper()

    async def patched_request(method, url, **kwargs):
        if method == "POST" and "StreamGenerate" in str(url):
            image_mode = _image_generation.get() is not None
            headers = dict(kwargs.get("headers") or {})
            req_uuid = str(uuid.uuid4()).upper()
            language = os.environ.get("GEMINI_LANGUAGE", "en")

            if image_mode and not _NO_REMAP:
                model_id, capacity, model_number = (
                    _IMAGE_MODEL_ID,
                    _IMAGE_MODEL_CAPACITY,
                    _IMAGE_MODEL_NUMBER,
                )
            else:
                model_id, capacity, model_number = _model_spec_from_headers(headers)

            headers["Content-Type"] = "application/x-www-form-urlencoded;charset=utf-8"
            headers["Origin"] = "https://gemini.google.com"
            headers["Referer"] = "https://gemini.google.com/"
            headers["X-Same-Domain"] = "1"
            headers["x-goog-ext-525001261-jspb"] = _model_header_json(
                model_id, capacity, model_number, _session_uuid
            )
            headers["x-goog-ext-73010989-jspb"] = "[0]"
            headers["x-goog-ext-73010990-jspb"] = "[0,0,0]"
            headers["x-goog-ext-525005358-jspb"] = json.dumps([req_uuid, 1], separators=(",", ":"))
            kwargs["headers"] = headers

            params = dict(kwargs.get("params") or {})
            params["hl"] = language
            kwargs["params"] = params

            data = kwargs.get("data")
            if isinstance(data, dict) and "f.req" in data:
                try:
                    outer = json.loads(data["f.req"])
                    inner = json.loads(outer[1])
                    if not isinstance(inner, list):
                        raise ValueError("inner f.req is not a list")
                    if len(inner) < 81:
                        inner.extend([None] * (81 - len(inner)))

                    if image_mode:
                        body_params = dict(_IMAGE_BODY_PARAMS)
                        body_params[1] = [language]
                    else:
                        body_params = {
                            1: [language],
                            6: [1],
                            7: 1,
                            10: 1,
                            11: 0,
                            17: [[0]],
                            18: 0,
                            27: 1,
                            30: [4],
                            41: [1],
                            53: 0,
                            61: [],
                            68: 1,
                        }
                    for idx, val in body_params.items():
                        inner[idx] = val
                    inner[59] = req_uuid
                    inner[79] = model_number
                    inner[80] = 1

                    if image_mode:
                        file_data = (
                            inner[0][3]
                            if isinstance(inner[0], list) and len(inner[0]) > 3
                            else None
                        )
                        if file_data and isinstance(file_data, list):
                            _MIME_MAP = {
                                ".png": "image/png",
                                ".jpg": "image/jpeg",
                                ".jpeg": "image/jpeg",
                                ".webp": "image/webp",
                                ".gif": "image/gif",
                                ".bmp": "image/bmp",
                            }
                            for fd in file_data:
                                if isinstance(fd, list) and len(fd) == 2:
                                    url_arr, filename = fd[0], fd[1]
                                    if isinstance(url_arr, list) and len(url_arr) == 1:
                                        ext = (
                                            Path(filename).suffix.lower()
                                            if isinstance(filename, str)
                                            else ""
                                        )
                                        mime = _MIME_MAP.get(ext, "image/png")
                                        fd[0] = [url_arr[0], 1, None, mime]
                                        fd.extend([None, None, None, None, None, None, [0]])

                    outer[1] = json.dumps(inner, separators=(",", ":"))
                    data["f.req"] = json.dumps(outer, separators=(",", ":"))
                    kwargs["data"] = data
                    if _DEBUG_TIMING:
                        logger.info("[req] model_hdr=%s", headers.get("x-goog-ext-525001261-jspb"))
                        logger.info(
                            "[req] inner idx 6=%s 7=%s 17=%s 30=%s 68=%s 79=%s len=%d",
                            inner[6] if len(inner) > 6 else "?",
                            inner[7] if len(inner) > 7 else "?",
                            inner[17] if len(inner) > 17 else "?",
                            inner[30] if len(inner) > 30 else "?",
                            inner[68] if len(inner) > 68 else "?",
                            inner[79] if len(inner) > 79 else "?",
                            len(inner),
                        )
                except Exception as _e:
                    if _DEBUG_TIMING:
                        logger.warning("[req] patch failed: %s", _e)

        return await _orig_request(method, url, **kwargs)

    http.request = patched_request
    http._gemini_mcp_patched = True
    _patch_image_parsers()
    logger.info("Patched GeminiClient with browser-compatible parameters")


@cache
def _patch_image_parsers():
    # --- Patch _parse_generated_images for new dict-based response format ---
    # Google changed response structure: [12][7][0] (list) -> [12][0]["8"] (dict).
    # See HanaokaYuzu/Gemini-API issues #229, #260, #264.
    import gemini_webapi.client as _gwc
    import orjson as _json
    from gemini_webapi.types import GeneratedImage
    from gemini_webapi.utils import get_nested_value
    from gemini_webapi.utils import parse_response_by_frame as _orig_parse

    _orig_parse_images = _gwc._parse_generated_images

    def _patched_parse_images(
        candidate_data, proxy=None, cookies=None, account_index=0, session_kwargs=None
    ):
        # Try original parser first (old list-based format)
        result = _orig_parse_images(candidate_data, proxy, cookies, account_index, session_kwargs)
        if result:
            return result

        # Fallback: new dict-based format at [12][0]["8"]
        val12 = get_nested_value(candidate_data, [12])
        if not isinstance(val12, list) or not val12:
            return result
        entry = val12[0]
        if not isinstance(entry, dict) or "8" not in entry:
            return result
        generated_images = []
        for gen_img_data in entry["8"]:
            # Structure: [[[null, null, null, [null, 1, "filename.png", "url", ...], ...], ...]]
            url_arr = get_nested_value(gen_img_data, [0, 0, 3])
            if isinstance(url_arr, list) and len(url_arr) >= 4:
                url = url_arr[3]
                token = url_arr[4] if len(url_arr) > 4 else None
                if url and isinstance(url, str) and url.startswith("http"):
                    generation = _image_generation.get()
                    if generation is not None and token:
                        generation.tokens[url] = token
                    # Force a download timeout so image.save()'s CDN fetch of the
                    # full-size (=s0) image can never hang the call forever.
                    sk = dict(session_kwargs or {})
                    sk.setdefault("timeout", DOWNLOAD_TIMEOUT)
                    generated_images.append(
                        GeneratedImage(
                            url=url,
                            title="[Generated Image]",
                            alt="",
                            proxy=proxy,
                            cookies=cookies,
                            account_index=account_index,
                            session_kwargs=sk,
                        )
                    )
        if generated_images:
            logger.info(
                "Parsed %d images from new dict-based response format", len(generated_images)
            )
        return generated_images

    _gwc._parse_generated_images = _patched_parse_images

    # --- Wrap parse_response_by_frame to capture image download tokens ---
    def _patched_parse(buffer):
        parts, remaining = _orig_parse(buffer)
        generation = _image_generation.get()
        if generation is None:
            return parts, remaining
        metadata = generation.metadata
        for part in parts:
            inner_json_str = get_nested_value(part, [2])
            if not inner_json_str:
                continue
            try:
                part_json = _json.loads(inner_json_str)
                # Capture conversation metadata (cid/rid)
                m_data = get_nested_value(part_json, [1])
                if isinstance(m_data, list) and len(m_data) >= 2 and m_data[0]:
                    if len(metadata) >= 3:
                        metadata[0] = m_data[0]
                        metadata[1] = m_data[1]
                    else:
                        metadata[:] = m_data
                # Capture image download tokens + rcid from candidates
                candidates = get_nested_value(part_json, [4], [])
                for cand in candidates:
                    rcid = get_nested_value(cand, [0])
                    if (
                        rcid
                        and isinstance(rcid, str)
                        and rcid.startswith("rc_")
                        and len(metadata) >= 2
                    ):
                        if len(metadata) == 2:
                            metadata.append(rcid)
                        else:
                            metadata[2] = rcid
                    # Old format: [12][7][0]
                    for gid in get_nested_value(cand, [12, 7, 0], []):
                        url = get_nested_value(gid, [0, 3, 3])
                        token = get_nested_value(gid, [0, 3, 5])
                        if url and token:
                            generation.tokens[url] = token
                    # New dict format: [12][0]["8"]
                    val12 = get_nested_value(cand, [12])
                    if isinstance(val12, list) and val12 and isinstance(val12[0], dict):
                        for gid in val12[0].get("8", []):
                            url_arr = get_nested_value(gid, [0, 0, 3])
                            if isinstance(url_arr, list) and len(url_arr) >= 5:
                                url, token = url_arr[3], url_arr[4]
                                if url and token:
                                    generation.tokens[url] = token
            except Exception:
                pass
        return parts, remaining

    _gwc.parse_response_by_frame = _patched_parse


async def _save_generated_image(image, client, filename: str, full_size: bool):
    """Save a generated image using the client's domain-scoped Cookies jar.

    GeneratedImage.cookies is coerced to a plain dict by Pydantic, which makes
    Image.save rebuild every cookie under `.google.com` and leak OSID/COMPASS to
    the lh3.google.com CDN hop (HTTP 403). Passing client.cookies preserves the
    original per-cookie domains.
    """
    return await image.save(
        path=str(IMAGES_DIR),
        filename=filename,
        cookies=client.cookies,
        verbose=False,
        full_size=full_size,
    )


def _handle_error(e: Exception) -> str:
    from gemini_webapi import APIError, AuthError, RequestTimeoutError

    if isinstance(e, AuthError):
        return (
            "Error: Authentication failed. Cookies may have expired. "
            "Re-login to gemini.google.com in Chrome or Brave, then call gemini_reset."
        )
    if isinstance(e, (TimeoutError, RequestTimeoutError)):
        return "Error: O Gemini excedeu o tempo limite. Tente novamente."
    if isinstance(e, APIError):
        return f"Error: Gemini API error — {e}"
    return f"Error: {type(e).__name__} — {e}"


async def _fetch_download_url(
    client, token: str, prompt: str, metadata: list, image_index: int = 0
) -> str | None:
    """Call c8o8Fe RPC to get a high-resolution (2x) download URL for a generated image.

    Google stores a 2x upscaled version accessible only through this RPC endpoint.
    Returns the download URL or None on failure.
    """
    import orjson as _json
    from gemini_webapi.constants import Endpoint
    from gemini_webapi.utils import parse_response_by_frame

    cid = metadata[0] if metadata else None
    rid = metadata[1] if len(metadata) > 1 else None
    rcid = metadata[2] if len(metadata) > 2 else None
    if not (rid and rcid and cid):
        logger.warning("c8o8Fe skipped: missing metadata (cid/rid/rcid)")
        return None

    gen_id = _make_gen_id()
    inner_payload = _json.dumps(
        [
            [
                [None, None, None, [None, None, None, None, None, token]],
                [
                    f"http://googleusercontent.com/image_generation_content/{image_index}",
                    image_index,
                ],
                None,
                [19, prompt],
                None,
                None,
                None,
                None,
                None,
                gen_id,
            ],
            [rid, rcid, cid, None, gen_id],
            1,
            0,
            1,
        ]
    ).decode("utf-8")

    outer_payload = _json.dumps([[["c8o8Fe", inner_payload, None, "generic"]]]).decode("utf-8")

    params: dict = {
        "rpcids": "c8o8Fe",
        "_reqid": client._reqid,
        "rt": "c",
        "source-path": Endpoint.get_source_path(client.account_index),
    }
    client._reqid += 100000
    if client.build_label:
        params["bl"] = client.build_label
    if client.session_id:
        params["f.sid"] = client.session_id

    try:
        resp = await client.client.post(
            Endpoint.get_batch_exec_url(client.account_index),
            params=params,
            data={"at": client.access_token, "f.req": outer_payload},
            headers={
                "x-goog-ext-525001261-jspb": "[1,null,null,null,null,null,null,0,[4,4]]",
                "x-goog-ext-73010989-jspb": "[0]",
            },
            timeout=60,
        )
        if resp.status_code != 200:
            logger.warning("c8o8Fe returned status %d", resp.status_code)
            return None

        text = resp.text
        if text.startswith(")]}'"):
            text = text[4:].lstrip()
        parts, _ = parse_response_by_frame(text)
        # parse_response_by_frame returns each sublist as a separate part:
        # part = ['wrb.fr', 'c8o8Fe', '["url"]', None, None, None, 'generic']
        for part in parts:
            if isinstance(part, list) and len(part) > 2 and part[1] == "c8o8Fe":
                inner_str = part[2]
                if inner_str and isinstance(inner_str, str):
                    inner = _json.loads(inner_str)
                    if isinstance(inner, list) and inner:
                        return inner[0]
        logger.warning("c8o8Fe: no download URL in response (%d parts parsed)", len(parts))
    except Exception as exc:
        logger.warning("c8o8Fe failed: %s", exc)
    return None


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


@mcp.tool(
    name="gemini_start_chat",
    annotations={
        "title": "Start Gemini Chat Session",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def gemini_start_chat(
    ctx: Context,
    model: str | None = None,
) -> str:
    """Start a new multi-turn chat session with Gemini.

    The session maintains conversation history so follow-up messages
    have full context. Pass the returned session_id to gemini_chat.

    Args:
        model: Model name for this session. Defaults to gemini-auto.

    Returns:
        JSON with session_id to use in subsequent gemini_chat calls.
    """
    try:
        resolved_model = _resolve_model(model)
        client = await _get_client(ctx)
        chat = client.start_chat(model=resolved_model)
        session_id = str(uuid.uuid4())[:8]
        _get_sessions(ctx)[session_id] = chat
        return json.dumps(
            {
                "session_id": session_id,
                "model": resolved_model["model_name"],
                "message": f"Chat session started. Use session_id '{session_id}' in gemini_chat.",
            }
        )
    except Exception as e:
        return _handle_error(e)


@mcp.tool(
    name="gemini_chat",
    annotations={
        "title": "Gemini Chat",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": True,
    },
)
async def gemini_chat(
    prompt: str,
    ctx: Context,
    model: str | None = None,
    session_id: str | None = None,
) -> str:
    """Send a text prompt to Google Gemini and get a response.

    Args:
        prompt: The text prompt to send to Gemini.
        model: Model name (e.g. 'gemini-auto', 'gemini-4-hydrogen').
               Defaults to gemini-auto.
        session_id: Optional session ID from gemini_start_chat for
                    multi-turn conversation with context.

    Returns:
        Gemini's text response. When using flash-thinking model,
        also includes the model's reasoning process.
    """
    try:
        if session_id:
            sessions = _get_sessions(ctx)
            chat = sessions.get(session_id)
            if not chat:
                return f"Error: Session '{session_id}' not found. Start a new one with gemini_start_chat."
            generation = chat.send_message(prompt)
        else:
            resolved_model = _resolve_model(model)
            client = await _get_client(ctx)
            generation = client.generate_content(prompt, model=resolved_model)

        response = await _await_text(ctx, generation)

        text = response.text or "(empty response)"
        thoughts = response.thoughts
        if thoughts:
            return f"**Thinking:**\n{thoughts}\n\n**Response:**\n{text}"
        return text
    except Exception as e:
        return _handle_error(e)


@mcp.tool(
    name="gemini_generate_image",
    annotations={
        "title": "Gemini Image Generation",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": True,
    },
)
async def gemini_generate_image(
    prompt: str,
    ctx: Context,
    model: str | None = None,
    files: list[str] | None = None,
    conversation_id: list[str] | None = None,
) -> str:
    """Generate or edit images with Gemini.

    Without files: generates a new image from the text prompt.
    With files: edits/transforms the provided image(s) based on the prompt.

    Pass conversation_id from a previous call to continue refining images
    in the same conversation thread (e.g. "make it more dramatic", "add rain").
    You can also use a cid from the Gemini web URL (gemini.google.com/app/{cid}).

    Images are saved to ~/Pictures/gemini/ and full file paths are returned.

    Args:
        prompt: Description of the image to generate, or editing instruction
                (e.g. 'change the background to blue', 'make it a cartoon').
        model: Model name. Defaults to gemini-4-hydrogen
               (Nano Banana 2, supports non-square aspect ratios).
        files: Optional list of file paths to images to edit/transform.
        conversation_id: Optional list of [cid, rid, rcid] from a previous
                         gemini_generate_image response to continue the conversation.
                         Passing just [cid] (from browser URL) also works.

    Returns:
        JSON with generated image paths, conversation_id for continuation, or an error message.
    """
    import time

    t0 = time.monotonic()
    try:
        resolved_model = _resolve_model(model or DEFAULT_IMAGE_MODEL)

        # Validate input files
        resolved_files = []
        if files:
            for f in files:
                p = Path(f).expanduser().resolve()
                if not p.exists():
                    return f"Error: File not found — {p}"
                resolved_files.append(str(p))

        client = await _get_client(ctx)
        chat = None
        generation = _ImageGeneration()
        async with _image_lock:
            t = _stage("acquired image lock", t0)
            context_token = _image_generation.set(generation)
            try:
                if conversation_id:
                    chat = client.start_chat(
                        metadata=conversation_id,
                        model=resolved_model,
                    )
                    gen_coro = chat.send_message(prompt, files=resolved_files or None)
                else:
                    kwargs = {"model": resolved_model}
                    if resolved_files:
                        kwargs["files"] = resolved_files
                    gen_coro = client.generate_content(prompt, **kwargs)
                # Hard cap: never let the library's stall-retry loop run for
                # minutes when Gemini throttles the account. Fail fast instead.
                response = await asyncio.wait_for(gen_coro, timeout=GEN_TIMEOUT)
            except TimeoutError:
                logger.warning("generate_content exceeded %.0fs cap — aborting", GEN_TIMEOUT)
                return (
                    f"Error: Gemini did not return an image within {GEN_TIMEOUT:.0f}s "
                    "via the library (the browser is usually faster). Try again."
                )
            finally:
                _image_generation.reset(context_token)
            _stage("generate_content returned", t)

        if not response.images:
            return response.text or "No images were generated. Try rephrasing your prompt."

        # --- Try to get 2x download URLs via c8o8Fe RPC ---
        # Prefer metadata from response parsing
        # (captures raw stream data needed for c8o8Fe). Fall back to chat metadata.
        if generation.metadata and generation.metadata[0]:
            metadata = generation.metadata
        elif chat:
            metadata = [chat.cid or "", chat.rid or "", chat.rcid or ""]
        else:
            metadata = []
        download_urls: dict[int, str] = {}
        if not _SKIP_2X:
            for i, image in enumerate(response.images):
                token = generation.tokens.get(image.url)
                if token and metadata:
                    logger.info("Requesting 2x download URL for image %d...", i)
                    dl_url = await _fetch_download_url(client, token, prompt, metadata, i)
                    if dl_url:
                        download_urls[i] = dl_url
                        logger.info("Got 2x download URL for image %d", i)
        t = _stage("c8o8Fe (2x url) done", t)

        IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        saved = []

        for i, image in enumerate(response.images):
            # Ensure a download timeout even if this image came from the
            # original (non-patched) parser, where session_kwargs is empty.
            try:
                if "timeout" not in getattr(image, "session_kwargs", {}):
                    image.session_kwargs = {
                        **getattr(image, "session_kwargs", {}),
                        "timeout": DOWNLOAD_TIMEOUT,
                    }
            except Exception:
                pass
            # Use 2x upscale URL from c8o8Fe if available
            has_upscale = i in download_urls
            if has_upscale:
                # Use c8o8Fe 2x URL with =s0 for full resolution (not =s2048 which downscales)
                image.url = re.sub(r"=[^/]*$", "", download_urls[i]) + "=s0"
            elif re.search(r"=s\d+(-[a-z0-9]+)*$", image.url):
                # googleusercontent URL with an explicit =sNNNN size suffix: bump to
                # =s0 for full resolution. gg-dl token URLs have no such suffix and
                # reject =s0 with HTTP 400, so we leave those untouched (download as-is,
                # which already returns the full-size image).
                image.url = re.sub(r"=s\d+(-[a-z0-9]+)*$", "=s0", image.url)

            try:
                # full_size=False only when c8o8Fe already gave us a URL with =s0;
                # otherwise library's =s2048 is needed for full-size preview download.
                # Without this gating, an un-upscaled URL with no suffix drops to a
                # ~382px thumbnail instead of the ~896px preview.
                filepath = await _save_generated_image(
                    image,
                    client,
                    f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{i}.png",
                    full_size=not has_upscale,
                )
            except Exception as save_err:
                logger.warning("Image save failed for %d: %s", i, save_err)
                continue
            t = _stage(f"download+save image {i}", t)

            if not filepath:
                continue

            try:
                _remove_watermark(filepath, upscaled=has_upscale)
            except Exception as wm_err:
                logger.warning("Watermark removal failed: %s", wm_err)
            t = _stage(f"watermark removal image {i}", t)
            title = getattr(image, "title", None) or f"image_{i}"
            saved.append({"title": title, "path": filepath, "dir": str(IMAGES_DIR)})

        # For response: prefer chat metadata (clean cid/rid/rcid), fall back to raw
        if chat:
            conv_id = [chat.cid or "", chat.rid or "", chat.rcid or ""]
        else:
            conv_id = metadata[:3] if metadata and metadata[0] else None
        result = {
            "text": response.text or "",
            "images_saved_to": str(IMAGES_DIR),
            "images": saved,
            "conversation_id": conv_id,
        }
        return json.dumps(result, ensure_ascii=False, indent=2)

    except Exception as e:
        return _handle_error(e)


@mcp.tool(
    name="gemini_upload_file",
    annotations={
        "title": "Gemini File Upload & Analysis",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": True,
    },
)
async def gemini_upload_file(
    file_path: str,
    ctx: Context,
    prompt: str = "Describe this file.",
    model: str | None = None,
) -> str:
    """Upload a file (image, PDF, document, video) to Gemini and ask a question about it.

    Args:
        file_path: Absolute path to the file to upload.
        prompt: Question or instruction about the file
                (e.g. 'What is shown in this image?').
        model: Model name. Defaults to gemini-auto.

    Returns:
        Gemini's text response about the uploaded file.
    """
    try:
        p = Path(file_path).expanduser().resolve()
        if not p.exists():
            return f"Error: File not found — {p}"

        resolved_model = _resolve_model(model)
        client = await _get_client(ctx)
        response = await _await_text(
            ctx,
            client.generate_content(prompt, model=resolved_model, files=[str(p)]),
        )
        return response.text or "(empty response)"

    except Exception as e:
        return _handle_error(e)


@mcp.tool(
    name="gemini_analyze_url",
    annotations={
        "title": "Gemini URL Analysis",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": True,
    },
)
async def gemini_analyze_url(
    url: str,
    ctx: Context,
    prompt: str = "Summarize this content.",
    model: str | None = None,
) -> str:
    """Analyze a URL — YouTube videos, webpages, articles, etc.

    Gemini can watch YouTube videos and read webpages, then answer
    questions about their content.

    Args:
        url: The URL to analyze (YouTube, article, webpage, etc.).
        prompt: Question or instruction about the content
                (e.g. 'Summarize this video', 'What are the key points?').
        model: Model name. Defaults to gemini-auto.

    Returns:
        Gemini's analysis of the URL content.
    """
    try:
        resolved_model = _resolve_model(model)
        client = await _get_client(ctx)
        full_prompt = f"{prompt}\n\n{url}"
        response = await _await_text(
            ctx,
            client.generate_content(full_prompt, model=resolved_model),
        )
        return response.text or "(empty response)"
    except Exception as e:
        return _handle_error(e)


@mcp.tool(
    name="gemini_usage",
    annotations={
        "title": "Gemini Usage Quota",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": True,
    },
)
async def gemini_usage(ctx: Context) -> str:
    """Read the signed-in Gemini web usage meter (short ~5h compute window).

    Calls BardChatUi CheckGeminiQuota (rpcid qpEbW). The official /usage
    weekly bar is a separate hop and is returned as weekly=null in v1.

    Returns:
        JSON with percent_used, used, remaining, limit, resets_at,
        resets_at_unix, window (short|weekly), and weekly (object or null).
    """
    try:
        client = await _get_client(ctx)
        try:
            snapshot = await fetch_quota(client)
        except QuotaRpcError as exc:
            if exc.code != 7:
                raise
            await _invalidate_client(ctx)
            client = await _get_client(ctx)
            snapshot = await fetch_quota(client)
        return json.dumps(snapshot, ensure_ascii=False)
    except Exception as e:
        return _handle_error(e)


@mcp.tool(
    name="gemini_reset",
    annotations={
        "title": "Reset Gemini Client",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def gemini_reset(ctx: Context) -> str:
    """Re-initialise the Gemini client (refresh cookies, clear state).

    Use this when you get authentication errors or want a fresh session.

    Returns:
        Confirmation message or error.
    """
    try:
        state = ctx.request_context.lifespan_context
        async with state["client_lock"]:
            old = state["gemini_client"]
            state["gemini_client"] = await _new_client()
            state["chat_sessions"].clear()
            if old is not None:
                await old.close()
        return "Gemini client re-initialised with fresh cookies."

    except Exception as e:
        return _handle_error(e)
