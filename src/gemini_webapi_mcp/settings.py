"""Env-backed timeouts and the generated-image directory."""

from __future__ import annotations

import os
from pathlib import Path

IMAGES_DIR = Path.home() / "Pictures" / "gemini"
GEN_TIMEOUT = float(os.environ.get("GEMINI_GEN_TIMEOUT", "600"))
TEXT_TIMEOUT = float(os.environ.get("GEMINI_TEXT_TIMEOUT", "180"))
DOWNLOAD_TIMEOUT = float(os.environ.get("GEMINI_DOWNLOAD_TIMEOUT", "60"))
