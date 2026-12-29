"""Self-calibrating reverse alpha-blend of the Gemini ✦ watermark.

Gemini stamps a small neutral-white sparkle near the bottom-right corner.
Position, size and opacity drift with the pipeline, so we measure them from
the frame using the ✦ shape in assets/wm_alpha_edit.npy.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger("gemini_mcp")

_ASSETS_DIR = Path(__file__).resolve().parent / "assets"
_WHITE = 255.0
_ANCHOR_MARGINS = (96, 32)
_MIN_ALPHA = 0.05
_CORR_GHOST = -0.30
_CORR_WORSE = 0.10
_wm_shape = None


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
    """Correlation of background-subtracted luminance with the ✦ shape."""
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
    """Least-squares per-image opacity A of the white ✦ overlay, from the frame."""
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


def _try_subtract_anchor(arr, image_path: str, margin: int, logo: int, sh) -> bool:
    w = arr.shape[1]
    h = arr.shape[0]
    x0, y0 = w - margin - logo, h - margin - logo
    if x0 < 0 or y0 < 0:
        return False
    box = arr[y0 : y0 + logo, x0 : x0 + logo]
    if box.shape[0] != logo or box.shape[1] != logo:
        return False
    A = _estimate_alpha(arr, x0, y0, logo)
    if A is None or A < _MIN_ALPHA:
        return False
    before_corr = _star_corr(box, sh)
    before = arr.copy()
    alpha = sh * A
    premult = (alpha * _WHITE)[..., None]
    _reverse_at(arr, x0, y0, logo, alpha, premult)
    after = _star_corr(arr[y0 : y0 + logo, x0 : x0 + logo], sh)
    if after < _CORR_GHOST or abs(after) > abs(before_corr) + _CORR_WORSE:
        arr[:] = before
        logger.info(
            "✦ anchor m%d reverted (corr %.2f→%.2f): %s",
            margin,
            before_corr,
            after,
            image_path,
        )
        return False
    logger.info(
        "✦ removed at m%d (logo %d A %.2f, corr %.2f→%.2f): %s",
        margin,
        logo,
        A,
        before_corr,
        after,
        image_path,
    )
    return True


def _remove_watermark(image_path: str, upscaled: bool = False) -> bool | None:
    """Remove the Gemini ✦ from image_path in place by reverse alpha-blend.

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
            if _try_subtract_anchor(arr, image_path, margin, logo, sh):
                removed = True
        if removed:
            Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8)).save(image_path)
            return True
        return None
    except Exception as exc:
        logger.warning("watermark removal failed on %s: %s", image_path, exc)
        return None
