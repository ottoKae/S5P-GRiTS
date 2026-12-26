"""Non-interactive Earth Engine initialization."""

from __future__ import annotations

import json
import os
from pathlib import Path


def _credential_project() -> str | None:
    path = Path.home() / ".config" / "earthengine" / "credentials"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = payload.get("project")
    return str(value) if value else None


def resolve_project(explicit: str | None = None) -> str | None:
    return (
        explicit
        or os.getenv("S5P_GRITS_PROJECT")
        or os.getenv("GOOGLE_CLOUD_PROJECT")
        or _credential_project()
    )


def initialize_ee(project: str | None = None):
    import ee

    resolved = resolve_project(project)
    try:
        if resolved:
            ee.Initialize(project=resolved)
        else:
            ee.Initialize()
    except Exception as exc:
        raise RuntimeError(
            "Earth Engine initialization failed. Authenticate separately with "
            "`earthengine authenticate`, then pass --project or set "
            "S5P_GRITS_PROJECT. Downloads never start an interactive login."
        ) from exc
    return ee, resolved
