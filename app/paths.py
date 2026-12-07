"""Folders used by GiveMeContent.

The code lives in `app/`; the downloads and the launcher sit in the project root.
"""

from __future__ import annotations

from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
ROOT_DIR = APP_DIR.parent

TOOLS_DIR = APP_DIR / "tools"
MUSIC_DIR = ROOT_DIR / "music"
VIDEO_DIR = ROOT_DIR / "video"
SUBS_DIR = ROOT_DIR / "subs"
TEMP_DIR = APP_DIR / ".tmp"
REQUIREMENTS = ROOT_DIR / "requirements.txt"

KINDS = ("audio", "music", "video", "subs")


def ensure_dirs() -> None:
    for path in (MUSIC_DIR, VIDEO_DIR, SUBS_DIR, TEMP_DIR):
        path.mkdir(parents=True, exist_ok=True)


def output_dir(kind: str) -> Path:
    """Where finished files of this kind are saved."""
    if kind == "video":
        return VIDEO_DIR
    if kind == "subs":
        return SUBS_DIR
    return MUSIC_DIR