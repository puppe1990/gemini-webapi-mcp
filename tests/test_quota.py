"""CheckGeminiQuota (rpcid qpEbW) is the v1 usage hop.

Live Plus (2026-12-17) returned one 5h row:
  [[null, 2], 2, 16, [1797519118, 845462000], 1200, 1001]
percent 16 matches the /usage "Uso atual 17%" bar after rounding
(199/1200). r[4]/r[5] are limit/remaining; when r[4] >= r[5] they are
swapped relative to Gemini-Usage-Meter comments. Weekly 1% is not in
this RPC — v1 reports weekly as null.
"""

import asyncio
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from gemini_webapi_mcp import quota as Q  # noqa: E402

LIVE_ROW = [[None, 2], 2, 16, [1797519118, 845462000], 1200, 1001]
LIVE_PAYLOAD = [[LIVE_ROW], ""]
LIVE_BODY = (
    ")]}'\n\n"
    '[["wrb.fr","qpEbW","[[[[null,2],2,16,[1797519118,845462000],1200,1001]],\\"\\"]"'
    ',null,null,null,"generic"]]'
)
NOW = 1797500000  # ~5.3h before the live reset


def test_parse_quota_row_treats_larger_field_as_limit():
    parsed = Q.parse_quota_row(LIVE_ROW, now=NOW)
    assert parsed["percent_used"] == 16
    assert parsed["limit"] == 1200
    assert parsed["remaining"] == 1001
    assert parsed["used"] == 199
    assert parsed["resets_at_unix"] == 1797519118
    assert parsed["resets_at"] == "2026-12-17T14:51:58Z"
    assert parsed["window"] == "short"


def test_parse_quota_row_keeps_order_when_remaining_is_smaller():
    row = [[None, 2], 2, 100, [NOW + 100, 0], 0, 1200]
    parsed = Q.parse_quota_row(row, now=NOW)
    assert parsed["remaining"] == 0
    assert parsed["limit"] == 1200
    assert parsed["used"] == 1200
    assert parsed["percent_used"] == 100


def test_parse_quota_row_classifies_reset_beyond_six_hours_as_weekly():
    row = [[None, 2], 2, 1, [NOW + 7 * 24 * 3600, 0], 10, 1000]
    parsed = Q.parse_quota_row(row, now=NOW)
    assert parsed["window"] == "weekly"
    assert parsed["percent_used"] == 1


def test_parse_quota_row_error_includes_received_value():
    with pytest.raises(ValueError, match=r"received 'nope'"):
        Q.parse_quota_row("nope", now=NOW)


def test_parse_quota_response_reads_live_plus_envelope():
    snapshot = Q.parse_quota_response(LIVE_BODY, now=NOW)
    assert snapshot["percent_used"] == 16
    assert snapshot["limit"] == 1200
    assert snapshot["remaining"] == 1001
    assert snapshot["window"] == "short"
    assert snapshot["weekly"] is None


def test_parse_quota_response_fills_weekly_when_a_long_row_is_present():
    weekly = [[None, 2], 2, 1, [NOW + 7 * 24 * 3600, 0], 10, 1000]
    inner = json.dumps([[LIVE_ROW, weekly], ""], separators=(",", ":"))
    body = ")]}'\n\n" + json.dumps(
        [["wrb.fr", "qpEbW", inner, None, None, None, "generic"]],
        separators=(",", ":"),
    )
    snapshot = Q.parse_quota_response(body, now=NOW)
    assert snapshot["window"] == "short"
    assert snapshot["percent_used"] == 16
    assert snapshot["weekly"]["percent_used"] == 1
    assert snapshot["weekly"]["window"] == "weekly"


def test_parse_quota_response_maps_permission_denied():
    body = ")]}'\n\n" + json.dumps(
        [["wrb.fr", "qpEbW", None, None, None, [7]]],
        separators=(",", ":"),
    )
    with pytest.raises(Q.QuotaRpcError, match=r"permissão recusada") as caught:
        Q.parse_quota_response(body)
    assert caught.value.code == 7
    assert "gemini_reset" in str(caught.value)


def test_parse_quota_response_error_includes_received_value_when_empty():
    inner = json.dumps([[], ""], separators=(",", ":"))
    body = ")]}'\n\n" + json.dumps(
        [["wrb.fr", "qpEbW", inner, None, None, None, "generic"]],
        separators=(",", ":"),
    )
    with pytest.raises(ValueError, match=r"received \[\]"):
        Q.parse_quota_response(body, now=NOW)


class _FakeResp:
    def __init__(self, status_code, text):
        self.status_code = status_code
        self.text = text


def _fake_client(resp, *, access_token="token"):
    http = SimpleNamespace(post=AsyncMock(return_value=resp), calls=None)
    client = SimpleNamespace(
        _reqid=1,
        build_label="boq_gemini-web-uiserver_20261216.15_p0",
        session_id="8725088628323841235",
        access_token=access_token,
        account_index=0,
        client=http,
    )
    return client, http


def test_fetch_quota_posts_compute_qpEbW(monkeypatch):
    monkeypatch.setenv("GEMINI_LANGUAGE", "pt")
    client, http = _fake_client(_FakeResp(200, LIVE_BODY))

    snapshot = asyncio.run(Q.fetch_quota(client, now=NOW))

    assert snapshot["percent_used"] == 16
    assert snapshot["weekly"] is None
    http.post.assert_awaited_once()
    args, kwargs = http.post.await_args
    assert args[0].endswith("/_/BardChatUi/data/batchexecute")
    assert kwargs["params"]["rpcids"] == "qpEbW"
    assert kwargs["params"]["hl"] == "pt"
    assert kwargs["params"]["bl"] == "boq_gemini-web-uiserver_20261216.15_p0"
    assert kwargs["params"]["f.sid"] == "8725088628323841235"
    assert kwargs["params"]["source-path"] == "/app"
    assert kwargs["data"]["f.req"] == '[[["qpEbW","[[[1,2]]]",null,"generic"]]]'
    assert client._reqid == 100001


