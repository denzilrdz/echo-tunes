"""Build hook: a wheel or sdist must contain the built web app.

The web app (web/) is built by `npm run build` into src/echo_tunes/web/dist, which git ignores.
Without this check, `uv build` on a checkout that skipped that step would ship a server whose
dashboard pages are missing. Editable installs (`uv sync` while developing) are let through.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

BUILT = Path("src/echo_tunes/web/dist/index.html")


class WebAppBuilt(BuildHookInterface):  # type: ignore[type-arg]
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        if version == "editable":
            return
        if not (Path(self.root) / BUILT).is_file():
            raise RuntimeError(
                f"{BUILT} is missing: build the web app first: (cd web && npm ci && npm run build)"
            )
