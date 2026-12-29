"""Gemini web CheckGeminiQuota (batchexecute rpcid qpEbW).

v1 reads the short (~5h) compute meter. The official /usage weekly bar is a
separate UsagePageSurface hop and is reported as weekly=null when absent.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Optional

from gemini_webapi.constants import Endpoint
from gemini_webapi.utils import extract_json_from_response

RPC_QUOTA = "qpEbW"
QUOTA_ARGS_COMPUTE = "[[[1,2]]]"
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


def parse_quota_row(row: Any, *, now: Optional[int] = None) -> dict:
    if not isinstance(row, list) or len(row) < 6:
        raise ValueError(
            f"CheckGeminiQuota row is malformed: received {row!r}, "
            "expected [ctx, unit, percent, [epoch_sec, nanos], remaining, limit]"
        )
    _ctx, _unit, percent, reset, first, second = row[:6]
    epoch = _reset_epoch(reset, row)
    limit, remaining = _limit_remaining(first, second, row)
    clock = int(now if now is not None else datetime.now(timezone.utc).timestamp())
    window = "short" if epoch - clock <= SHORT_WINDOW_MAX_S else "weekly"
    return {
        "percent_used": percent,
        "used": limit - remaining,
        "remaining": remaining,
        "limit": limit,
        "resets_at_unix": epoch,
        "resets_at": datetime.fromtimestamp(epoch, tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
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


def parse_quota_response(text: str, *, now: Optional[int] = None) -> dict:
    frames = extract_json_from_response(text)
    payload = _quota_payload(frames)
    return _snapshot(payload, now=now)


def _quota_payload(frames: list) -> Any:
    for part in frames:
        if not isinstance(part, list) or len(part) < 3:
            continue
        if part[0] != "wrb.fr" or part[1] != RPC_QUOTA:
            continue
        if len(part) > 5 and isinstance(part[5], list) and part[5]:
            raise _quota_rpc_error(part[5])
        inner = part[2]
        if isinstance(inner, str):
            inner = json.loads(inner)
        return inner
    raise ValueError(f"CheckGeminiQuota wrb.fr missing: received {frames!r}")


def _snapshot(payload: Any, *, now: Optional[int] = None) -> dict:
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


async def fetch_quota(client, *, now: Optional[int] = None) -> dict:
    outer = json.dumps(
        [[[RPC_QUOTA, QUOTA_ARGS_COMPUTE, None, "generic"]]],
        separators=(",", ":"),
    )
    params = {
        "rpcids": RPC_QUOTA,
        "_reqid": client._reqid,
        "rt": "c",
        "source-path": Endpoint.get_source_path(client.account_index),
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
        raise RuntimeError(f"CheckGeminiQuota HTTP {resp.status_code}")
    return parse_quota_response(resp.text, now=now)
