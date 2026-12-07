"""Downloading: one video at a time, playlists, subtitles, tags and covers."""

from __future__ import annotations

import html
import logging
import re
import shutil
import tempfile
import textwrap
import time
import urllib.parse
from pathlib import Path

import yt_dlp

import paths
import tagging
import tools

log = logging.getLogger(__name__)

# Menu labels -> target height in pixels.
QUALITIES = (("2K", "1440"), ("1080p", "1080"), ("720p", "720"), ("480p", "480"), ("144p", "144"))
DEFAULT_QUALITY = "1080"

ANSI = re.compile(r"\x1b\[[0-9;]*m")

YOUTUBE_HOSTS = {
    "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
    "youtu.be", "www.youtu.be",
    "youtube-nocookie.com", "www.youtube-nocookie.com",
}
SHORT_HOSTS = {"youtu.be", "www.youtu.be"}
VIDEO_PATH_PREFIXES = {"shorts", "embed", "live", "v"}
MIX_PARAMS = ("list", "index", "start_radio", "playnext")


# --------------------------------------------------------------------- helpers


def clean_error(exc: BaseException) -> str:
    """One readable line out of a yt-dlp exception."""
    text = ANSI.sub("", str(exc))
    text = re.sub(r"^ERROR:\s*", "", text, flags=re.I).strip()
    line = next((part.strip() for part in text.splitlines() if part.strip()), "")
    return (line or "unknown error")[:300]


def _is_mix_list(value: str) -> bool:
    return value.strip().casefold().startswith("rd")


def _points_at_one_video(parts: urllib.parse.SplitResult, query: list[tuple[str, str]]) -> bool:
    if any(key == "v" and value for key, value in query):
        return True
    if (parts.hostname or "").casefold() in SHORT_HOSTS and parts.path.strip("/"):
        return True
    segments = [part for part in parts.path.split("/") if part]
    return len(segments) >= 2 and segments[0].casefold() in VIDEO_PATH_PREFIXES


def normalize_url(url: str) -> str:
    """Turn `youtu.be/<id>?list=RD<id>` into a plain video link.

    RD lists are endless auto-generated radio, not a playlist the user saved.
    """
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    if (parts.hostname or "").casefold() not in YOUTUBE_HOSTS:
        return url

    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    list_id = next((value for key, value in query if key == "list"), "")
    if not _is_mix_list(list_id) or not _points_at_one_video(parts, query):
        return url

    kept = [(key, value) for key, value in query if key not in MIX_PARAMS]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(kept)))


def _mb(value) -> str:
    mb = (value or 0) / 1048576
    return f"{mb:.2f} MB" if mb < 10 else f"{mb:.1f} MB"


def _clock(seconds) -> str:
    seconds = int(seconds or 0)
    return f"{seconds // 60}:{seconds % 60:02d}"


class _SilentLogger:
    """yt-dlp's own console output is replaced by our progress line."""

    def debug(self, message: str) -> None:
        pass

    def info(self, message: str) -> None:
        pass

    def warning(self, message: str) -> None:
        pass

    def error(self, message: str) -> None:
        pass


def _base_opts() -> dict:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _SilentLogger(),
        "socket_timeout": 25,
        "retries": 3,
        "extractor_retries": 2,
        "windowsfilenames": True,
        "js_runtimes": tools.js_runtimes(),
    }
    ffmpeg = tools.ffmpeg_location()
    if ffmpeg:
        opts["ffmpeg_location"] = ffmpeg
    return opts


