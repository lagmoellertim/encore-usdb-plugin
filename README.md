<h1 align="center">
  <img alt="USDB plugin logo" src="icon.png" width="128"/>
  <br/>
  USDB Plugin for Encore
</h1>

_<p align="center">Search the UltraStar community song database and download ready-to-sing songs, right inside Encore</p>_

<p align="center">
  <a href="https://github.com/lagmoellertim/encore-usdb-plugin/blob/main/LICENSE" target="_blank"><img src="https://img.shields.io/badge/license-MIT-blue.svg?style=flat" alt="MIT License Badge"/></a>
  <a href="https://github.com/lagmoellertim/encore-usdb-plugin/actions/workflows/ci.yml" target="_blank"><img src="https://github.com/lagmoellertim/encore-usdb-plugin/actions/workflows/ci.yml/badge.svg" alt="CI Badge"/></a>
</p>

---

## Introduction

This is a **song source plugin** for [Encore](https://github.com/lagmoellertim/encore), the party karaoke game. It
finds songs on [USDB](https://usdb.animux.de), the UltraStar community song database, and downloads them as
**complete UltraStar song folders**: notes, audio, music video, cover and background, ready to sing the moment they
arrive in your library.

### Features

- **Full catalog, searched locally**: keeps a copy of USDB's song list in SQLite in the plugin's data folder, updated
  on start and every 6 hours, with a full sync every 3 days
- **Fast fuzzy search**: artist and title search with SQLite's FTS5 trigram tokenizer, sorted by newest, views or
  rating
- **Discover filters**: narrow the whole catalog by decade, language and genre before paging through results
- **Ready song folders**: every download has
  - the UltraStar `.txt` with its `#AUDIO` / `#MP3`, `#VIDEO`, `#COVER` and `#BACKGROUND` headers pointing at the
    files next to it
  - audio converted to OGG Vorbis (or MP3) with the ffmpeg that Encore ships
  - the music video through yt-dlp, in 1080p, 720p or not at all
  - cover and background images from USDB, fanart.tv or the song's own links, cropped, rotated and resized as its
    `#VIDEO` meta tags say (`a=`, `v=`, `co=`, `bg=`, `preview=`, `medley=`, `p1=`, `p2=`, `tags=`)
- **Self-updating downloader**: installs yt-dlp and the Deno runtime it needs into its own data folder and updates
  them once a day, or right away when YouTube changes something
- **No account needed**: makes a USDB account for you on first start, or uses yours

## Installation

Download `usdb-<version>.zip` from the [Release Page](https://github.com/lagmoellertim/encore-usdb-plugin/releases).
Each release lists the zip's SHA-256 in `usdb-<version>.zip.sha256`.

### 1. Install uv

The plugin is a Python program that runs on a Python 3.12 managed by [uv](https://docs.astral.sh/uv/). Encore calls
`uv` to set the plugin up and to start it, so `uv` has to be on your `PATH`.

- **macOS**:
  ```sh
  curl -LsSf https://astral.sh/uv/install.sh | sh
  # or with Homebrew
  brew install uv
  ```
- **Linux**:
  ```sh
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```
- **Windows**:
  ```powershell
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  # or with winget
  winget install --id=astral-sh.uv
  ```

Check it with `uv --version`.

**ffmpeg** doesn't need installing: Encore hands the plugin the ffmpeg it ships with.

### 2. Install the zip in Encore

1. Open **Settings → Plugins** and choose **Install plugin**.
2. Pick `usdb-<version>.zip` in Encore's file picker.
3. Turn the plugin **On** and confirm. Encore runs the plugin's setup (`uv sync`) and starts it.

Installing a newer zip the same way updates the plugin. Its settings and song catalog stay; turn it on again
afterwards.

### Accounts

USDB only shows song data to signed-in users.

- **Automatic account (default)**: leave **Username** and **Password** empty, and the plugin registers an account on
  its first start (`user-<random>`, with a reserved `.invalid` e-mail address). It's saved in `account.json` in the
  plugin's data folder and reused from then on.
- **Your own account**: enter your **Username** and **Password** under **Settings → Plugins → USDB**. The plugin
  switches to it right away.

### YouTube sign-in

YouTube sometimes asks a download to sign in. Under **Settings → Plugins → USDB**, pick the browser where you're
signed in to YouTube under **Browser for YouTube cookies**, and the plugin borrows its cookies. On a Mac, the first
download asks for your Keychain password so the plugin can read them.

### Removing the plugin

Removing the plugin in **Settings → Plugins** stops it and deletes its folder, its data folder (`plugin-data/usdb`),
its cache and its settings.

uv keeps its Python versions and package cache in shared folders. To clean those up as well:

```sh
# Remove cached packages and wheels
uv cache prune

# Only if nothing else on your computer uses uv's Python 3.12
uv python uninstall 3.12
```

## Building from Source

### Prerequisites

- [uv](https://docs.astral.sh/uv/), which installs the right Python and every dependency
- [ffmpeg](https://ffmpeg.org/) on your `PATH`, only for running the plugin outside Encore

### Build and run

```sh
# Clone the repository
git clone https://github.com/lagmoellertim/encore-usdb-plugin.git
cd encore-usdb-plugin

# Install Python and the dependencies
uv sync

# Run the checks CI runs
uv run ruff check
uv run pyright
uv run pytest

# Build the zip Encore installs: dist/usdb-<version>.zip and its .sha256
uv run scripts/package.py
```

The tests never reach USDB or YouTube: they run against recorded pages in `tests/fixtures/` and fakes.

### Repository layout

```text
encore-usdb-plugin/
├── plugin.toml          # Encore's manifest: id, version, options, and the uv commands that set up and run the plugin
├── protocol/            # Encore's OpenRPC plugin protocol, which src/usdb_plugin/protocol.py is generated from
├── scripts/             # Packaging, protocol generation and fixture recording
├── src/usdb_plugin/
│   ├── catalog/         # SQLite song catalog: sync with USDB and search
│   ├── download/        # Song folders: notes, audio and video through yt-dlp, images, meta tags
│   └── usdb/            # USDB client, page parser and accounts
└── tests/               # A fake Encore host, a fake USDB and recorded pages
```

### Releasing

Releases are cut with [release-please](https://github.com/googleapis/release-please), the same way as Encore's.

1. Pull requests are squash-merged with a conventional commit title (`fix: …`, `feat(download): …`, `feat!: …`); the
   **PR title** check enforces it and labels the PR for the release notes.
2. On every push to `main`, release-please keeps one release PR open ("chore: release x.y.z"). `fix:` bumps the
   patch, `feat:` the minor, and a breaking change the minor too while the plugin is below 1.0. The PR writes the
   notes into `CHANGELOG.md` and bumps the version in `pyproject.toml`, `plugin.toml` and `uv.lock`.
3. Merging it creates the release as a draft with its tag, and builds `usdb-<version>.zip` and its `.sha256` into it.
4. Try the zip in Encore, then publish the draft.

The build refuses a tag that disagrees with the version in the plugin's files, and the same sources always build the
same zip, byte for byte.

## Author

**Tim-Luca Lagmöller** ([@lagmoellertim](https://github.com/lagmoellertim))

## Donations / Sponsors

I'm part of the official GitHub Sponsors program where you can support me on a monthly basis.

<a href="https://github.com/sponsors/lagmoellertim" target="_blank"><img src="https://github.com/lagmoellertim/shared-repo-files/raw/main/github-sponsors-button.png" alt="GitHub Sponsors" height="35px" ></a>

You can also contribute by buying me a coffee (this is a one-time donation).

<a href="https://ko-fi.com/lagmoellertim" target="_blank"><img src="https://github.com/lagmoellertim/shared-repo-files/raw/main/kofi-sponsors-button.png" alt="Ko-Fi Sponsors" height="35px" ></a>

Thank you for your support!

## License

The code is licensed under the [MIT License](LICENSE).

Copyright © 2026-present, [Tim-Luca Lagmöller](https://github.com/lagmoellertim)

## Have fun :tada:
