from __future__ import annotations

import os
from pathlib import Path

CLOUD_DIR = Path(os.getenv("SAL_CLOUD_DIR", "/app/cloud_files")).resolve()
CLOUD_DIR.mkdir(parents=True, exist_ok=True)


def user_has_cloud_access(user) -> bool:
    if not user:
        return False
    return True
