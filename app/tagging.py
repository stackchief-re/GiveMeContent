"""File names, covers and media tags."""

from __future__ import annotations

import io
import re
import urllib.request

INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *{f"COM{i}" for i in range(1, 10)},
    *{f"LPT{i}" for i in range(1, 10)},
}

# Junk markers that belong neither in the file name nor in a tag.
JUNK = re.compile(
    r"""(?ix)
    \s*[\(\[]\s*
    (?:
        official\s*(?:music\s*)?(?:video|audio)
      | official
      | lyrics?\s*video
      | lyric\s*video
      | visuali[sz]er
      | audio
      | m\s*/\s*v
      | mv
      | hd|hq|4k|8k
    )
    \s*[\)\]]\s*
    """,
)

ARTIST_SPLIT = re.compile(r"\s+[-\u2013\u2014]\s+")
UPLOADER_JUNK = re.compile(r"\s*(?:-\s*Topic|VEVO)$", re.I)


def sanitize_filename(name: str, limit: int = 120) -> str:
    name = INVALID_FILENAME.sub("", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if len(name) > limit:
        name = name[:limit].rstrip(" .")
    if name and name.split(".")[0].upper() in RESERVED_NAMES:
        name = "_" + name
    return name


def clean_text(value: str) -> str:
    value = JUNK.sub(" ", value or "")
    value = re.sub(r"\s+", " ", value).strip(" -\u2013\u2014")
    return value


def guess_artist_title(title: str, uploader: str = "") -> tuple[str, str]:
    """Try to extract the artist from an "Artist - Title" style name."""
    raw = clean_text(title) or (title or "").strip()
    parts = ARTIST_SPLIT.split(raw, maxsplit=1)
    if len(parts) == 2 and 1 <= len(parts[0]) <= 60 and parts[1].strip():
        return parts[0].strip(), parts[1].strip()

    artist = (uploader or "").strip()
    artist = UPLOADER_JUNK.sub("", artist).strip()
    return artist, raw


def _ssl_context():
    """CA bundle shipped with the dependencies.

    The portable Python looks for certificates in paths that do not exist on
    this machine, so cover images fail to verify without this.
    """
    try:
        import ssl

        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001 - fall back to whatever Python defaults to
        return None


def _http_get(url: str, timeout: float = 12.0, headers: dict | None = None) -> bytes | None:
    base = {"User-Agent": "Mozilla/5.0 GiveMeContent/2.0"}
    if headers:
        base.update(headers)
    request = urllib.request.Request(url, headers=base)
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=_ssl_context()) as response:
            if response.status != 200:
                return None
            data = response.read()
    except Exception:  # noqa: BLE001 - the network fails in many ways
        return None
    return data or None


def crop_square_jpeg(data: bytes, quality: int = 92) -> bytes | None:
    """Center crop to 1:1. No scaling or stretching."""
    try:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(data)) as img:
            img = ImageOps.exif_transpose(img)
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            width, height = img.size
            side = min(width, height)
            left = (width - side) // 2
            top = (height - side) // 2
            cropped = img.crop((left, top, left + side, top + side))
            out = io.BytesIO()
            cropped.save(out, format="JPEG", quality=quality, optimize=True)
            return out.getvalue()
    except Exception:  # noqa: BLE001 - a broken image must not break the download
        return None


def download_cover(video_id: str) -> bytes | None:
    """Square JPEG cover for a video, or None when it cannot be fetched."""
    if not video_id:
        return None
    for size in ("maxresdefault", "hqdefault"):
        raw = _http_get(f"https://i.ytimg.com/vi/{video_id}/{size}.jpg")
        if raw:
            square = crop_square_jpeg(raw)
            if square:
                return square
    return None


def fetch_image(url: str, referer: str = "https://boosty.to/") -> bytes | None:
    """Square JPEG cover from any site's own thumbnail link."""
    if not url or not str(url).startswith("http"):
        return None
    headers = {"Referer": referer} if referer else None
    raw = _http_get(str(url), headers=headers)
    return crop_square_jpeg(raw) if raw else None


# Containers whose tags can be written: MP4 family and MP3.
TAGGABLE = (".m4a", ".mp4", ".m4b", ".mp3")


def supported(path) -> bool:
    """True when tags can be written into this file."""
    return path.suffix.lower() in TAGGABLE


def _write_mp3(path, meta: dict, cover: bytes | None) -> bool:
    """ID3v2 tags for an MP3 file, which is what SoundCloud serves."""
    from mutagen.id3 import (
        APIC, COMM, ID3, ID3NoHeaderError, TALB, TDRC, TIT2, TPE1, TRCK,
    )

    try:
        tags = ID3(str(path))
    except ID3NoHeaderError:
        tags = ID3()

    def put(frame) -> None:
        if frame is not None:
            tags.add(frame)

    if meta.get("title"):
        put(TIT2(encoding=3, text=[meta["title"]]))
    if meta.get("artist"):
        put(TPE1(encoding=3, text=[meta["artist"]]))
    if meta.get("album"):
        put(TALB(encoding=3, text=[meta["album"]]))
    if meta.get("year"):
        put(TDRC(encoding=3, text=[meta["year"]]))
    if meta.get("url"):
        put(COMM(encoding=3, lang="eng", desc="", text=[meta["url"]]))

    index = meta.get("index") or 0
    total = meta.get("total") or 0
    if index:
        put(TRCK(encoding=3, text=[f"{int(index)}/{int(total)}" if total else str(int(index))]))

    if cover:
        put(APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=cover))

    tags.save(str(path), v2_version=3)
    return True


def write_tags(path, meta: dict, cover: bytes | None = None) -> bool:
    """Write title/artist/album/track number/year/URL and the cover."""
    suffix = path.suffix.lower()
    if suffix == ".mp3":
        try:
            return _write_mp3(path, meta, cover)
        except Exception:  # noqa: BLE001 - tags are not critical for the download
            return False
    if suffix not in (".m4a", ".mp4", ".m4b"):
        return False
    try:
        from mutagen.mp4 import MP4, MP4Cover

        audio = MP4(str(path))
        if audio.tags is None:
            audio.add_tags()

        def put(key, value):
            if value:
                audio.tags[key] = [value]

        put("\xa9nam", meta.get("title"))
        put("\xa9ART", meta.get("artist"))
        put("\xa9alb", meta.get("album"))
        put("\xa9day", meta.get("year"))
        put("\xa9cmt", meta.get("url"))

        index = meta.get("index") or 0
        total = meta.get("total") or 0
        if index:
            audio.tags["trkn"] = [(int(index), int(total))]

        if cover:
            audio.tags["covr"] = [
                MP4Cover(cover, imageformat=MP4Cover.FORMAT_JPEG),
            ]

        audio.save()
        return True
    except Exception:  # noqa: BLE001 - tags are not critical for the download
        return False
