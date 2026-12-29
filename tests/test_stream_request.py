"""StreamGenerate must use the current Gemini web model and request shape.

The old gemini-webapi model map points at retired gemini-3.0 model ids and sends
a sparse 73-slot payload. Google starts the stream, sends a partial frame, and
then stalls, so gemini_chat hangs. The current browser request uses
gemini-auto (or gemini-4-hydrogen), an 81-slot payload, hl=pt, the model/UUID
jspb headers, and a long enough watchdog for the first slow frame.
"""

import asyncio
import json
import os
import re
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from gemini_webapi_mcp import cookies as cookies_mod  # noqa: E402
from gemini_webapi_mcp import gemini_session as session  # noqa: E402
from gemini_webapi_mcp import image_parsers as images  # noqa: E402
from gemini_webapi_mcp import (
    models,  # noqa: E402
    stream_patch,  # noqa: E402
)
from gemini_webapi_mcp import server as S  # noqa: E402

UUID_RE = re.compile(r"^[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}$")


def _client_request(model=None):
    inner = [
        ["Responda apenas: ok", 0, None, None, None, None, 0],
        None,
        ["", "", "", None, None, None, None, None, None, ""],
        None,
        None,
        None,
        None,
        1,
    ]
    data = {"at": "token", "f.req": json.dumps([None, json.dumps(inner)])}
    params = {"_reqid": 123, "rt": "c"}
    headers = dict(models._resolve_model(model)["model_header"])
    return params, headers, data


def _patch_with_fake_session():
    captured = []

    class FakeSession:
        async def request(self, method, url, **kwargs):
            captured.append({"method": method, "url": url, "kwargs": kwargs})
            return "response"

    gemini_client = SimpleNamespace(client=FakeSession())
    stream_patch._patch_client(gemini_client)
    return gemini_client, captured


def _call_stream(gemini_client, params, headers, data):
    return asyncio.run(
        gemini_client.client.request(
            "POST",
            "https://gemini.google.com/_/BardChatUi/data/assistant.lamda.BardFrontendService/StreamGenerate",
            params=params,
            headers=headers,
            data=data,
            stream=True,
        )
    )


def _assert_model_header(raw, model_id, capacity, model_number):
    header = json.loads(raw)
    assert len(header) == 17
    assert header[0] == 1
    assert header[4] == model_id
    assert header[7] == 0
    assert header[8] == [4, 5, 6, 8]
    assert header[11] == capacity
    assert header[14] == model_number
    assert header[15] == 1
    assert UUID_RE.match(header[16])
    return header[16]


def test_default_model_resolves_to_current_gemini_auto():
    assert models.DEFAULT_MODEL == "gemini-auto"

    model = models._resolve_model(None)
    assert model["model_name"] == "gemini-auto"
    header = json.loads(model["model_header"]["x-goog-ext-525001261-jspb"])
    assert header[4] == "8c46e95b1a07cecc"
    assert header[11] == 4
    assert header[14] == 6


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("gemini-auto", "gemini-auto"),
        ("auto", "gemini-auto"),
        ("gemini-3.0-flash", "gemini-auto"),
        ("gemini-3.0-pro", "gemini-auto"),
        ("gemini-4-hydrogen", "gemini-4-hydrogen"),
        ("4-hydrogen", "gemini-4-hydrogen"),
        ("gemini-3.0-flash-thinking", "gemini-4-hydrogen"),
    ],
)
def test_model_aliases_resolve_to_registered_models(name, expected):
    assert models._resolve_model(name)["model_name"] == expected


def test_unknown_model_error_includes_received_value_and_expected_names():
    with pytest.raises(ValueError, match="gemini-9.9"):
        models._resolve_model("gemini-9.9")


