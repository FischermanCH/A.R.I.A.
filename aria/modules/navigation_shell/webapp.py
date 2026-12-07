"""Public install metadata owned by the navigation shell."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import Response


WEBAPP_MANIFEST = {
    "name": "A.R.I.A.",
    "short_name": "ARIA",
    "start_url": "/",
    "scope": "/",
    "id": "/",
    "display": "standalone",
    "background_color": "#07110b",
    "theme_color": "#07110b",
    "icons": [
        {"src": "/static/aria-webapp-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/static/aria-webapp-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "/static/aria-webapp-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ],
}


def register_navigation_shell_public_routes(app: FastAPI, _base_dir: Path) -> None:
    @app.get("/manifest.webmanifest", include_in_schema=False)
    async def webapp_manifest() -> Response:
        return Response(
            json.dumps(WEBAPP_MANIFEST, separators=(",", ":")),
            media_type="application/manifest+json",
        )
