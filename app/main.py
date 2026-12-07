"""GiveMeContent - a small console downloader for YouTube.

Run `Start.bat` (or `python app/main.py`). Pick a mode, paste a link, and the
file lands in music/, video/ or subs/ next to the launcher.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import dns
import logbook
import paths

APP_NAME = "GiveMeContent"
VERSION = "2.0"

# import name -> pip requirement. Checked on start; missing ones are installed.
REQUIRED = (
    ("yt_dlp", "yt-dlp[default]"),
    ("mutagen", "mutagen"),
    ("PIL", "Pillow"),
)

MAIN_MENU = """
  1) YouTube    - music, video, subtitles
  2) Boosty     - video posts and their audio
  3) SoundCloud - music, kept as the site serves it
  0) Exit
"""

YOUTUBE_MENU = """
  YouTube

  1) Music     - tagged M4A track
  2) Video     - MP4, quality of your choice
  3) Subtitles - plain-text transcript (TXT)
  0) Back
"""

BOOSTY_MENU = """
  Boosty

  1) Video - MP4, quality of your choice
  2) Audio - the post's own sound, kept as-is (no re-encode)
  0) Back
"""

SOUNDCLOUD_MENU = """
  SoundCloud

  1) Track - the original stream, no re-encode
  2) Set   - every track of a playlist
  0) Back
