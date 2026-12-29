"""Watermark removal tests for the current reverse-alpha implementation.

Synthetic blends use the same normalized sparkle shape and the two anchors the
server processes (48px logo at 96px/32px from the bottom-right). The clean
image case must stay untouched (the old implementation had a false positive
from a tiny fitted alpha). The real fixture exercises the busy-background
corner from issue reports.
"""

import os
import sys
import tempfile

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from gemini_webapi_mcp import watermark as S  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
LOGO = 48


def _clean_base(w, h, seed=0):
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    base = 130 + 40 * np.sin(xx / 53.0) + 35 * np.cos(yy / 61.0)
    return np.clip(base[..., None] + rng.normal(0, 4, (h, w, 3)), 0, 255).astype(np.float32)


def _blend(base, margin, opacity):
    shape = S._shape_at(LOGO)
    alpha = shape * opacity
    premult = (alpha * 255.0)[..., None]
    x0 = base.shape[1] - margin - LOGO
    y0 = base.shape[0] - margin - LOGO
    watermarked = base.copy()
    watermarked[y0 : y0 + LOGO, x0 : x0 + LOGO] = (
        base[y0 : y0 + LOGO, x0 : x0 + LOGO] * (1.0 - alpha)[..., None] + premult
    )
    return watermarked, (x0, y0)


def _run_remove(arr):
    path = tempfile.mktemp(suffix=".png")
    Image.fromarray(arr.astype(np.uint8)).save(path)
    try:
        removed = S._remove_watermark(path)
        out = np.asarray(Image.open(path).convert("RGB"), dtype=np.float32)
    finally:
        os.remove(path)
    return removed, out


def _assert_clean(name, base, watermarked, anchor, max_err=8.0):
    removed, recovered = _run_remove(watermarked)
    x0, y0 = anchor
    err = float(
        np.abs(
            recovered[y0 : y0 + LOGO, x0 : x0 + LOGO] - base[y0 : y0 + LOGO, x0 : x0 + LOGO]
        ).max()
    )
    assert removed, f"{name}: watermark not detected"
    assert err <= max_err, f"{name}: patch error {err:.1f} > {max_err}"


def test_portrait_margin_96():
    base = _clean_base(1600, 2000, 1)
    watermarked, anchor = _blend(base, 96, 0.35)
    _assert_clean("portrait-96", base, watermarked, anchor)


def test_landscape_margin_32():
    base = _clean_base(2000, 1200, 2)
    watermarked, anchor = _blend(base, 32, 0.5)
    _assert_clean("landscape-32", base, watermarked, anchor)


def test_strong_opacity_margin_96():
    base = _clean_base(1600, 1600, 3)
    watermarked, anchor = _blend(base, 96, 0.9)
    _assert_clean("strong-96", base, watermarked, anchor)


def test_no_false_positive_clean():
    clean = _clean_base(1600, 1200, 9)
    removed, result = _run_remove(clean)
    assert not removed, "false positive on clean image"
    assert float(np.abs(result - clean).max()) < 1.0, "clean image was modified"


def test_real_busy_corner_detected_and_cleaned():
    path = os.path.join(FIXTURES, "busy_corner_1280.png")
    arr = np.asarray(Image.open(path).convert("RGB"), dtype=np.float32)
    removed, result = _run_remove(arr)
    assert removed, "real busy: watermark not detected"
    h, w = result.shape[:2]
    shape = S._shape_at(LOGO)
    for margin in S._ANCHOR_MARGINS:
        x0, y0 = w - margin - LOGO, h - margin - LOGO
        box = result[y0 : y0 + LOGO, x0 : x0 + LOGO]
        corr = abs(S._star_corr(box, shape))
        assert corr < 0.30, f"real busy: sparkle/artifact remains at margin {margin} ({corr:.3f})"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"[PASS] {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"[FAIL] {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
