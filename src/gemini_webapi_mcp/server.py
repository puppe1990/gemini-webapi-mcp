"""MCP server for Google Gemini via browser cookies (stdio)."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from mcp.server.fastmcp import Context, FastMCP

from gemini_webapi_mcp.gemini_session import _is_stale_transport, _new_client
from gemini_webapi_mcp.image_generate import run_image_generation
from gemini_webapi_mcp.models import DEFAULT_IMAGE_MODEL, _resolve_model
from gemini_webapi_mcp.quota import QuotaRpcError, fetch_quota
from gemini_webapi_mcp.settings import TEXT_TIMEOUT

logger = logging.getLogger("gemini_mcp")
logger.addHandler(logging.StreamHandler(sys.stderr))
logger.setLevel(logging.INFO)


@asynccontextmanager
async def app_lifespan(server):
    state = {"gemini_client": None, "client_lock": asyncio.Lock(), "chat_sessions": {}}
    try:
        yield state
    finally:
        if state["gemini_client"] is not None:
            await state["gemini_client"].close()


mcp = FastMCP("gemini-webapi-mcp", lifespan=app_lifespan)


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


async def _await_text(ctx: Context, generation):
    try:
        return await asyncio.wait_for(generation, timeout=TEXT_TIMEOUT)
    except Exception as exc:
        if _is_stale_transport(exc):
            await _invalidate_client(ctx)
        raise


def _get_sessions(ctx: Context) -> dict:
    return ctx.request_context.lifespan_context["chat_sessions"]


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
async def gemini_start_chat(ctx: Context, model: str | None = None) -> str:
    """Start a new multi-turn chat session with Gemini.

    Pass the returned session_id to gemini_chat.

    Example: gemini_start_chat() → {"session_id": "a1b2c3d4", ...}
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

    Example: gemini_chat(prompt="Explain quantum computing")
    """
    try:
        if session_id:
            chat = _get_sessions(ctx).get(session_id)
            if not chat:
                return (
                    f"Error: Session '{session_id}' not found. "
                    "Start a new one with gemini_start_chat."
                )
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
    """Generate or edit images with Gemini. Saved under ~/Pictures/gemini/.

    Example: gemini_generate_image(prompt="A red apple, 16:9")
    """
    try:
        resolved_model = _resolve_model(model or DEFAULT_IMAGE_MODEL)
        client = await _get_client(ctx)
        return await run_image_generation(client, prompt, resolved_model, files, conversation_id)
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
    """Upload a file to Gemini and ask a question about it.

    Example: gemini_upload_file(file_path="/tmp/doc.pdf", prompt="Summarize")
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
    """Analyze a URL — YouTube videos, webpages, articles.

    Example: gemini_analyze_url(url="https://youtube.com/watch?v=...", prompt="Summarize")
    """
    try:
        resolved_model = _resolve_model(model)
        client = await _get_client(ctx)
        response = await _await_text(
            ctx,
            client.generate_content(f"{prompt}\n\n{url}", model=resolved_model),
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
    """Read the signed-in Gemini web usage meter (5h window + weekly bar).

    Example: gemini_usage() → {"percent_used": 16, "limit": 1200, "weekly": {...}}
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
    """Re-initialise the Gemini client (refresh cookies, clear chat sessions).

    Example: gemini_reset()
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
