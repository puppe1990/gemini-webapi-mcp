"""Save generated images and fetch the c8o8Fe 2x download URL."""

from __future__ import annotations

import logging
import random
import string

from gemini_webapi_mcp.settings import IMAGES_DIR

logger = logging.getLogger("gemini_mcp")


def _make_gen_id() -> str:
    """Generate a client-side gen_id for c8o8Fe RPC (16-char repeating pattern)."""
    base = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
    return (base * 3)[:16]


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


def _c8o8Fe_inner_payload(token: str, prompt: str, metadata: list, image_index: int, gen_id: str):
    import orjson as _json

    cid = metadata[0] if metadata else None
    rid = metadata[1] if len(metadata) > 1 else None
    rcid = metadata[2] if len(metadata) > 2 else None
    return _json.dumps(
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


def _url_from_c8o8Fe_parts(parts) -> str | None:
    import orjson as _json

    for part in parts:
        if not (isinstance(part, list) and len(part) > 2 and part[1] == "c8o8Fe"):
            continue
        inner_str = part[2]
        if inner_str and isinstance(inner_str, str):
            inner = _json.loads(inner_str)
            if isinstance(inner, list) and inner:
                return inner[0]
    return None


async def _fetch_download_url(
    client, token: str, prompt: str, metadata: list, image_index: int = 0
) -> str | None:
    """Call c8o8Fe RPC to get a high-resolution (2x) download URL.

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
    inner_payload = _c8o8Fe_inner_payload(token, prompt, metadata, image_index, gen_id)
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
        url = _url_from_c8o8Fe_parts(parts)
        if url:
            return url
        logger.warning("c8o8Fe: no download URL in response (%d parts parsed)", len(parts))
    except Exception as exc:
        logger.warning("c8o8Fe failed: %s", exc)
    return None
