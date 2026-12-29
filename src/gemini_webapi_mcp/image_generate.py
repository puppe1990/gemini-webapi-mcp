"""Run one Gemini image generation/edit and save PNGs under IMAGES_DIR."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path

from gemini_webapi_mcp.image_download import _fetch_download_url, _save_generated_image
from gemini_webapi_mcp.image_parsers import _image_generation, _ImageGeneration
from gemini_webapi_mcp.settings import DOWNLOAD_TIMEOUT, GEN_TIMEOUT, IMAGES_DIR
from gemini_webapi_mcp.watermark import _remove_watermark

logger = logging.getLogger("gemini_mcp")

_image_lock = asyncio.Lock()
_SKIP_2X = os.environ.get("GEMINI_SKIP_2X", "0") != "0"


def _log_stage(label: str, t0: float) -> float:
    now = time.monotonic()
    if os.environ.get("GEMINI_DEBUG_TIMING") == "1":
        logger.info("[timing] %s: %.2fs", label, now - t0)
    return now


def _resolve_input_files(files: list[str] | None) -> list[str] | str:
    resolved = []
    for item in files or []:
        path = Path(item).expanduser().resolve()
        if not path.exists():
            return f"Error: File not found — {path}"
        resolved.append(str(path))
    return resolved


def _apply_download_timeout(image) -> None:
    try:
        if "timeout" not in getattr(image, "session_kwargs", {}):
            image.session_kwargs = {
                **getattr(image, "session_kwargs", {}),
                "timeout": DOWNLOAD_TIMEOUT,
            }
    except Exception:
        pass


def _apply_fullsize_url(image, download_url: str | None) -> bool:
    has_upscale = download_url is not None
    if has_upscale:
        image.url = re.sub(r"=[^/]*$", "", download_url) + "=s0"
        return True
    if re.search(r"=s\d+(-[a-z0-9]+)*$", image.url):
        image.url = re.sub(r"=s\d+(-[a-z0-9]+)*$", "=s0", image.url)
    return False


async def _collect_2x_urls(client, prompt: str, response, generation) -> dict[int, str]:
    download_urls: dict[int, str] = {}
    if _SKIP_2X:
        return download_urls
    metadata = generation.metadata
    if not (metadata and metadata[0]):
        return download_urls
    for i, image in enumerate(response.images):
        token = generation.tokens.get(image.url)
        if token and metadata:
            logger.info("Requesting 2x download URL for image %d...", i)
            dl_url = await _fetch_download_url(client, token, prompt, metadata, i)
            if dl_url:
                download_urls[i] = dl_url
                logger.info("Got 2x download URL for image %d", i)
    return download_urls


async def _save_response_images(client, response, download_urls: dict[int, str], t0: float):
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    saved = []
    t = t0
    for i, image in enumerate(response.images):
        _apply_download_timeout(image)
        has_upscale = _apply_fullsize_url(image, download_urls.get(i))
        try:
            filepath = await _save_generated_image(
                image,
                client,
                f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{i}.png",
                full_size=not has_upscale,
            )
        except Exception as save_err:
            logger.warning("Image save failed for %d: %s", i, save_err)
            continue
        t = _log_stage(f"download+save image {i}", t)
        if not filepath:
            continue
        try:
            _remove_watermark(filepath, upscaled=has_upscale)
        except Exception as wm_err:
            logger.warning("Watermark removal failed: %s", wm_err)
        t = _log_stage(f"watermark removal image {i}", t)
        title = getattr(image, "title", None) or f"image_{i}"
        saved.append({"title": title, "path": filepath, "dir": str(IMAGES_DIR)})
    return saved


def _conversation_metadata(generation, chat) -> list:
    if generation.metadata and generation.metadata[0]:
        return generation.metadata
    if chat:
        return [chat.cid or "", chat.rid or "", chat.rcid or ""]
    return []


async def run_image_generation(
    client,
    prompt: str,
    resolved_model: dict,
    files: list[str] | None,
    conversation_id: list[str] | None,
) -> str:
    resolved_files = _resolve_input_files(files)
    if isinstance(resolved_files, str):
        return resolved_files
    t0 = time.monotonic()
    generation = _ImageGeneration()
    chat = None
    async with _image_lock:
        t = _log_stage("acquired image lock", t0)
        context_token = _image_generation.set(generation)
        try:
            if conversation_id:
                chat = client.start_chat(metadata=conversation_id, model=resolved_model)
                gen_coro = chat.send_message(prompt, files=resolved_files or None)
            else:
                kwargs = {"model": resolved_model}
                if resolved_files:
                    kwargs["files"] = resolved_files
                gen_coro = client.generate_content(prompt, **kwargs)
            response = await asyncio.wait_for(gen_coro, timeout=GEN_TIMEOUT)
        except TimeoutError:
            logger.warning("generate_content exceeded %.0fs cap — aborting", GEN_TIMEOUT)
            return (
                f"Error: Gemini did not return an image within {GEN_TIMEOUT:.0f}s "
                "via the library (the browser is usually faster). Try again."
            )
        finally:
            _image_generation.reset(context_token)
        _log_stage("generate_content returned", t)

    if not response.images:
        return response.text or "No images were generated. Try rephrasing your prompt."

    metadata = _conversation_metadata(generation, chat)
    generation.metadata = metadata
    download_urls = await _collect_2x_urls(client, prompt, response, generation)
    _log_stage("c8o8Fe (2x url) done", t0)
    saved = await _save_response_images(client, response, download_urls, t0)
    if chat:
        conv_id = [chat.cid or "", chat.rid or "", chat.rcid or ""]
    else:
        conv_id = metadata[:3] if metadata and metadata[0] else None
    return json.dumps(
        {
            "text": response.text or "",
            "images_saved_to": str(IMAGES_DIR),
            "images": saved,
            "conversation_id": conv_id,
        },
        ensure_ascii=False,
        indent=2,
    )