class Progress:
    """One rewritten console line: percent, size, speed and ETA."""

    def __init__(self) -> None:
        self._line = ""

    def __call__(self, data: dict) -> None:
        status = data.get("status")
        if status == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            done = data.get("downloaded_bytes") or 0
            percent = f"{done * 100 / total:5.1f}%" if total else "  ... "
            size = f"{_mb(done)}/{_mb(total)}" if total else _mb(done)
            speed = f"{_mb(data.get('speed'))}/s" if data.get("speed") else ""
            eta = f"ETA {_clock(data.get('eta'))}" if data.get("eta") else ""
            details = "  ".join(part for part in (size, speed, eta) if part)
            self._write(f"  {percent}  {details}")
        elif status == "finished":
            self._write("  100.0%  downloaded")
        elif status == "postprocessing":
            self._write("  post-processing...")

    def _write(self, line: str) -> None:
        pad = " " * max(0, len(self._line) - len(line))
        print("\r" + line + pad, end="", flush=True)
        self._line = line

    def finish(self) -> None:
        if self._line:
            print()
            self._line = ""


def unique_path(folder: Path, name: str, suffix: str) -> Path:
    """Free file name, sanitized and short enough for a Windows path."""
    folder.mkdir(parents=True, exist_ok=True)
    base = tagging.sanitize_filename(name, 120) or "download"
    if not suffix.startswith("."):
        suffix = "." + suffix

    # Windows rejects paths above ~260 characters; leave room for " (2)".
    room = 250 - len(str(folder)) - len(suffix) - 8
    if len(base) > room:
        base = base[:max(20, room)].rstrip(" .") or "download"

    candidate = folder / f"{base}{suffix}"
    counter = 2
    while candidate.exists():
        candidate = folder / f"{base} ({counter}){suffix}"
        counter += 1
    return candidate


def video_format(quality: str, has_ffmpeg: bool) -> str:
    """yt-dlp format selector: capped height, merged streams when possible."""
    height = int(quality or DEFAULT_QUALITY)
    if has_ffmpeg:
        return (
            f"bv*[height<={height}][ext=mp4]+ba[ext=m4a]"
            f"/bv*[height<={height}]+ba"
            f"/b[height<={height}]/b"
        )
    return f"b[height<={height}][ext=mp4]/b[height<={height}]/b"


def original_audio_format() -> str:
    """The best audio stream as the site serves it: no re-encode, no remux.

    SoundCloud hands out MP3 or AAC-in-M4A depending on the track; both are
    kept in their own container so nothing is lost on the way.
    """
    return "ba/b"


def _audio_names(info: dict) -> tuple[str, str]:
    title = (info.get("track") or info.get("title") or "").strip()
    artist = (info.get("artist") or info.get("creator") or "").strip()
    if artist and title:
        return tagging.clean_text(artist), tagging.clean_text(title)
    return tagging.guess_artist_title(
        info.get("title") or "",
        info.get("uploader") or info.get("channel") or "",
    )


def _video_names(info: dict) -> tuple[str, str]:
    """Full title for videos/subtitles; the channel is only used for tags."""
    title = tagging.clean_text(info.get("title") or "") or (info.get("title") or "").strip()
    artist = tagging.clean_text(info.get("uploader") or info.get("channel") or "")
    return title, artist


def entry_url(entry: dict) -> str:
    url = entry.get("webpage_url") or entry.get("url") or ""
    if url.startswith("http"):
        return url
    video_id = entry.get("id") or url
    return f"https://www.youtube.com/watch?v={video_id}" if video_id else ""


def resolve(url: str):
    """Return (info, entries), logging the outcome either way.

    `entries` is a list for a playlist or channel, and None for a single video.
    """
    log.info("resolve %s", url)
    started = time.monotonic()
    try:
        info, entries = _resolve_once(url)
    except Exception:
        log.exception("resolve failed after %.1fs: %s", time.monotonic() - started, url)
        raise

    elapsed = time.monotonic() - started
    if entries is None:
        log.info(
            "resolved id=%s title=%r in %.1fs", info.get("id"), info.get("title"), elapsed,
        )
    else:
        log.info(
            "resolved playlist %r: %d entries in %.1fs",
            info.get("title"), len(entries), elapsed,
        )
    return info, entries


