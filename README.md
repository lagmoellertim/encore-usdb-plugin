# USDB Plugin for Encore

A song source plugin for [Encore](https://github.com/encore-karaoke/encore), the party karaoke game: it discovers songs on [USDB](https://usdb.animux.de) (the UltraStar community song database) and downloads them as complete, ready-to-sing UltraStar song folders.

## What It Does

- **Full Catalog in SQLite:** Maintains a local copy of USDB's song catalog in an SQLite database in the plugin's data directory. Updated incrementally on startup and every 6 hours, with a full sync every 3 days.
- **Fast Trigram Search:** Provides fuzzy searching across artist and title using SQLite's FTS5 trigram tokenizer, as well as sorting by newest, views, or rating.
- **Ready Song Folders:** Downloads songs directly into Encore's staging directory:
  - UltraStar `.txt` notes file with rewritten `#AUDIO` / `#MP3`, `#VIDEO`, `#COVER`, and `#BACKGROUND` headers.
  - Audio extracted and converted to OGG Vorbis (or MP3) using ffmpeg.
  - Video downloaded with yt-dlp matching your preferred resolution (1080p, 720p, or audio only).
  - High-resolution cover and background images from USDB or fanart.tv / custom URLs, with automatic cropping, rotation, resizing, and contrast adjustments.
  - Full support for USDB `#VIDEO` meta tags (`a=`, `v=`, `co=`, `bg=`, `preview=`, `medley=`, `p1=`, `p2=`, `tags=`).
- **Self-Updating Downloader:** Manages its own `yt-dlp` installation along with an embedded Deno JavaScript runtime inside the data directory, updating automatically once a day or immediately when encountering YouTube extractor issues.

## Requirements

### 1. Install uv

The plugin runs on Python 3.12 managed by [uv](https://docs.astral.sh/uv/). Encore invokes `uv` during setup and when starting the plugin. Make sure `uv` is installed and available in your system `PATH`:

- **macOS:**
  ```sh
  curl -LsSf https://astral.sh/uv/install.sh | sh
  # or with Homebrew:
  brew install uv
  ```

- **Linux:**
  ```sh
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```

- **Windows:**
  ```powershell
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  # or with winget:
  winget install --id=astral-sh.uv
  ```

Check your installation with `uv --version`.

### 2. ffmpeg

You do **not** need to install ffmpeg manually. Encore provides its own ffmpeg binary path to the plugin upon initialization (`tools.ffmpeg`), which the plugin uses for audio extraction and conversion.

## Installing in Encore

1. **Build the release package:**
   ```sh
   uv run scripts/package.py
   ```
   This generates `dist/usdb-<version>.zip`.

2. **Install the zip in Encore:**
   - Open Encore and navigate to **Settings › Plugins**.
   - Click **Install plugin** (requires a mouse or keyboard to choose the file).
   - Select the `usdb-<version>.zip` package file.
   - Once installed, toggle the plugin switch to turn it **On**.
   - Confirm the trust dialog. Encore will run the setup command (`uv sync --frozen --python-preference only-managed`) and start the plugin process.

## Accounts

USDB requires an account to view and download song data:

- **Automatic Account (Default):**
  You don't need to create an account by hand! If the **Username** and **Password** options are left empty, the plugin automatically registers a fresh USDB account on its first launch (`user-<random>` with a reserved `.invalid` e-mail address). The credentials are saved locally to `account.json` in the plugin data directory and reused on subsequent starts.
- **Your Own Account:**
  If you already have a USDB account, navigate to **Settings › Plugins › USDB**, enter your credentials under **Username** and **Password**, and save. The plugin will immediately switch to using your account.

## Cleanup

When you remove the plugin from **Settings › Plugins**, Encore terminates the process and deletes the plugin directory, its data directory (`plugin-data/usdb`), cache directory, and stored options.

Because `uv` keeps its managed Python environments and downloaded package caches in shared user directories, you can clean them up after removing the plugin:

```sh
# Remove cached packages and wheels
uv cache prune

# If no other application or project on your computer uses Python 3.12 via uv:
uv python uninstall 3.12
```