def test_fetch_quota_http_error_includes_status_and_omits_access_token():
    client, http = _fake_client(_FakeResp(400, "nope"), access_token="SECRET_AT")

    with pytest.raises(RuntimeError, match=r"HTTP 400") as caught:
        asyncio.run(Q.fetch_quota(client, now=NOW))

    assert "SECRET_AT" not in str(caught.value)
    assert "at=" not in str(caught.value)
    http.post.assert_awaited_once()


def test_gemini_usage_retries_once_after_permission_denied(monkeypatch):
    from gemini_webapi_mcp import server as S

    snapshot = {
        "percent_used": 6,
        "used": 1,
        "remaining": 14,
        "limit": 15,
        "resets_at": "2026-12-29T11:51:58Z",
        "resets_at_unix": 1798545118,
        "window": "short",
        "weekly": None,
    }
    stale = SimpleNamespace(close=AsyncMock())
    fresh = SimpleNamespace(close=AsyncMock())
    monkeypatch.setattr(S, "_new_client", AsyncMock(side_effect=[stale, fresh]))
    monkeypatch.setattr(
        S,
        "fetch_quota",
        AsyncMock(side_effect=[Q.QuotaRpcError(7), snapshot]),
    )

    async def exercise():
        async with S.app_lifespan(None) as state:
            ctx = SimpleNamespace(request_context=SimpleNamespace(lifespan_context=state))
            raw = await S.gemini_usage(ctx)
            body = json.loads(raw)
            assert body["limit"] == 15
            assert body["remaining"] == 14
            assert state["gemini_client"] is fresh
            stale.close.assert_awaited_once()

    asyncio.run(exercise())


def test_gemini_usage_returns_quota_json(monkeypatch):
    from gemini_webapi_mcp import server as S

    snapshot = {
        "percent_used": 16,
        "used": 199,
        "remaining": 1001,
        "limit": 1200,
        "resets_at": "2026-12-17T14:51:58Z",
        "resets_at_unix": 1797519118,
        "window": "short",
        "weekly": None,
    }
    client = object()
    monkeypatch.setattr(S, "_get_client", AsyncMock(return_value=client))
    fetch = AsyncMock(return_value=snapshot)
    monkeypatch.setattr(S, "fetch_quota", fetch)

    raw = asyncio.run(S.gemini_usage(SimpleNamespace()))
    body = json.loads(raw)
    assert body["percent_used"] == 16
    assert body["limit"] == 1200
    assert body["remaining"] == 1001
    assert body["used"] == 199
    assert body["weekly"] is None
    fetch.assert_awaited_once_with(client)


def test_gemini_usage_error_omits_access_token(monkeypatch):
    from gemini_webapi_mcp import server as S

    client = SimpleNamespace(access_token="SECRET_AT")
    monkeypatch.setattr(S, "_get_client", AsyncMock(return_value=client))
    monkeypatch.setattr(
        S,
        "fetch_quota",
        AsyncMock(side_effect=RuntimeError("CheckGeminiQuota HTTP 400")),
    )

    raw = asyncio.run(S.gemini_usage(SimpleNamespace()))
    assert raw.startswith("Error:")
    assert "HTTP 400" in raw
    assert "SECRET_AT" not in raw
    assert "at=" not in raw


SNAPSHOT = {
    "percent_used": 16,
    "used": 199,
    "remaining": 1001,
    "limit": 1200,
    "resets_at": "2026-12-17T14:51:58Z",
    "resets_at_unix": 1797519118,
    "window": "short",
    "weekly": None,
}


def test_collect_quota_retries_once_after_permission_denied(monkeypatch):
    stale = SimpleNamespace(close=AsyncMock())
    fresh = SimpleNamespace(close=AsyncMock())
    factory = AsyncMock(side_effect=[stale, fresh])
    monkeypatch.setattr(Q, "fetch_quota", AsyncMock(side_effect=[Q.QuotaRpcError(7), SNAPSHOT]))

    body = asyncio.run(Q.collect_quota(new_client=factory))

    assert body["limit"] == 1200
    assert body["percent_used"] == 16
    assert factory.await_count == 2
    stale.close.assert_awaited()
    fresh.close.assert_awaited()


def test_quota_cli_prints_snapshot_json(monkeypatch, capsys):
    monkeypatch.setattr(Q, "collect_quota", AsyncMock(return_value=SNAPSHOT))

    assert Q._run() == 0
    captured = capsys.readouterr()
    body = json.loads(captured.out)
    assert body["percent_used"] == 16
    assert body["limit"] == 1200
    assert body["remaining"] == 1001
    assert "SID" not in captured.err


def test_quota_cli_error_omits_cookie_secrets(monkeypatch, capsys):
    monkeypatch.setattr(
        Q,
        "collect_quota",
        AsyncMock(side_effect=RuntimeError("Cookie: SID=secret-sid; SAPISID=nope")),
    )

    assert Q._run() == 1
    err = capsys.readouterr().err
    assert "secret-sid" not in err
    assert "SAPISID" not in err
    assert "SID=" not in err
    assert "gemini.google.com" in err
