"""Rewrite StreamGenerate POSTs to the current 81-slot Gemini web shape."""

from __future__ import annotations

import json
import logging
import os
import uuid
from pathlib import Path

from gemini_webapi_mcp.image_parsers import _image_generation, _patch_image_parsers
from gemini_webapi_mcp.models import (
    _GEMINI_MODELS,
    DEFAULT_IMAGE_MODEL,
    _model_header_json,
    _model_spec_from_headers,
)

logger = logging.getLogger("gemini_mcp")

_MIME_MAP = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}


def _text_body_params(language: str) -> dict:
    return {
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


def _image_body_params(language: str) -> dict:
    params = dict(_text_body_params(language))
    params[17] = [[1]]
    params[68] = 2
    return params


def _image_model_spec() -> tuple[str, int, int]:
    spec = _GEMINI_MODELS[DEFAULT_IMAGE_MODEL]
    return (
        os.environ.get("GEMINI_IMAGE_MODEL_ID", spec["model_id"]),
        spec["capacity"],
        spec["model_number"],
    )


def _rewrite_image_file_slots(inner: list) -> None:
    file_data = inner[0][3] if isinstance(inner[0], list) and len(inner[0]) > 3 else None
    if not (file_data and isinstance(file_data, list)):
        return
    for fd in file_data:
        if not (isinstance(fd, list) and len(fd) == 2):
            continue
        url_arr, filename = fd[0], fd[1]
        if not (isinstance(url_arr, list) and len(url_arr) == 1):
            continue
        ext = Path(filename).suffix.lower() if isinstance(filename, str) else ""
        fd[0] = [url_arr[0], 1, None, _MIME_MAP.get(ext, "image/png")]
        fd.extend([None, None, None, None, None, None, [0]])


def _rewrite_stream_body(data, language: str, image_mode: bool, req_uuid: str, model_number: int):
    if not (isinstance(data, dict) and "f.req" in data):
        return data
    try:
        outer = json.loads(data["f.req"])
        inner = json.loads(outer[1])
        if not isinstance(inner, list):
            raise ValueError(f"inner f.req is not a list: received {type(inner).__name__}")
        if len(inner) < 81:
            inner.extend([None] * (81 - len(inner)))
        body_params = _image_body_params(language) if image_mode else _text_body_params(language)
        for idx, val in body_params.items():
            inner[idx] = val
        inner[59] = req_uuid
        inner[79] = model_number
        inner[80] = 1
        if image_mode:
            _rewrite_image_file_slots(inner)
        outer[1] = json.dumps(inner, separators=(",", ":"))
        data["f.req"] = json.dumps(outer, separators=(",", ":"))
        if os.environ.get("GEMINI_DEBUG_TIMING") == "1":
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
    except Exception as exc:
        if os.environ.get("GEMINI_DEBUG_TIMING") == "1":
            logger.warning("[req] patch failed: %s", exc)
    return data


def _stream_generate_headers(headers, model_id, capacity, model_number, session_uuid, req_uuid):
    out = dict(headers)
    out["Content-Type"] = "application/x-www-form-urlencoded;charset=utf-8"
    out["Origin"] = "https://gemini.google.com"
    out["Referer"] = "https://gemini.google.com/"
    out["X-Same-Domain"] = "1"
    out["x-goog-ext-525001261-jspb"] = _model_header_json(
        model_id, capacity, model_number, session_uuid
    )
    out["x-goog-ext-73010989-jspb"] = "[0]"
    out["x-goog-ext-73010990-jspb"] = "[0,0,0]"
    out["x-goog-ext-525005358-jspb"] = json.dumps([req_uuid, 1], separators=(",", ":"))
    return out


def _patch_client(gemini_client):
    """Patch GeminiClient for current StreamGenerate format, images and 2x downloads."""
    http = gemini_client.client
    if getattr(http, "_gemini_mcp_patched", False):
        return

    session_uuid = str(uuid.uuid4()).upper()
    orig_request = http.request

    async def patched_request(method, url, **kwargs):
        if method == "POST" and "StreamGenerate" in str(url):
            kwargs = _rewrite_stream_generate(kwargs, session_uuid)
        return await orig_request(method, url, **kwargs)

    http.request = patched_request
    http._gemini_mcp_patched = True
    _patch_image_parsers()
    logger.info("Patched GeminiClient with browser-compatible parameters")


def _rewrite_stream_generate(kwargs: dict, session_uuid: str) -> dict:
    image_mode = _image_generation.get() is not None
    headers = dict(kwargs.get("headers") or {})
    req_uuid = str(uuid.uuid4()).upper()
    language = os.environ.get("GEMINI_LANGUAGE", "en")
    no_remap = os.environ.get("GEMINI_NO_REMAP") == "1"
    if image_mode and not no_remap:
        model_id, capacity, model_number = _image_model_spec()
    else:
        model_id, capacity, model_number = _model_spec_from_headers(headers)
    kwargs["headers"] = _stream_generate_headers(
        headers, model_id, capacity, model_number, session_uuid, req_uuid
    )
    params = dict(kwargs.get("params") or {})
    params["hl"] = language
    kwargs["params"] = params
    kwargs["data"] = _rewrite_stream_body(
        kwargs.get("data"), language, image_mode, req_uuid, model_number
    )
    if os.environ.get("GEMINI_DEBUG_TIMING") == "1":
        logger.info("[req] model_hdr=%s", kwargs["headers"].get("x-goog-ext-525001261-jspb"))
    return kwargs
