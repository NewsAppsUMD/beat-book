"""The web server lives in ``beatbook/app.py``. This file keeps the start command
everyone already uses working: ``uvicorn app:app``."""

from beatbook.app import app

__all__ = ["app"]
