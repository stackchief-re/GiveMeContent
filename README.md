# GiveMeContent

A small console app that downloads from YouTube (music tracks, videos and
subtitles), video posts and their audio from Boosty, and music from SoundCloud
as the site serves it. No server, no settings — just a menu in the terminal.

## Run

```
Start.bat
```

The console window is the app. Pick a source, then a mode, paste a link, and the
download starts:

```
  1) YouTube    - music, video, subtitles
  2) Boosty     - video posts and their audio
  3) SoundCloud - music, kept as the site serves it
  0) Exit

  --- YouTube ---
  1) Music     - tagged M4A track
  2) Video     - MP4, quality of your choice
  3) Subtitles - plain-text transcript (TXT)
  0) Back

  --- Boosty ---
  1) Video - MP4, quality of your choice
  2) Audio - the post's own sound, kept as-is (no re-encode)
  0) Back

  --- SoundCloud ---
  1) Track - the original stream, no re-encode
  2) Set   - every track of a playlist
  0) Back
```

After a download the submenu comes back, so several links can be handled in one
session. `0` goes back to the main menu (or, there, quits). Closing the window
(or `Ctrl+C`) stops the app.

The window is redrawn from scratch on every step — header and menu replace the
previous screen instead of piling up. A finished download stays on screen until
you press `Enter`, so the result and any error can be read before the menu
returns.

## Where the files go

`music\`, `video\` and `subs\` next to `Start.bat`.

- **Music** is saved as `M4A` named `Artist - Title`, with tags and a 1:1 cover.
  The artist is guessed from an "Artist - Title" title, or taken from the channel.
  Audio taken from a Boosty post lands here too, named after the post.
  SoundCloud tracks keep their own container — `M4A` or `MP3` — with tags and a
  cover written into it.
- **Video** is saved as `MP4` (or `MKV` for codecs that have no MP4 form) with
  the full title. Quality is picked before each download: 2K, 1080p, 720p,
  480p or 144p. If the requested height does not exist, the closest lower one
  is used.
- **Subtitles** are saved as `Title.<lang>.txt` — a plain-text transcript with
  the timings stripped and repeated auto-caption lines merged. Languages are
  typed as codes (`ru,en` by default).

Existing files are never overwritten: a second file with the same name becomes
`Name (2).ext`.

## Playlists and channels

A playlist or channel link downloads every item one by one. A single broken
item is reported and skipped; the rest continue. Auto-generated "mix" links
(`list=RD...`) are treated as the single video they point at.

## Video quality

Above 720p YouTube serves video and audio separately, so they are merged with
`app\tools\ffmpeg.exe` shipped with the app. Without it, only single-file
formats (usually up to 720p) are available. The JavaScript engine
`app\tools\qjs.exe` is used by yt-dlp to solve YouTube challenges.

## Boosty

Boosty → **Video** takes a link to a single post,
`https://boosty.to/<author>/posts/<id>`, and saves every video inside it to
`video\` (a post may hold several). Quality is picked the same way as for
YouTube; Boosty tops out at 1080p, so a higher choice simply gets the best
available. The post title becomes the file name, and the post's own preview
image is used as the cover.

Boosty → **Audio** takes the same link but keeps only the sound: the post's own
audio stream is saved to `music\` as `M4A` exactly as Boosty serves it — nothing
is re-encoded, so the quality stays original. No quality question is asked. The
title, the author and the post's preview image are still written as tags; that
touches only the metadata, never the audio.

Paid posts are only visible to a subscription. Your session is read straight
from **Firefox** (the first browser that has one is used), so just be signed in
to boosty.to there — no token to paste. Free posts work with no session at all.
If a post belongs to a paid tier the app says so instead of failing silently.

Reading a browser's cookies needs the `sqlite3` module of the bundled runtime
(`app\runtime\Lib\sqlite3` plus `DLLs\_sqlite3.pyd`). If it is missing, every
browser is silently skipped and paid posts fail as "requires a subscription"
even though Firefox is signed in — the log then says
`Cannot extract cookies from firefox without sqlite3 support`.

Links to a whole blog are refused on purpose: open the post you need and paste
that. Both kinds of video in a post are handled — Boosty's own player and a
YouTube embed.

## SoundCloud

Paste a track link (`https://soundcloud.com/<artist>/<track>`) or a set link
(`.../sets/<name>`); short `on.soundcloud.com` share links work too. A set is
downloaded track by track, like a YouTube playlist.

Nothing is re-encoded and no quality question is asked: the app asks SoundCloud
for its best audio stream and keeps it in the container the site serves — `M4A`
(AAC) or `MP3` — so the file is bit-for-bit the original stream, not a
transcode of it. Files land in `music\` as `Artist - Title`; title, artist, year,
the track URL and the artwork become tags (MP4 atoms or ID3 frames). A track
without a "Artist - Title" name takes the profile name as the artist.

SoundCloud needs no account or session: the app fetches the public `client_id`
itself, so nothing has to be signed in anywhere.

## Network (DNS)

Names are resolved inside the app over DNS-over-HTTPS: Cloudflare first, then
Google. This bypasses VPN or router DNS servers that refuse to resolve YouTube
while the traffic itself works. If neither endpoint answers, the app falls back
to the system resolver, so nothing breaks on networks without DoH access.
Answers are cached for the session.

## Updating yt-dlp

YouTube changes often. When downloads start failing with `HTTP 403` or
"sign in to confirm", update the package:

```
app\runtime\python.exe -m pip install -U -r requirements.txt
```

## Requirements

`yt-dlp`, `mutagen` and `Pillow` (see `requirements.txt`). A portable Python
runtime is shipped in `app\runtime`, so no separate Python install is needed.
Missing packages are installed automatically on start.

## Layout

```
Start.bat        launcher
requirements.txt runtime dependencies
music\           downloaded music
video\           downloaded video
subs\            downloaded subtitle transcripts
app\             application code, runtime and tools
```
