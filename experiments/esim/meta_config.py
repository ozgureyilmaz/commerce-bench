"""Meta-only provider settings. Never load unrelated entries from the fallback file."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
BASE = "https://api.meta.ai/v1"


@dataclass(frozen=True)
class Settings:
    model: str
    base_url: str
    effort: str
    api_key: str = field(repr=False)


def load_settings(path: Path = ROOT / ".env") -> Settings:
    values = dotenv_values(path, interpolate=False)

    def setting(name, default=""):
        return (os.environ.get(name) or values.get(name) or default).strip()

    if setting("ESIM_PROVIDER", "meta") != "meta":
        raise ValueError("Expected ESIM_PROVIDER=meta")
    base = setting("MODEL_API_BASE_URL", BASE).rstrip("/")
    if base != BASE:
        raise ValueError("Only the official Meta Model API origin is supported")
    model = setting("ESIM_MODEL", "muse-spark-1.3")
    if not re.fullmatch(r"muse-(spark|ember|wonder)-[0-9]+[.][0-9]+", model):
        raise ValueError("Set ESIM_MODEL to a standard Muse model ID")
    effort = setting("MUSE_REASONING_EFFORT", "low")
    if effort not in {"minimal", "low", "medium", "high"}:
        raise ValueError("Unsupported Muse reasoning effort")
    key = setting("MODEL_API_KEY")
    source = setting("MODEL_API_KEY_FILE")
    if not key and source:
        key = (dotenv_values(path.parent / Path(source).expanduser(), interpolate=False).get("MODEL_API_KEY") or "").strip()
    if not key or any(c.isspace() for c in key):
        raise ValueError("Missing or invalid MODEL_API_KEY")
    return Settings(model, base, effort, key)