def test_patched_request_upgrades_stream_generate_shape(monkeypatch):
    monkeypatch.setenv("GEMINI_LANGUAGE", "pt")
    monkeypatch.delenv("GEMINI_NO_REMAP", raising=False)
    gemini_client, captured = _patch_with_fake_session()
    params, headers, data = _client_request()

    result = _call_stream(gemini_client, params, headers, data)

    assert result == "response"
    assert len(captured) == 1
    kwargs = captured[0]["kwargs"]
    assert kwargs["params"]["hl"] == "pt"
    req_headers = kwargs["headers"]
    session_uuid = _assert_model_header(
        req_headers["x-goog-ext-525001261-jspb"],
        "8c46e95b1a07cecc",
        4,
        6,
    )
    assert UUID_RE.match(session_uuid)
    assert req_headers["x-goog-ext-73010989-jspb"] == "[0]"
    assert req_headers["x-goog-ext-73010990-jspb"] == "[0,0,0]"
    uuid_pair = json.loads(req_headers["x-goog-ext-525005358-jspb"])
    assert len(uuid_pair) == 2
    assert uuid_pair[1] == 1
    assert UUID_RE.match(uuid_pair[0])

    outer = json.loads(kwargs["data"]["f.req"])
    inner = json.loads(outer[1])
    assert len(inner) == 81
    assert inner[0][0] == "Responda apenas: ok"
    assert inner[1] == ["pt"]
    assert inner[6] == [1]
    assert inner[7] == 1
    assert inner[10] == 1
    assert inner[11] == 0
    assert inner[17] == [[0]]
    assert inner[18] == 0
    assert inner[27] == 1
    assert inner[30] == [4]
    assert inner[41] == [1]
    assert inner[53] == 0
    assert inner[59] == uuid_pair[0]
    assert inner[61] == []
    assert inner[68] == 1
    assert inner[79] == 6
    assert inner[80] == 1


def test_patched_request_preserves_image_mode_shape(monkeypatch):
    monkeypatch.setenv("GEMINI_LANGUAGE", "pt")
    monkeypatch.delenv("GEMINI_NO_REMAP", raising=False)
    monkeypatch.delenv("GEMINI_IMAGE_MODEL_ID", raising=False)
    gemini_client, captured = _patch_with_fake_session()
    params, headers, data = _client_request("gemini-3.0-flash-thinking")

    token = images._image_generation.set(images._ImageGeneration())
    try:
        _call_stream(gemini_client, params, headers, data)
    finally:
        images._image_generation.reset(token)

    kwargs = captured[0]["kwargs"]
    _assert_model_header(
        kwargs["headers"]["x-goog-ext-525001261-jspb"],
        "56fdd199312815e2",
        4,
        1,
    )
    inner = json.loads(json.loads(kwargs["data"]["f.req"])[1])
    assert len(inner) == 81
    assert inner[17] == [[1]]
    assert inner[68] == 2
    assert inner[79] == 1
    assert inner[80] == 1
    assert inner[59] == json.loads(kwargs["headers"]["x-goog-ext-525005358-jspb"])[0]


def test_patched_request_leaves_batchexecute_untouched():
    gemini_client, captured = _patch_with_fake_session()
    params = {"rpcids": "ESY5D", "rt": "c"}
    headers = {"x-test": "1"}
    data = {"at": "token", "f.req": "[]"}

    result = asyncio.run(
        gemini_client.client.request(
            "POST",
            "https://gemini.google.com/_/BardChatUi/data/batchexecute",
            params=params,
            headers=headers,
            data=data,
        )
    )

    assert result == "response"
    kwargs = captured[0]["kwargs"]
    assert kwargs["params"] == params
    assert kwargs["headers"] == headers
    assert kwargs["data"] == data


def test_new_client_uses_chrome145_and_long_watchdog(monkeypatch):
    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.init_kwargs = None

        async def init(self, **kwargs):
            self.init_kwargs = kwargs

    monkeypatch.setattr(
        cookies_mod,
        "_resolve_cookies",
        lambda: {"__Secure-1PSID": "psid", "__Secure-1PSIDTS": "ts"},
    )
    monkeypatch.setattr(cookies_mod, "_apply_cookies", lambda client, cookies: None)
    monkeypatch.setattr(session, "_GeminiClient", FakeClient)
    monkeypatch.delenv("GEMINI_ACCOUNT_INDEX", raising=False)

    client = asyncio.run(session._new_client())

    assert client.kwargs["impersonate"] == "chrome145"
    assert client.init_kwargs["watchdog_timeout"] >= 180
    assert client.init_kwargs["timeout"] == client.init_kwargs["watchdog_timeout"]


def test_new_client_reads_watchdog_timeout_env(monkeypatch):
    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.init_kwargs = None

        async def init(self, **kwargs):
            self.init_kwargs = kwargs

    monkeypatch.setattr(
        cookies_mod,
        "_resolve_cookies",
        lambda: {"__Secure-1PSID": "psid", "__Secure-1PSIDTS": "ts"},
    )
    monkeypatch.setattr(cookies_mod, "_apply_cookies", lambda client, cookies: None)
    monkeypatch.setattr(session, "_GeminiClient", FakeClient)
    monkeypatch.delenv("GEMINI_ACCOUNT_INDEX", raising=False)
    monkeypatch.setenv("GEMINI_WATCHDOG_TIMEOUT", "240")

    client = asyncio.run(session._new_client())

    assert client.init_kwargs["watchdog_timeout"] == 240
    assert client.init_kwargs["timeout"] == 240


