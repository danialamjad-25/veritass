"""Vercel entrypoint.

Vercel's Python runtime serves the ASGI ``app`` exposed here; vercel.json
rewrites every route to this file so the FastAPI application (pages, API,
SSE ledger, /static) behaves exactly as it does locally under uvicorn.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.main import app  # noqa: E402,F401
