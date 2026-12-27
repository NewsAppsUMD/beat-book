"""Where the app keeps its data: ``output/`` (books) and ``.cache/``.

Both sit in the directory the server is started from unless DATA_DIR names
another one, such as a hosted server's persistent volume."""

from __future__ import annotations

import os
from pathlib import Path


def data_dir() -> Path:
    return Path((os.environ.get("DATA_DIR") or "").strip() or ".")