def test_new_client_disables_cookie_rotation(monkeypatch):
    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.init_kwargs = None

        async def init(self, **kwargs):
            self.init_kwargs = kwargs

    monkeypatch.setattr(
        cookies_mod,
        "_resolve_cookies",
        lambda: {"__Secure-1PSID": "psid", "__Secure-1PSIDTS": "ts"},
    )
    monkeypatch.setattr(cookies_mod, "_apply_cookies", lambda client, cookies: None)
    monkeypatch.setattr(session, "_GeminiClient", FakeClient)
    monkeypatch.delenv("GEMINI_ACCOUNT_INDEX", raising=False)

    client = asyncio.run(session._new_client())

    assert client.init_kwargs["auto_refresh"] is False


def test_reconnected_client_patches_each_http_session(monkeypatch):
    impersonations = []

    async def init(client):
        if not client._running:
            impersonations.append(client.kwargs.pop("impersonate"))
            client.client = SimpleNamespace(request=lambda *args: None)
            client._running = True

    monkeypatch.setattr(session.GeminiClient, "init", init)

    async def exercise():
        client = session._GeminiClient(impersonate="chrome145")
        await client.init()
        first_request = client.client.request
        assert client.client._gemini_mcp_patched
        await client.init()
        assert client.client.request is first_request
        client._running = False
        await client.init()
        assert client.client.request is not first_request
        assert client.client._gemini_mcp_patched

    asyncio.run(exercise())
    assert impersonations == ["chrome145", "chrome145"]


def test_pending_image_does_not_change_parallel_chat_request():
    client, captured = _patch_with_fake_session()
    url = "https://gemini.google.com/_/BardChatUi/data/assistant.lamda.BardFrontendService/StreamGenerate"

    async def send_request():
        params, headers, data = _client_request()
        await client.client.request("POST", url, params=params, headers=headers, data=data)

    async def exercise():
        generating = asyncio.Event()
        chat_done = asyncio.Event()

        async def image_request():
            token = images._image_generation.set(images._ImageGeneration())
            try:
                generating.set()
                await chat_done.wait()
                await send_request()
            finally:
                images._image_generation.reset(token)

        image = asyncio.create_task(image_request())
        await generating.wait()
        await send_request()
        chat_done.set()
        await image

    asyncio.run(exercise())
    bodies = [json.loads(request["kwargs"]["data"]["f.req"]) for request in captured]
    modes = [json.loads(body[1])[68] for body in bodies]
    assert modes == [1, 2]


def test_gemini_chat_drops_client_after_curl_timeout(monkeypatch):
    stale = SimpleNamespace(
        close=AsyncMock(),
        generate_content=AsyncMock(
            side_effect=TimeoutError(
                "Failed to perform, curl: (28) Operation too slow. "
                "Less than 1 bytes/sec transferred the last 300 seconds."
            )
        ),
    )
    monkeypatch.setattr(S, "_new_client", AsyncMock(return_value=stale))
    monkeypatch.setattr(S, "_resolve_model", lambda model=None: {"model_name": "gemini-auto"})

    async def exercise():
        async with S.app_lifespan(None) as state:
            ctx = SimpleNamespace(request_context=SimpleNamespace(lifespan_context=state))
            raw = await S.gemini_chat("ok", ctx)
            assert "tempo limite" in raw.lower()
            assert state["gemini_client"] is None
            assert not state["chat_sessions"]
            stale.close.assert_awaited_once()

    asyncio.run(exercise())


def test_failed_reset_preserves_client_and_chat_sessions(monkeypatch):
    original = SimpleNamespace(close=AsyncMock())
    replacement = SimpleNamespace(close=AsyncMock())
    create = AsyncMock(side_effect=[original, RuntimeError("test login failure"), replacement])
    monkeypatch.setattr(S, "_new_client", create)

    async def exercise():
        async with S.app_lifespan(None) as state:
            create.assert_not_awaited()
            ctx = SimpleNamespace(request_context=SimpleNamespace(lifespan_context=state))
            clients = await asyncio.gather(S._get_client(ctx), S._get_client(ctx))
            assert clients == [original, original]
            create.assert_awaited_once()
            session = object()
            state["chat_sessions"]["test"] = session

            assert "test login failure" in await S.gemini_reset(ctx)
            assert await S._get_client(ctx) is original
            assert state["chat_sessions"]["test"] is session
            original.close.assert_not_awaited()

            assert "fresh cookies" in await S.gemini_reset(ctx)
            assert await S._get_client(ctx) is replacement
            assert not state["chat_sessions"]
            original.close.assert_awaited_once()
        replacement.close.assert_awaited_once()

    asyncio.run(exercise())
