"""Build hook: a wheel or sdist must contain the built web app.

The web app (web/) is built by `npm run build` into src/echo_tunes/web/dist, which git ignores.
Without this check, `uv build` on a checkout that skipped that step would ship a server whose
dashboard pages are missing. Editable installs (`uv sync` while developing) are let through.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

DIST = Path("src/echo_tunes/web/dist")
NEEDED = ("index.html", "login.html", "sw.js")  # what dashboard.py reads at startup


class WebAppBuilt(BuildHookInterface):  # type: ignore[misc]
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        if version == "editable":
            return
        missing = [n for n in NEEDED if not (Path(self.root) / DIST / n).is_file()]
        if missing:
            raise RuntimeError(
                f"{DIST} has no {', '.join(missing)}: build the web app first: "
                "(cd web && npm ci && npm run build)"
            )