"""

YOUTUBE_KINDS = {"1": "audio", "2": "video", "3": "subs"}
BOOSTY_KINDS = {"1": "boosty", "2": "boosty-audio"}
SOUNDCLOUD_KINDS = {"1": "music", "2": "music"}
BACK = {"", "0", "b", "back", "q", "quit", "exit"}
LANG_CODE = re.compile(r"^[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})?$")


def print_header() -> None:
    print("=" * 46)
    print(f"  {APP_NAME} {VERSION}")
    print("  YouTube    -> music, video, subtitles")
    print("  Boosty     -> video posts, audio")
    print("  SoundCloud -> music, original quality")
    print("=" * 46)


def clear_screen() -> None:
    """The app owns the window: old menus and progress lines must not pile up."""
    if os.name == "nt":
        os.system("cls")
    else:
        print("\x1b[2J\x1b[H", end="", flush=True)


def show(menu: str, note: str = "") -> None:
    """Redraw the whole window: header, one optional note, one menu."""
    clear_screen()
    print_header()
    if note:
        print()
        print(note)
    print(menu)


def pause() -> None:
    """Hold the finished download on screen before the menu replaces it."""
    try:
        input("\n  Press Enter to continue")
    except EOFError:
        pass


def ensure_dependencies() -> None:
    """Install missing packages from requirements.txt (no-op when all are there)."""
    missing = [
        (module, package) for module, package in REQUIRED
        if importlib.util.find_spec(module) is None
    ]
    if not missing:
        return

    names = ", ".join(package for _, package in missing)
    print(f"\nInstalling {names} ...")
    cmd = [
        sys.executable, "-m", "pip", "install",
        "--no-input", "--disable-pip-version-check",
    ]
    if paths.REQUIREMENTS.is_file():
        cmd += ["-r", str(paths.REQUIREMENTS)]
    else:
        cmd += [package for _, package in missing]

    if subprocess.call(cmd) != 0:
        raise SystemExit("Could not install dependencies. Check the internet connection.")

    importlib.invalidate_caches()
    still = [
        package for module, package in REQUIRED
        if importlib.util.find_spec(module) is None
    ]
    if still:
        raise SystemExit("Dependencies are installed but not importable: " + ", ".join(still))


def read(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        value = input(f"{prompt}{suffix}: ")
    except EOFError as exc:
        raise KeyboardInterrupt from exc
    return value.strip() or default


def prepare_link(raw: str) -> str:
    link = raw.strip().strip("\"'").strip()
    if not re.match(r"^https?://", link, re.I):
        link = "https://" + link
    return link


def ask_link() -> str:
    """The pasted link as a URL, or "" when nothing was typed."""
    link = read("Link")
    return prepare_link(link) if link else ""


def choose_quality(downloader) -> str:
    print("\nQuality:")
    for index, (label, height) in enumerate(downloader.QUALITIES, 1):
        mark = "  (default)" if height == downloader.DEFAULT_QUALITY else ""
        print(f"  {index}) {label}{mark}")

    raw = read("Choose quality [1-5]", "2")
    if raw.isdigit() and 1 <= int(raw) <= len(downloader.QUALITIES):
        return downloader.QUALITIES[int(raw) - 1][1]

    probe = raw.strip().casefold().rstrip("p")
    for _label, height in downloader.QUALITIES:
        if probe == height:
            return height
    return downloader.DEFAULT_QUALITY


def choose_langs() -> list[str]:
    raw = read("Subtitle languages, comma separated", "ru,en")
    codes: list[str] = []
    for part in re.split(r"[,\s]+", raw):
        if part and LANG_CODE.match(part) and part.casefold() not in {code.casefold() for code in codes}:
            codes.append(part)
    return codes or ["ru", "en"]


def run_one(downloader, kind: str, url: str, quality: str, langs: list[str]) -> None:
    print("\nResolving link...")
    info, entries = downloader.resolve(url)

    if entries is None:
        print(f"  {info.get('title') or url}")
        for path in downloader.download(url, kind, quality=quality, langs=langs, info=info):
            print(f"  saved: {path}")
        return

    playlist_title = str(info.get("title") or "playlist")
    total = len(entries)
    print(f"  Playlist: {playlist_title} ({total} items)")

    saved = failed = 0
    for position, entry in enumerate(entries, 1):
        entry_url = downloader.entry_url(entry)
        if not entry_url:
            failed += 1
            continue
        print(f"\n[{position}/{total}] {entry.get('title') or entry_url}")
        try:
            files = downloader.download(
                entry_url,
                kind,
                quality=quality,
                langs=langs,
                info=entry,
                album=playlist_title,
            )
        except Exception as exc:  # noqa: BLE001 - one bad item must not stop the list
            failed += 1
            logging.getLogger("app").exception("item failed: %s", entry_url)
            print(f"  failed: {downloader.clean_error(exc)}")
            continue
        saved += 1
        for path in files:
            print(f"  saved: {path}")

    print(f"\nPlaylist finished: {saved} saved, {failed} failed.")


def run_boosty(downloader, url: str, quality: str = "", audio: bool = False) -> None:
    """One Boosty post: every video inside it (or its sound) goes to the folder."""
    post = downloader.boosty_post_url(url)
    if not post:
        print("  This is not a Boosty post link.")
        print("  Expected: https://boosty.to/<author>/posts/<id>")
        return

    print("\nDownloading...")
    for path in downloader.download_boosty(post, quality=quality, audio=audio):
        print(f"  saved: {path}")


def _perform(downloader, action, boosty: bool = False) -> None:
    """Run one download on a clean screen, then hold the result briefly."""
    clear_screen()
    print_header()
    try:
        action()
    except Exception as exc:  # noqa: BLE001 - report and keep the menu alive
        logging.getLogger("app").exception("download failed")
        message = downloader.clean_error(exc)
        print(f"\nError: {message}")
        if boosty and _needs_boosty_login(message):
            print("  This post is for subscribers: sign in to boosty.to in Firefox, then retry.")
    pause()


def youtube_menu(downloader) -> None:
    """Music, video and subtitles until the user goes back."""
    note = ""
    while True:
        show(YOUTUBE_MENU, note)
        note = ""
        choice = read("Choose [1-3, 0 to go back]")
        if choice in BACK:
            return

        kind = YOUTUBE_KINDS.get(choice)
        if not kind:
            note = "  Unknown choice."
            continue

        url = ask_link()
        if not url:
            note = "  No link, going back."
            continue

        quality = choose_quality(downloader) if kind == "video" else ""
        langs = choose_langs() if kind == "subs" else []
        _perform(downloader, lambda: run_one(downloader, kind, url, quality, langs))


def boosty_menu(downloader) -> None:
    """Video or audio of one post until the user goes back."""
    note = ""
    while True:
        show(BOOSTY_MENU, note)
        note = ""
        choice = read("Choose [1-2, 0 to go back]")
        if choice in BACK:
            return

        kind = BOOSTY_KINDS.get(choice)
        if not kind:
            note = "  Unknown choice."
            continue

        url = ask_link()
        if not url:
            note = "  No link, going back."
            continue
        if not downloader.boosty_post_url(url):
            note = (
                "  This is not a Boosty post link.\n"
                "  Expected: https://boosty.to/<author>/posts/<id>"
            )
            continue

        quality = choose_quality(downloader) if kind == "boosty" else ""
        _perform(
            downloader,
            lambda: run_boosty(downloader, url, quality, audio=kind == "boosty-audio"),
            boosty=True,
        )


def soundcloud_menu(downloader) -> None:
    """One track or a whole set, kept in the format SoundCloud serves."""
    note = ""
    while True:
        show(SOUNDCLOUD_MENU, note)
        note = ""
        choice = read("Choose [1-2, 0 to go back]")
        if choice in BACK:
            return

        if choice not in SOUNDCLOUD_KINDS:
            note = "  Unknown choice."
            continue

        url = ask_link()
        if not url:
            note = "  No link, going back."
            continue
        if not downloader.is_soundcloud(url):
            note = (
                "  This is not a SoundCloud link.\n"
                "  Expected: https://soundcloud.com/<artist>/<track>"
            )
            continue

        _perform(downloader, lambda: run_one(downloader, "music", url, "", []))


def run(downloader) -> int:
    note = ""
    while True:
        show(MAIN_MENU, note)
        note = ""
        choice = read("Choose [1-3, 0 to quit]")
        if choice in ("0", "q", "quit", "exit"):
            return 0

        if choice == "1":
            youtube_menu(downloader)
        elif choice == "2":
            boosty_menu(downloader)
        elif choice == "3":
            soundcloud_menu(downloader)
        else:
            note = "  Unknown choice."


def _needs_boosty_login(message: str) -> bool:
    """A paid post rejected us, rather than the network breaking."""
    text = message.casefold()
    return "subscription" in text or "login" in text or "cookies" in text


def main() -> int:
    # Titles often carry emoji the Windows console cannot encode; that must not
    # crash a finished download.
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, OSError):
        pass

    print_header()
    paths.ensure_dirs()
    logbook.setup()
    logging.getLogger("app").info(
        "start %s %s, python %s, cwd %s, http_proxy=%r, https_proxy=%r",
        APP_NAME,
        VERSION,
        sys.version.split()[0],
        Path.cwd(),
        os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy"),
        os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy"),
    )
    # Resolve names in-process: VPN and router DNS servers often refuse
    # YouTube names even though the traffic itself passes through.
    dns.install()
    ensure_dependencies()

    import downloader  # noqa: PLC0415 - imported after the packages exist

    try:
        return run(downloader)
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
