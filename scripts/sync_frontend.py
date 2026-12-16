"""Sync frontend source assets into backend/app/static/."""

from __future__ import annotations

import shutil
from pathlib import Path


def sync_assets() -> None:
    root = Path(__file__).resolve().parent.parent
    src_images = root / "frontend" / "images"
    dst_images = root / "backend" / "app" / "static" / "images"
    dst_images.mkdir(parents=True, exist_ok=True)
    for item in src_images.glob("*"):
        if item.is_file():
            shutil.copy2(item, dst_images / item.name)
    print("Synced frontend assets to backend/app/static/.")


if __name__ == "__main__":
    sync_assets()
