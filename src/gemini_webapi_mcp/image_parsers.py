"""Patches for Gemini image parse: dict-based [12][0]["8"] and download tokens."""

from __future__ import annotations

import logging
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import cache

from gemini_webapi_mcp.settings import DOWNLOAD_TIMEOUT

logger = logging.getLogger("gemini_mcp")


@dataclass
class _ImageGeneration:
    tokens: dict[str, str] = field(default_factory=dict)
    metadata: list = field(default_factory=list)


_image_generation: ContextVar[_ImageGeneration | None] = ContextVar(
    "image_generation", default=None
)


@cache
def _patch_image_parsers():
    # Google changed response structure: [12][7][0] (list) -> [12][0]["8"] (dict).
    # See HanaokaYuzu/Gemini-API issues #229, #260, #264.
    import gemini_webapi.client as _gwc
    import orjson as _json
    from gemini_webapi.utils import get_nested_value
    from gemini_webapi.utils import parse_response_by_frame as _orig_parse

    _orig_parse_images = _gwc._parse_generated_images

    def _patched_parse_images(
        candidate_data, proxy=None, cookies=None, account_index=0, session_kwargs=None
    ):
        result = _orig_parse_images(candidate_data, proxy, cookies, account_index, session_kwargs)
        if result:
            return result
        generated = _images_from_dict_format(
            candidate_data, proxy, cookies, account_index, session_kwargs
        )
        if generated:
            logger.info("Parsed %d images from new dict-based response format", len(generated))
        return generated or result

    def _patched_parse(buffer):
        parts, remaining = _orig_parse(buffer)
        generation = _image_generation.get()
        if generation is None:
            return parts, remaining
        _capture_generation_tokens(parts, generation, _json, get_nested_value)
        return parts, remaining

    _gwc._parse_generated_images = _patched_parse_images
    _gwc.parse_response_by_frame = _patched_parse


def _images_from_dict_format(candidate_data, proxy, cookies, account_index, session_kwargs):
    from gemini_webapi.types import GeneratedImage
    from gemini_webapi.utils import get_nested_value

    val12 = get_nested_value(candidate_data, [12])
    if not isinstance(val12, list) or not val12:
        return []
    entry = val12[0]
    if not isinstance(entry, dict) or "8" not in entry:
        return []
    generated_images = []
    for gen_img_data in entry["8"]:
        url_arr = get_nested_value(gen_img_data, [0, 0, 3])
        if not (isinstance(url_arr, list) and len(url_arr) >= 4):
            continue
        url = url_arr[3]
        token = url_arr[4] if len(url_arr) > 4 else None
        if not (url and isinstance(url, str) and url.startswith("http")):
            continue
        generation = _image_generation.get()
        if generation is not None and token:
            generation.tokens[url] = token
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
    return generated_images


def _capture_generation_tokens(parts, generation, _json, get_nested_value) -> None:
    metadata = generation.metadata
    for part in parts:
        inner_json_str = get_nested_value(part, [2])
        if not inner_json_str:
            continue
        try:
            part_json = _json.loads(inner_json_str)
        except Exception:
            continue
        _capture_conversation_metadata(part_json, metadata, get_nested_value)
        for cand in get_nested_value(part_json, [4], []):
            _capture_candidate_tokens(cand, generation, metadata, get_nested_value)


def _capture_conversation_metadata(part_json, metadata, get_nested_value) -> None:
    m_data = get_nested_value(part_json, [1])
    if not (isinstance(m_data, list) and len(m_data) >= 2 and m_data[0]):
        return
    if len(metadata) >= 3:
        metadata[0] = m_data[0]
        metadata[1] = m_data[1]
        return
    metadata[:] = m_data


def _capture_candidate_tokens(cand, generation, metadata, get_nested_value) -> None:
    rcid = get_nested_value(cand, [0])
    if rcid and isinstance(rcid, str) and rcid.startswith("rc_") and len(metadata) >= 2:
        if len(metadata) == 2:
            metadata.append(rcid)
        else:
            metadata[2] = rcid
    for gid in get_nested_value(cand, [12, 7, 0], []):
        url = get_nested_value(gid, [0, 3, 3])
        token = get_nested_value(gid, [0, 3, 5])
        if url and token:
            generation.tokens[url] = token
    val12 = get_nested_value(cand, [12])
    if not (isinstance(val12, list) and val12 and isinstance(val12[0], dict)):
        return
    for gid in val12[0].get("8", []):
        url_arr = get_nested_value(gid, [0, 0, 3])
        if isinstance(url_arr, list) and len(url_arr) >= 5:
            url, token = url_arr[3], url_arr[4]
            if url and token:
                generation.tokens[url] = token
