"""Locate the local tools yt-dlp needs: ffmpeg and a JavaScript engine."""

from __future__ import annotations

import shutil
from pathlib import Path

import paths


def ffmpeg_path() -> Path | None:
    """ffmpeg from tools/, then from PATH."""
    for name in ("ffmpeg.exe", "ffmpeg"):
        candidate = paths.TOOLS_DIR / name
        if candidate.is_file():
            return candidate
    found = shutil.which("ffmpeg")
    return Path(found) if found else None


def ffmpeg_location() -> str:
    """Value for yt-dlp's `ffmpeg_location` option ("" when missing)."""
    path = ffmpeg_path()
    # yt-dlp appends the platform binary name to a directory.
    return str(path.parent) if path else ""


def js_runtimes() -> dict:
    """JavaScript engines yt-dlp may use to solve YouTube challenges."""
    result: dict = {}
    for name in ("qjs.exe", "qjs"):
        candidate = paths.TOOLS_DIR / name
        if candidate.is_file():
            result["quickjs"] = {"path": str(candidate)}
            break

    for name in ("deno", "node"):
        found = shutil.which(name)
        if found:
            result[name] = {"path": str(Path(found).parent)}

    return result
