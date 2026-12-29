"""Gemini web model ids, aliases and x-goog-ext-525001261-jspb headers."""

from __future__ import annotations

import json

DEFAULT_MODEL = "gemini-auto"
DEFAULT_IMAGE_MODEL = "gemini-4-hydrogen"

_GEMINI_MODELS = {
    "gemini-auto": {"model_id": "8c46e95b1a07cecc", "capacity": 4, "model_number": 6},
    "gemini-4-hydrogen": {"model_id": "56fdd199312815e2", "capacity": 4, "model_number": 1},
}

_MODEL_ALIASES = {
    "gemini-auto": "gemini-auto",
    "auto": "gemini-auto",
    "gemini-3.0-flash": "gemini-auto",
    "gemini-3.0-pro": "gemini-auto",
    "gemini-4-hydrogen": "gemini-4-hydrogen",
    "4-hydrogen": "gemini-4-hydrogen",
    "4 hydrogen": "gemini-4-hydrogen",
    "gemini-ajuda-no-dia-a-dia": "gemini-4-hydrogen",
    "56fdd199312815e2": "gemini-4-hydrogen",
    "gemini-3.0-flash-thinking": "gemini-4-hydrogen",
}

_MODEL_CAPABILITIES = [4, 5, 6, 8]


def _model_header_json(
    model_id: str, capacity: int, model_number: int, session_id: str | None = None
) -> str:
    payload = [
        1,
        None,
        None,
        None,
        model_id,
        None,
        None,
        0,
        list(_MODEL_CAPABILITIES),
        None,
        None,
        capacity,
        None,
        None,
        model_number,
    ]
    if session_id is not None:
        payload.extend([1, session_id])
    return json.dumps(payload, separators=(",", ":"))


def _resolve_model(model: str | None = None) -> dict:
    requested = (model or DEFAULT_MODEL).strip().lower()
    canonical = _MODEL_ALIASES.get(requested)
    if canonical is None:
        available = ", ".join(sorted(_GEMINI_MODELS))
        raise ValueError(f"Unknown model name: {model!r}. Available models: {available}")
    spec = _GEMINI_MODELS[canonical]
    return {
        "model_name": canonical,
        "model_header": {
            "x-goog-ext-525001261-jspb": _model_header_json(
                spec["model_id"], spec["capacity"], spec["model_number"]
            ),
        },
    }


def _model_spec_from_headers(headers: dict) -> tuple[str, int, int]:
    raw = headers.get("x-goog-ext-525001261-jspb")
    if isinstance(raw, str):
        try:
            header = json.loads(raw)
            if (
                isinstance(header, list)
                and len(header) >= 15
                and isinstance(header[4], str)
                and isinstance(header[11], int)
                and isinstance(header[14], int)
            ):
                return header[4], header[11], header[14]
        except (TypeError, ValueError, IndexError):
            pass
    spec = _GEMINI_MODELS["gemini-auto"]
    return spec["model_id"], spec["capacity"], spec["model_number"]
