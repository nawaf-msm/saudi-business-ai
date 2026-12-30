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
