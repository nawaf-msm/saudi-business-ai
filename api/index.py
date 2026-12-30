"""Vercel serverless entrypoint for the Saudi Business AI FastAPI app.

Vercel's Python runtime serves the ASGI ``app`` object exported here.
All routes are rewritten to this function in ``vercel.json``; FastAPI
then handles routing exactly as it does locally with uvicorn.
"""

import sys
from pathlib import Path

# Make the project root importable so ``app.py`` / ``ai_service.py``
# resolve regardless of the function's working directory on Vercel.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import app  # noqa: E402,F401

__all__ = ["app"]


_fastapi_app = app


async def app(scope, receive, send):
    path = scope.get("path", "")
    for prefix in ("/api/index.py", "/api/index"):
        if path == prefix or path.startswith(prefix + "/"):
            scope = dict(scope)
            scope["path"] = path[len(prefix):] or "/"
            scope["raw_path"] = scope["path"].encode()
            break
    await _fastapi_app(scope, receive, send)

# Redeploy with Other preset