def _resolve_once(url: str):
    opts = _base_opts()
    opts.update({
        "skip_download": True,
        "extract_flat": "in_playlist",
        "noplaylist": False,
    })
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(normalize_url(url), download=False)

    if not info:
        raise RuntimeError("nothing found at this link")

    if info.get("_type") in ("playlist", "multi_video") and info.get("entries") is not None:
        entries = [entry for entry in info["entries"] if entry]
        if not entries:
            raise RuntimeError("this playlist is empty")
        return info, entries

    return info, None


# ------------------------------------------------------------------- subtitles

SUBTITLE_EXTS = (".srt", ".vtt", ".ttml", ".dfxp", ".ass", ".ssa")
TIMECODE = re.compile(r"\d{1,2}:\d{2}(?::\d{2})?[.,]\d{1,3}\s*-->")
CUE_INDEX = re.compile(r"^\d+$")
TAG = re.compile(r"<[^>]*>")
SPACES = re.compile(r"\s+")


def _block_text(block: list[str]) -> str:
    """One subtitle cue as a single line of text."""
    first = block[0].strip().casefold() if block else ""
    if first.startswith(("webvtt", "note", "style", "region", "x-timestamp-map")):
        return ""

    parts: list[str] = []
    for line in block:
        text = line.strip()
        if not text:
            continue
        low = text.casefold()
        if low.startswith(("dialogue:", "comment:")):
            text = text.split(",", 9)[-1].strip()
        elif CUE_INDEX.match(text) or TIMECODE.search(text):
            continue
        text = html.unescape(TAG.sub("", text))
        text = text.replace("\\N", " ").replace("\\n", " ")
        text = SPACES.sub(" ", text).strip()
        if text:
            parts.append(text)
    return " ".join(parts)


def _merge_cue(text: str, cue: str) -> str:
    """Append a cue, dropping the words it repeats (auto captions are rolling)."""
    if not text:
        return cue
    words = text.split()
    fresh = cue.split()
    if not fresh:
        return text
    limit = min(len(words), len(fresh))
    for overlap in range(limit, 0, -1):
        if [w.casefold() for w in words[-overlap:]] == [w.casefold() for w in fresh[:overlap]]:
            return " ".join(words + fresh[overlap:])
    return " ".join(words + fresh)


def subtitle_text(path: Path) -> str:
    """Turn a downloaded srt/vtt file into a readable plain-text transcript."""
    try:
        raw = path.read_text("utf-8", errors="replace")
    except OSError:
        return ""
    raw = raw.lstrip("\ufeff")

    lines = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cues: list[str] = []
    block: list[str] = []
    for line in [*lines, ""]:
        if line.strip():
            block.append(line)
            continue
        if block:
            cue = _block_text(block)
            if cue:
                cues.append(cue)
            block = []

    text = ""
    for cue in cues:
        text = _merge_cue(text, cue)
    return textwrap.fill(text, width=100) if text else ""


def _subtitle_files(temp_dir: Path, info: dict) -> dict[str, Path]:
    """language -> downloaded subtitle file."""
    found: dict[str, Path] = {}
    for lang, sub in (info.get("requested_subtitles") or {}).items():
        path = Path(str(sub.get("filepath") or ""))
        if path.is_file():
            found[str(lang)] = path
    if found:
        return found

    for path in sorted(temp_dir.iterdir()):
        if not path.is_file() or path.suffix.lower() not in SUBTITLE_EXTS:
            continue
        parts = path.name.split(".")
        lang = parts[-2] if len(parts) >= 3 else "und"
        found.setdefault(lang, path)
    return found


# ------------------------------------------------------------------- downloads


