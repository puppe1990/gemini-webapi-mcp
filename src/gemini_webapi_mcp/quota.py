"""Gemini web usage meters (batchexecute qpEbW + jSf9Qc).

qpEbW CheckGeminiQuota is the short (~5h) compute meter. jSf9Qc
UsagePageSurface (source-path=/usage) overlays the official weekly bar;
when that hop fails, weekly stays null and the 5h snapshot still returns.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from typing import Any

from gemini_webapi.constants import Endpoint
from gemini_webapi.utils import extract_json_from_response

RPC_QUOTA = "qpEbW"
RPC_USAGE = "jSf9Qc"
QUOTA_ARGS_COMPUTE = "[[[1,2]]]"
USAGE_ARGS = "[]"
USAGE_KIND_WEEKLY = 2
SHORT_WINDOW_MAX_S = 6 * 3600
_RPC_STATUS = {
    1: "cancelada",
    4: "tempo esgotado",
    7: "permissão recusada",
    8: "recurso esgotado",
    13: "erro interno",
    14: "indisponível",
    16: "não autenticada",
}


class QuotaRpcError(ValueError):
    def __init__(self, code: int):
        self.code = code
        label = _RPC_STATUS.get(code, "falha")
        super().__init__(
            f"CheckGeminiQuota recusou a sessão ({label}, código {code}). "
            "Logue em gemini.google.com no Brave e chame gemini_reset."
        )


def _quota_rpc_error(payload: list) -> QuotaRpcError:
    code = payload[0] if isinstance(payload[0], int) else 2
    return QuotaRpcError(code)


def parse_quota_row(row: Any, *, now: int | None = None) -> dict:
    if not isinstance(row, list) or len(row) < 6:
        raise ValueError(
            f"CheckGeminiQuota row is malformed: received {row!r}, "
            "expected [ctx, unit, percent, [epoch_sec, nanos], remaining, limit]"
        )
    _ctx, _unit, percent, reset, first, second = row[:6]
    epoch = _reset_epoch(reset, row)
    limit, remaining = _limit_remaining(first, second, row)
    clock = int(now if now is not None else datetime.now(UTC).timestamp())
    window = "short" if epoch - clock <= SHORT_WINDOW_MAX_S else "weekly"
    return {
        "percent_used": percent,
        "used": limit - remaining,
        "remaining": remaining,
        "limit": limit,
        "resets_at_unix": epoch,
        "resets_at": datetime.fromtimestamp(epoch, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window": window,
    }


def _reset_epoch(reset: Any, row: Any) -> int:
    if not isinstance(reset, list) or not reset or not isinstance(reset[0], (int, float)):
        raise ValueError(
            f"CheckGeminiQuota reset is malformed: received {reset!r} in row {row!r}, "
            "expected [epoch_sec, nanos]"
        )
    return int(reset[0])


def _limit_remaining(first: Any, second: Any, row: Any) -> tuple[int, int]:
    if not isinstance(first, (int, float)) or not isinstance(second, (int, float)):
        raise ValueError(
            f"CheckGeminiQuota remaining/limit are malformed: received {first!r} and "
            f"{second!r} in row {row!r}, expected two numbers"
        )
    if first >= second:
        return int(first), int(second)
    return int(second), int(first)


def parse_usage_page_row(row: Any, *, now: int | None = None) -> dict:
    remaining, pct, kind, reset, limit = _usage_fields(row)
    epoch = _usage_reset_epoch(reset, row)
    remaining_i, limit_i = int(remaining), int(limit)
    _ = now
    return {
        "percent_used": _ratio_percent(pct),
        "used": limit_i - remaining_i,
        "remaining": remaining_i,
        "limit": limit_i,
        "resets_at_unix": epoch,
        "resets_at": datetime.fromtimestamp(epoch, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window": "weekly" if kind == USAGE_KIND_WEEKLY else "short",
    }


def _usage_fields(row: Any) -> tuple[Any, Any, Any, Any, Any]:
    if not isinstance(row, list) or len(row) < 7:
        raise ValueError(
            f"UsagePageSurface row is malformed: received {row!r}, "
            "expected [remaining, pct, kind, [[epoch_sec, nanos]], extra, extra, limit]"
        )
    remaining, pct, kind, reset, _extra, _extra2, limit = row[:7]
    if not isinstance(remaining, (int, float)) or not isinstance(limit, (int, float)):
        raise ValueError(
            f"UsagePageSurface remaining/limit are malformed: received {remaining!r} and "
            f"{limit!r} in row {row!r}, expected two numbers"
        )
    if not isinstance(pct, (int, float)):
        raise ValueError(
            f"UsagePageSurface percent is malformed: received {pct!r} in row {row!r}, "
            "expected a number"
        )
    return remaining, pct, kind, reset, limit


def _usage_reset_epoch(reset: Any, row: Any) -> int:
    inner = reset[0] if isinstance(reset, list) and reset else None
    if isinstance(inner, list) and inner and isinstance(inner[0], (int, float)):
        return int(inner[0])
    if isinstance(reset, list) and reset and isinstance(reset[0], (int, float)):
        return int(reset[0])
    raise ValueError(
        f"UsagePageSurface reset is malformed: received {reset!r} in row {row!r}, "
        "expected [[epoch_sec, nanos]]"
    )


def _ratio_percent(pct: float) -> int:
    ratio = float(pct)
    if ratio <= 1:
        return int(round(ratio * 100))
    return int(round(ratio))


def parse_quota_response(text: str, *, now: int | None = None) -> dict:
    frames = extract_json_from_response(text)
    payload = _rpc_payload(frames, RPC_QUOTA, "CheckGeminiQuota")
    return _snapshot(payload, now=now)


def parse_usage_page_response(text: str, *, now: int | None = None) -> dict | None:
    frames = extract_json_from_response(text)
    payload = _rpc_payload(frames, RPC_USAGE, "UsagePageSurface")
    return _usage_weekly(payload, now=now)


def _rpc_payload(frames: list, rpcid: str, label: str) -> Any:
    for part in frames:
        if not isinstance(part, list) or len(part) < 3:
            continue
        if part[0] != "wrb.fr" or part[1] != rpcid:
            continue
        if len(part) > 5 and isinstance(part[5], list) and part[5]:
            raise _quota_rpc_error(part[5])
        inner = part[2]
        if isinstance(inner, str):
            inner = json.loads(inner)
        return inner
    raise ValueError(f"{label} wrb.fr missing: received {frames!r}")


def _usage_weekly(payload: Any, *, now: int | None = None) -> dict | None:
    if not isinstance(payload, list) or len(payload) < 2 or not isinstance(payload[1], list):
        raise ValueError(
            f"UsagePageSurface payload is malformed: received {payload!r}, "
            "expected [flag, [row, ...], extra]"
        )
    for row in payload[1]:
        if isinstance(row, list) and len(row) > 2 and row[2] == USAGE_KIND_WEEKLY:
            return parse_usage_page_row(row, now=now)
    return None


def _snapshot(payload: Any, *, now: int | None = None) -> dict:
    if not isinstance(payload, list) or not payload or not isinstance(payload[0], list):
        raise ValueError(
            f"CheckGeminiQuota payload is malformed: received {payload!r}, "
            "expected [[row, ...], extra]"
        )
    rows = payload[0]
    if not rows:
        raise ValueError(f"CheckGeminiQuota returned no rows: received {rows!r}")
    parsed = [parse_quota_row(row, now=now) for row in rows]
    short = next((item for item in parsed if item["window"] == "short"), None)
    weekly = next((item for item in parsed if item["window"] == "weekly"), None)
    current = dict(short or parsed[0])
    current["weekly"] = weekly
    return current


async def _post_rpc(
    client,
    *,
    rpcid: str,
    args: str,
    source_path: str | None,
    label: str,
) -> str:
    outer = json.dumps([[[rpcid, args, None, "generic"]]], separators=(",", ":"))
    params = {
        "rpcids": rpcid,
        "_reqid": client._reqid,
        "rt": "c",
        "source-path": source_path or Endpoint.get_source_path(client.account_index),
        "hl": os.environ.get("GEMINI_LANGUAGE", "en"),
    }
    client._reqid += 100000
    if client.build_label:
        params["bl"] = client.build_label
    if client.session_id:
        params["f.sid"] = client.session_id
    resp = await client.client.post(
        Endpoint.get_batch_exec_url(client.account_index),
        params=params,
        data={"at": client.access_token, "f.req": outer},
        timeout=30,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"{label} HTTP {resp.status_code}")
    return resp.text


async def fetch_quota(client, *, now: int | None = None) -> dict:
    text = await _post_rpc(
        client,
        rpcid=RPC_QUOTA,
        args=QUOTA_ARGS_COMPUTE,
        source_path=None,
        label="CheckGeminiQuota",
    )
    snapshot = parse_quota_response(text, now=now)
    try:
        usage_text = await _post_rpc(
            client,
            rpcid=RPC_USAGE,
            args=USAGE_ARGS,
            source_path="/usage",
            label="UsagePageSurface",
        )
        weekly = parse_usage_page_response(usage_text, now=now)
        if weekly:
            snapshot["weekly"] = weekly
    except Exception:
        return snapshot
    return snapshot


_SECRET_MARKERS = (
    "SID=",
    "HSID=",
    "SAPISID=",
    "OSID=",
    "__Secure-1PSID",
    "PSIDTS",
    "Cookie:",
    "access_token",
    "SECRET_AT",
)


async def collect_quota(*, new_client=None, now: int | None = None) -> dict:
    """Fetch the signed-in quota, retrying RPC 7 once with a fresh client."""
    if new_client is None:
        from gemini_webapi_mcp.gemini_session import _new_client as new_client

    client = await new_client()
    try:
        try:
            return await fetch_quota(client, now=now)
        except QuotaRpcError as exc:
            if exc.code != 7:
                raise
            await client.close()
            client = await new_client()
            return await fetch_quota(client, now=now)
    finally:
        await client.close()


def _cli_error(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    if any(marker.lower() in text.lower() for marker in _SECRET_MARKERS):
        return "CheckGeminiQuota falhou. Logue em gemini.google.com no Brave."
    return f"CheckGeminiQuota falhou: {exc}"


def _run() -> int:
    try:
        snapshot = asyncio.run(collect_quota())
    except Exception as exc:
        print(_cli_error(exc), file=sys.stderr)
        return 1
    json.dump(snapshot, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


def main() -> None:
    raise SystemExit(_run())


if __name__ == "__main__":
    main()