def download(
    url: str,
    kind: str,
    quality: str = "",
    langs: list[str] | None = None,
    info: dict | None = None,
    album: str = "",
) -> list[Path]:
    """Download one item (music, video or subtitles). Returns the saved file(s)."""
    kind = kind if kind in paths.KINDS else "audio"
    log.info(
        "download kind=%s quality=%s langs=%s url=%s",
        kind,
        quality or "-",
        ",".join(langs or []) or "-",
        url,
    )
    temp_dir = Path(tempfile.mkdtemp(prefix="gmc-", dir=str(paths.TEMP_DIR)))
    try:
        if kind == "subs":
            saved = _download_subs(url, temp_dir, langs or ["ru", "en"])
        else:
            saved = [_download_media(url, temp_dir, kind, quality, info, album)]
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    for path in saved:
        log.info("saved %s", path)
    return saved


def _download_media(
    url: str,
    temp_dir: Path,
    kind: str,
    quality: str,
    info: dict | None,
    album: str,
) -> Path:
    ffmpeg = tools.ffmpeg_location()
    progress = Progress()

    opts = _base_opts()
    opts.update({
        "outtmpl": str(temp_dir / "%(id)s.%(ext)s"),
        "noplaylist": True,
        "progress_hooks": [progress],
        "overwrites": True,
    })

    if kind == "video":
        opts["format"] = video_format(quality, bool(ffmpeg))
        opts["merge_output_format"] = "mp4/mkv"
    elif kind == "music":
        # SoundCloud and friends: keep the stream exactly as served.
        opts["format"] = original_audio_format()
    else:
        opts["format"] = "bestaudio[ext=m4a]/bestaudio/best"
        if ffmpeg:
            opts["postprocessors"] = [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "m4a",
                "preferredquality": "0",
            }]

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            result = ydl.extract_info(url, download=True)
    finally:
        progress.finish()

    if not result:
        raise RuntimeError("download failed: empty result")

    source = _downloaded_file(temp_dir, result)
    if source is None:
        raise RuntimeError("downloaded file not found")

    if kind == "video":
        title, artist = _video_names(result)
        stem = title or (info or {}).get("title") or result.get("id") or "video"
    else:
        artist, title = _audio_names(result)
        stem = f"{artist} - {title}" if artist and title else (title or artist or "audio")

    final_path = unique_path(paths.output_dir(kind), stem, source.suffix)
    shutil.move(str(source), str(final_path))

    meta = {
        "title": title,
        "artist": artist,
        "album": album,
        "year": str(result.get("upload_date") or "")[:4],
        "url": result.get("webpage_url") or url,
        "index": result.get("playlist_index") or (info or {}).get("playlist_index") or 0,
        "total": result.get("n_entries") or (info or {}).get("n_entries") or 0,
    }
    cover = None
    if tagging.supported(final_path):
        thumb = str(result.get("thumbnail") or "")
        if not thumb or "ytimg" in thumb:
            cover = tagging.download_cover(result.get("id") or "")
        else:
            cover = tagging.fetch_image(thumb)
    if not tagging.write_tags(final_path, meta, cover):
        if tagging.supported(final_path):
            print("  note: could not write tags")
        else:
            print(f"  note: {final_path.suffix.lstrip('.').upper()} file, tags skipped")

    return final_path


def _downloaded_file(temp_dir: Path, info: dict) -> Path | None:
    """The media file yt-dlp produced, preferring its own reported path."""
    for download in info.get("requested_downloads") or []:
        path = Path(str(download.get("filepath") or ""))
        if path.is_file():
            return path

    candidates = [
        path for path in temp_dir.iterdir()
        if path.is_file() and path.suffix.lower() not in SUBTITLE_EXTS
        and path.suffix.lower() not in (".part", ".ytdl")
    ]
    return max(candidates, key=lambda path: path.stat().st_size) if candidates else None


def _download_subs(
    url: str,
    temp_dir: Path,
    langs: list[str],
) -> list[Path]:
    opts = _base_opts()
    opts.update({
        "outtmpl": str(temp_dir / "%(id)s.%(ext)s"),
        "noplaylist": True,
        "skip_download": True,
        "writesubtitles": True,
        "writeautomaticsub": True,
        "subtitleslangs": list(langs),
        "subtitlesformat": "srt/vtt/best",
        "overwrites": True,
    })

    with yt_dlp.YoutubeDL(opts) as ydl:
        result = ydl.extract_info(url, download=True)
    if not result:
        raise RuntimeError("could not read this video")

    files = _subtitle_files(temp_dir, result)
    if not files:
        raise RuntimeError(f"no subtitles found for: {', '.join(langs)}")

    title, _artist = _video_names(result)
    stem = title or result.get("id") or "subtitles"

    rank = {code: position for position, code in enumerate(langs)}
    ordered = sorted(files.items(), key=lambda pair: rank.get(pair[0], len(rank)))

    saved: list[Path] = []
    saved_langs: list[str] = []
    missing: list[str] = []
    try:
        for lang, source in ordered:
            text = subtitle_text(source)
            if not text:
                missing.append(lang)
                continue
            final_path = unique_path(paths.output_dir("subs"), f"{stem}.{lang}", ".txt")
            final_path.write_text(text + "\n", "utf-8")
            saved.append(final_path)
            saved_langs.append(lang)
    except BaseException:
        # Never leave half of the languages behind after Ctrl+C or an error.
        for path in saved:
            path.unlink(missing_ok=True)
        raise

    for code in langs:
        if code not in saved_langs and code not in missing:
            missing.append(code)

    if not saved:
        raise RuntimeError(f"no subtitles found for: {', '.join(langs)}")
    if missing:
        print(f"  missing: {', '.join(missing)}")
    return saved


# ------------------------------------------------------------------ soundcloud

SOUNDCLOUD_HOSTS = {
    "soundcloud.com", "www.soundcloud.com", "m.soundcloud.com",
    "on.soundcloud.com", "soundcloud.app.goo.gl",
}


def is_soundcloud(url: str) -> bool:
    """True for a SoundCloud track, set or short share link."""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").casefold()
    except ValueError:
        return False
    return host in SOUNDCLOUD_HOSTS


# ---------------------------------------------------------------------- boosty

BOOSTY_HOSTS = {"boosty.to", "www.boosty.to"}
BOOSTY_POST = re.compile(
    r"^https?://(?:www\.)?boosty\.to/[^/?#]+/posts/[^/?#]+",
    re.I,
)
# Browsers that may hold a paid subscription, tried in this order.
BOOSTY_BROWSERS = ("firefox", "chrome", "edge")


def is_boosty(url: str) -> bool:
    """True for any link on boosty.to."""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").casefold()
    except ValueError:
        return False
    return host in BOOSTY_HOSTS


def boosty_post_url(url: str) -> str:
    """The post link without query or fragment, or "" for anything else."""
    match = BOOSTY_POST.match(url.strip())
    return match.group(0) if match else ""


def _needs_subscription(exc: BaseException) -> bool:
    """The post is paid and this session has no access to it."""
    return "requires a subscription" in str(exc).casefold()


def _extract_with_session(opts: dict, url: str, download: bool):
    """Run yt-dlp, adding a browser session and dropping it when unreadable.

    Paid Boosty posts are only visible to a signed-in account, and that session
    lives in the browser's cookie store. When no store can be read the download
    still runs - free posts do not need one. A browser whose session cannot open
    the post is skipped as well: the subscription may be on another one.
    """
    tried: list[str] = []
    last_error: Exception | None = None
    for browser in (*BOOSTY_BROWSERS, None):
        params = dict(opts)
        if browser:
            params["cookiesfrombrowser"] = (browser,)
        try:
            with yt_dlp.YoutubeDL(params) as ydl:
                return ydl.extract_info(url, download=download)
        except yt_dlp.cookies.CookieLoadError as exc:
            log.info("no %s session available: %s", browser, exc)
            tried.append(f"{browser}: {exc}")
            continue
        except yt_dlp.utils.DownloadError as exc:
            if not browser or not _needs_subscription(exc):
                raise
            log.info("%s session cannot open this post: %s", browser, clean_error(exc))
            tried.append(f"{browser}: {clean_error(exc)}")
            last_error = exc
            continue

    if last_error is not None:
        # A missing sqlite3 in the shipped runtime is the usual reason the
        # cookie stores stay unreadable, so keep the details in the log.
        log.warning("browser sessions tried - %s", "; ".join(tried) or "none")
        raise last_error
    raise RuntimeError("could not open any browser session")


def _boosty_items(result: dict) -> list[dict]:
    """The videos of a post: one for a plain post, many for a multi-video one."""
    entries = result.get("entries")
    if result.get("_type") in ("playlist", "multi_video") and entries is not None:
        return [entry for entry in entries if entry]
    return [result]


def _item_file(item: dict, temp_dir: Path) -> Path | None:
    """The file yt-dlp produced for one video, preferring its reported path."""
    for download in item.get("requested_downloads") or []:
        path = Path(str(download.get("filepath") or ""))
        if path.is_file():
            return path

    video_id = str(item.get("id") or "")
    if video_id:
        for path in temp_dir.iterdir():
            if path.is_file() and path.stem == video_id and path.suffix.lower() not in SUBTITLE_EXTS:
                return path
    return None


def download_boosty(url: str, quality: str = "", audio: bool = False) -> list[Path]:
    """Download one Boosty post: every video in it, or only their audio."""
    log.info(
        "boosty kind=%s quality=%s url=%s",
        "audio" if audio else "video",
        quality or "-",
        url,
    )
    temp_dir = Path(tempfile.mkdtemp(prefix="gmc-", dir=str(paths.TEMP_DIR)))
    try:
        saved = _download_boosty(url, temp_dir, quality, audio)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    for path in saved:
        log.info("saved %s", path)
    return saved


def _download_boosty(url: str, temp_dir: Path, quality: str, audio: bool) -> list[Path]:
    ffmpeg = tools.ffmpeg_location()
    progress = Progress()

    opts = _base_opts()
    opts.update({
        "outtmpl": str(temp_dir / "%(id)s.%(ext)s"),
        "progress_hooks": [progress],
        "overwrites": True,
    })
    if audio:
        # The post's own audio stream as served: no re-encode, no video track.
        opts["format"] = "ba[ext=m4a]/ba/b"
    else:
        opts.update({
            "format": video_format(quality, bool(ffmpeg)),
            "merge_output_format": "mp4/mkv",
        })
    kind = "audio" if audio else "video"

    try:
        result = _extract_with_session(opts, url, download=True)
    finally:
        progress.finish()

    if not result:
        raise RuntimeError("download failed: empty result")

    saved: list[Path] = []
    for item in _boosty_items(result):
        source = _item_file(item, temp_dir)
        if source is None:
            log.warning("no file produced for %s", item.get("id"))
            continue

        title = tagging.clean_text(item.get("title") or "") or (item.get("title") or "").strip()
        stem = title or str(item.get("id") or "boosty")
        final_path = unique_path(paths.output_dir(kind), stem, source.suffix)
        shutil.move(str(source), str(final_path))

        meta = {
            "title": stem,
            "artist": item.get("channel") or item.get("uploader") or "",
            "album": "",
            "year": str(item.get("upload_date") or "")[:4],
            "url": item.get("webpage_url") or url,
            "index": 0,
            "total": 0,
        }
        cover = tagging.fetch_image(item.get("thumbnail"))
        if not tagging.write_tags(final_path, meta, cover):
            if tagging.supported(final_path):
                print("  note: could not write tags")
            else:
                print(f"  note: {final_path.suffix.lstrip('.').upper()} file, tags skipped")
        saved.append(final_path)

    if not saved:
        raise RuntimeError("downloaded file not found")
    return saved
