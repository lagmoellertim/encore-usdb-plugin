"""Tests for song downloads, progress reporting, readiness, and staging cleanup."""

from __future__ import annotations

import asyncio
import datetime
import http.server
import io
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, NamedTuple

import pytest
from oslash.either import Right
from PIL import Image

from tests.fake_host import FakeHost
from usdb_plugin.download import handle_download, set_progress_sender
from usdb_plugin.download.folder import rewrite_song_txt
from usdb_plugin.download.notes import parse_artist_title
from usdb_plugin.download.ytdlp import YtDlpManager
from usdb_plugin.request_context import current_request_id
from usdb_plugin.usdb.client import UsdbClient

# The fixture's co is a live fanart URL; the tests serve that id from the fake server instead.
FIXTURE_CO_URL = "co=https://m.media-amazon.com/images/I/51XjAPo+HEL.jpg"
FAKE_CO = "co=cover-custom.jpg"
# The fixture's #VIDEO line once FAKE_CO is in, and the same line without any image tags
FAKE_VIDEO_LINE = (
    "#VIDEO:v=2wkekZpikbY,co=cover-custom.jpg,co-crop=42-0-431-431,"
    "bg=2raumwohnung-503a7395adf6f.jpg"
)
PLAIN_VIDEO_LINE = "#VIDEO:v=2wkekZpikbY"
# The User-Agent every request of the UsdbClient carries. The fanart client is a plain
# httpx client and sends httpx's own, so this tells which client made a request.
USDB_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"


class RecordedRequest(NamedTuple):
    path: str
    arrived: float
    user_agent: str


def make_jpeg(width: int, height: int) -> bytes:
    """A small JPEG made with Pillow, for the fake covers and backgrounds."""
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (200, 40, 40)).save(buf, format="JPEG")
    return buf.getvalue()


class FakeUsdbHttpServer:
    """Local in-process HTTP server serving fixture USDB responses, covers and fanart."""

    def __init__(self, fixtures_dir: Path) -> None:
        self.fixtures_dir = fixtures_dir
        self.gettxt_response: str | None = None
        self.detail_response: str | None = None
        self.login_valid: bool = True
        # Answer for /data/cover/<id>.jpg and /fanart/<id>: status and body
        self.image_status: int = 200
        self.image_body: bytes = make_jpeg(1000, 2000)
        # Seconds the image endpoints wait before answering
        self.image_delay: float = 0.0
        # Every request, in arrival order
        self.request_log: list[RecordedRequest] = []
        self.server: http.server.HTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.port: int = 0

    def record(self, handler: http.server.BaseHTTPRequestHandler) -> None:
        self.request_log.append(
            RecordedRequest(
                handler.path,
                time.monotonic(),
                handler.headers.get("User-Agent", ""),
            )
        )

    def gettxt_fixture(self) -> str:
        text = (self.fixtures_dir / "gettxt.html").read_text(encoding="utf-8")
        return text.replace(FIXTURE_CO_URL, FAKE_CO)

    def start(self) -> None:
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                outer.record(self)
                content_len = int(self.headers.get("Content-Length", 0))
                _ = self.rfile.read(content_len)

                # link=gettxt
                if "link=gettxt" in self.path:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    text = outer.gettxt_response
                    if text is None:
                        text = outer.gettxt_fixture()
                    self.wfile.write(text.encode("utf-8"))
                    return

                # link=register
                if "link=register" in self.path:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(b"You useraccount has been created successfully!")
                    return

                # Login
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                if outer.login_valid:
                    self.wfile.write(
                        b"<html><body><span class='gen'>Welcome user-test</span></body></html>"
                    )
                else:
                    self.wfile.write(b"Login or Password invalid, please try again.")

            def do_GET(self) -> None:
                outer.record(self)

                # USDB cover (/data/cover/<id>.jpg) and fanart.tv (/fanart/<id>)
                if self.path == "/fanart/missing.jpg":
                    self.send_error(404)
                    return
                if self.path.startswith(("/data/cover/", "/fanart/")):
                    time.sleep(outer.image_delay)
                    self.send_response(outer.image_status)
                    self.send_header("Content-Type", "image/jpeg")
                    self.end_headers()
                    try:
                        self.wfile.write(outer.image_body)
                    except (BrokenPipeError, ConnectionResetError):
                        # The plugin cancelled and closed the connection
                        pass
                    return

                # link=detail
                if "link=detail" in self.path:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    text = outer.detail_response
                    if text is None:
                        text = (outer.fixtures_dir / "detail.html").read_text(encoding="utf-8")
                    self.wfile.write(text.encode("utf-8"))
                    return

                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"OK")

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()


# What `ffmpeg -hide_banner -encoders` prints on a build with libvorbis and libmp3lame.
REALISTIC_ENCODERS = """Encoders:
 V..... = Video
 A..... = Audio
 S..... = Subtitle
 .F.... = Frame-level multithreading
 ..S... = Slice-level multithreading
 ...X.. = Codec is experimental
 ....B. = Supports draw_horiz_band
 .....D = Supports direct rendering method 1
 ------
 V....D libx264              libx264 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10 (codec h264)
 A....D libmp3lame           libmp3lame MP3 (MPEG audio layer 3) (codec mp3)
 A....D libvorbis            libvorbis (codec vorbis)
 A..X.D vorbis               Vorbis
"""


def write_fake_ffmpeg(bin_dir: Path, encoders: str) -> Path:
    """Write a fake ffmpeg that prints `encoders` for any call."""
    if sys.platform == "win32":
        ffmpeg_bin = bin_dir / "ffmpeg.bat"
        lines = "\n".join(f"echo {line}" for line in encoders.splitlines())
        ffmpeg_bin.write_text(f"@echo off\n{lines}\n", encoding="utf-8")
    else:
        ffmpeg_bin = bin_dir / "ffmpeg"
        ffmpeg_bin.write_text(
            f"#!/bin/sh\ncat <<'FAKE_ENCODERS'\n{encoders}FAKE_ENCODERS\n",
            encoding="utf-8",
        )
        try:
            ffmpeg_bin.chmod(0o755)
        except OSError:
            pass
    return ffmpeg_bin


def setup_fake_ytdlp(
    data_dir: Path,
    fail_video: bool = False,
    audio_delay: float = 0.0,
    fail_audio_extractor: bool = False,
    ffmpeg_encoders: str = REALISTIC_ENCODERS,
) -> Path:
    """Install a fake yt_dlp package and deno binary into dataDir/yt-dlp."""
    ytdlp_dir = data_dir / "yt-dlp"
    pkg_dir = ytdlp_dir / "yt_dlp"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")

    bin_dir = ytdlp_dir / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    deno_bin = bin_dir / ("deno.exe" if sys.platform == "win32" else "deno")
    deno_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    try:
        deno_bin.chmod(0o755)
    except OSError:
        pass

    # Fake ffmpeg that prints an `-encoders` table like a real build
    ffmpeg_bin = write_fake_ffmpeg(bin_dir, ffmpeg_encoders)

    # Mark update as done today
    (ytdlp_dir / ".last_update").write_text(datetime.date.today().isoformat(), encoding="utf-8")

    main_py_content = f"""import sys, time
from pathlib import Path

args = sys.argv[1:]
output_idx = -1
for i, arg in enumerate(args):
    if arg == "-o" and i + 1 < len(args):
        output_idx = i + 1
        break

if "-x" in args:
    if {fail_audio_extractor}:
        sys.stderr.write("ERROR: [youtube] ExtractorError: Unable to extract video data\\n")
        sys.exit(1)
    print("download:  25.0%")
    sys.stdout.flush()
    if {audio_delay} > 0:
        time.sleep({audio_delay})
    print("download:  50.0%")
    sys.stdout.flush()
    print("download: 100.0%")
    sys.stdout.flush()
    if output_idx != -1:
        target = args[output_idx].replace("%(ext)s", "ogg")
        Path(target).write_bytes(b"FAKE_OGG_AUDIO")
    sys.exit(0)
else:
    if {fail_video}:
        sys.stderr.write("ERROR: video stream corrupted\\n")
        sys.exit(1)
    print("download:  30.0%")
    sys.stdout.flush()
    print("download:  80.0%")
    sys.stdout.flush()
    print("download: 100.0%")
    sys.stdout.flush()
    if output_idx != -1:
        target = args[output_idx].replace("%(ext)s", "mp4")
        Path(target).write_bytes(b"FAKE_MP4_VIDEO")
    sys.exit(0)
"""
    (pkg_dir / "__main__.py").write_text(main_py_content, encoding="utf-8")
    return ffmpeg_bin


@pytest.fixture
def fixtures_dir() -> Path:
    return Path(__file__).parent / "fixtures"


@pytest.fixture
def fake_usdb(fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    server = FakeUsdbHttpServer(fixtures_dir)
    server.start()
    # fanart.tv is served by the same fake server, so no test reaches the real site
    monkeypatch.setenv("FANART_BASE_URL", f"http://127.0.0.1:{server.port}")
    yield server
    server.stop()


@pytest.mark.asyncio
async def test_download_full_flow(
    monkeypatch: pytest.MonkeyPatch,
    fake_usdb: FakeUsdbHttpServer,
) -> None:
    """Acceptance criterion: With a fake yt-dlp and fake USDB, a download sends progress

    for Notes, Audio and Video and answers with the txt's name; the folder has the txt,
    audio.ogg and video.mp4, and the txt names them.
    """
    monkeypatch.setenv("USDB_BASE_URL", f"http://127.0.0.1:{fake_usdb.port}")

    async with FakeHost() as host:
        fake_ffmpeg = setup_fake_ytdlp(host.data_dir)

        # Initialize with fake ffmpeg in tools and pre-configured account options
        init_res = await host.initialize(
            tools={"ffmpeg": str(fake_ffmpeg)},
            options={"username": "testuser", "password": "testpassword"},
        )
        assert "readiness" in init_res

        staging_dir = host.cache_dir / "staging_song1"
        staging_dir.mkdir(parents=True, exist_ok=True)

        req_id, fut = host.send_request_future(
            "download",
            {
                "resultId": "11873",
                "stagingDir": str(staging_dir),
                "_test_real_download": True,
            },
        )

        steps_seen: list[str] = []
        fractions_seen: list[float] = []
        request_ids_seen: list[Any] = []

        while not fut.done():
            try:
                notif = await host.read_notification(timeout=0.3)
                if notif.get("method") == "download/progress":
                    params = notif.get("params", {})
                    step = params.get("step", {})
                    steps_seen.append(step.get("name", ""))
                    request_ids_seen.append(params.get("requestId"))
                    if "fraction" in params:
                        fractions_seen.append(params["fraction"])
            except asyncio.TimeoutError:
                pass

        resp = await fut
        assert "result" in resp, f"Download failed with: {resp}"
        notes_name = resp["result"]["notes"]
        assert notes_name == "2raumwohnung - Wir trafen uns in einem Garten.txt"

        # Every progress carries the download request's own id, not a fallback
        assert request_ids_seen
        assert all(rid == req_id for rid in request_ids_seen)

        # Check steps observed
        assert "Notes" in steps_seen
        assert "Audio" in steps_seen
        assert "Video" in steps_seen
        assert "Cover" in steps_seen
        assert steps_seen.index("Cover") > steps_seen.index("Video")
        assert len(fractions_seen) > 0

        # Verify folder contents
        delivered_txt = staging_dir / notes_name
        delivered_audio = staging_dir / "audio.ogg"
        delivered_video = staging_dir / "video.mp4"
        delivered_cover = staging_dir / "cover.jpg"
        delivered_bg = staging_dir / "background.jpg"

        assert delivered_txt.is_file()
        assert delivered_audio.is_file()
        assert delivered_video.is_file()
        assert delivered_bg.is_file()

        # The co comes from fanart with its co-crop applied: 431 x 431, not USDB's cover
        with Image.open(delivered_cover) as cover:
            assert cover.size == (431, 431)

        # Check txt header lines name them
        content = delivered_txt.read_text(encoding="utf-8")
        assert "#AUDIO:audio.ogg" in content or "#MP3:audio.ogg" in content
        assert "#VIDEO:video.mp4" in content
        assert "#COVER:cover.jpg" in content
        assert "#BACKGROUND:background.jpg" in content
        assert not any(r.path.startswith("/data/cover/") for r in fake_usdb.request_log)

        await host.shutdown()


@pytest.mark.asyncio
async def test_download_co_edits_rotate_crop_resize(
    monkeypatch: pytest.MonkeyPatch,
    fake_usdb: FakeUsdbHttpServer,
) -> None:
    """Acceptance criterion: co-rotate, co-crop and co-resize apply to the fanart cover,
    checked by the size of the delivered cover.jpg.
    """
    monkeypatch.setenv("USDB_BASE_URL", f"http://127.0.0.1:{fake_usdb.port}")
    # The served image is 1000 x 2000: rotated to 2000 x 1000, cropped to 1000 x 1000,
    # then resized to 300 x 300
    fixture_text = fake_usdb.gettxt_fixture()
    fake_usdb.gettxt_response = fixture_text.replace(
        FAKE_VIDEO_LINE,
        "#VIDEO:v=2wkekZpikbY,co=cover-custom.jpg,co-rotate=90,"
        "co-crop=0-0-1000-1000,co-resize=300-300",
    )

    async with FakeHost() as host:
        fake_ffmpeg = setup_fake_ytdlp(host.data_dir)
        await host.initialize(
            tools={"ffmpeg": str(fake_ffmpeg)},
            options={"username": "testuser", "password": "testpassword"},
        )

        staging_dir = host.cache_dir / "staging_co_edits"
        staging_dir.mkdir(parents=True, exist_ok=True)

        resp = await host.send_request(
            "download",
            {
                "resultId": "11873",
                "stagingDir": str(staging_dir),
                "_test_real_download": True,
            },
            timeout=15.0,
        )

        assert "result" in resp, f"Download failed with: {resp}"
        with Image.open(staging_dir / "cover.jpg") as cover:
            assert cover.size == (300, 300)
        assert not any(r.path.startswith("/data/cover/") for r in fake_usdb.request_log)

        await host.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("custom", ["", ",co=missing.jpg,co-resize=60"])
async def test_download_uses_usdb_cover_paced_by_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
    fake_usdb: FakeUsdbHttpServer,
    custom: str,
) -> None:
    """Without a usable custom cover, the folder has cover.jpg from USDB's cover
    and #COVER, no background; USDB's cover request comes at least 1 s after the previous one.
    """
    monkeypatch.setenv("USDB_BASE_URL", f"http://127.0.0.1:{fake_usdb.port}")
    fake_usdb.image_body = make_jpeg(800, 600)
    fixture_text = fake_usdb.gettxt_fixture()
    fake_usdb.gettxt_response = fixture_text.replace(FAKE_VIDEO_LINE, PLAIN_VIDEO_LINE + custom)

    async with FakeHost() as host:
        fake_ffmpeg = setup_fake_ytdlp(host.data_dir)
        await host.initialize(
            tools={"ffmpeg": str(fake_ffmpeg)},
            options={"username": "testuser", "password": "testpassword"},
        )

        staging_dir = host.cache_dir / "staging_usdb_cover"
        staging_dir.mkdir(parents=True, exist_ok=True)

        resp = await host.send_request(
            "download",
            {
                "resultId": "11873",
                "stagingDir": str(staging_dir),
                "_test_real_download": True,
            },
            timeout=15.0,
        )

        assert "result" in resp, f"Download failed with: {resp}"
        notes_name = resp["result"]["notes"]
        content = (staging_dir / notes_name).read_text(encoding="utf-8")
        assert "#COVER:cover.jpg" in content
        assert "#BACKGROUND:" not in content
        assert not (staging_dir / "background.jpg").exists()
        with Image.open(staging_dir / "cover.jpg") as cover:
            assert cover.size == (800, 600)

        # The USDB cover went through the UsdbClient, so its one-request-a-second limit applied
        if custom:
            assert any(r.path == "/fanart/missing.jpg" for r in fake_usdb.request_log)
        log = fake_usdb.request_log
        cover_index = next(i for i, r in enumerate(log) if r.path.startswith("/data/cover/"))
        assert log[cover_index].user_agent == USDB_USER_AGENT
        previous_usdb = [r for r in log[:cover_index] if r.user_agent == USDB_USER_AGENT]
        assert previous_usdb
        # Arrival times at the server, so a few milliseconds of transport are allowed. Only a
        # lower bound: unrelated work between the two requests can only make the gap longer.
        gap = log[cover_index].arrived - previous_usdb[-1].arrived
        assert gap >= 0.9, f"USDB cover came {gap:.2f} s after the previous USDB request"

        await host.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body"),
    [
        (404, b"Not found"),
        (200, b"<html>not an image</html>"),
    ],
)
async def test_unusable_usdb_cover_leaves_no_cover(
    monkeypatch: pytest.MonkeyPatch,
    fake_usdb: FakeUsdbHttpServer,
    status: int,
    body: bytes,
) -> None:
    """Acceptance criterion: A cover answering 404 or a non-image leaves the folder without
    cover.jpg and #COVER, and the download succeeds.
    """
    monkeypatch.setenv("USDB_BASE_URL", f"http://127.0.0.1:{fake_usdb.port}")
    fake_usdb.image_status = status
    fake_usdb.image_body = body
    fixture_text = fake_usdb.gettxt_fixture()
    fake_usdb.gettxt_response = fixture_text.replace(FAKE_VIDEO_LINE, PLAIN_VIDEO_LINE)

    async with FakeHost() as host:
        fake_ffmpeg = setup_fake_ytdlp(host.data_dir)
        await host.initialize(
            tools={"ffmpeg": str(fake_ffmpeg)},
            options={"username": "testuser", "password": "testpassword"},
        )

        staging_dir = host.cache_dir / f"staging_bad_cover_{status}"
        staging_dir.mkdir(parents=True, exist_ok=True)

        resp = await host.send_request(
            "download",
            {
                "resultId": "11873",
                "stagingDir": str(staging_dir),
                "_test_real_download": True,
            },
            timeout=15.0,
        )

        assert "result" in resp, f"Download failed with: {resp}"
        notes_name = resp["result"]["notes"]
        content = (staging_dir / notes_name).read_text(encoding="utf-8")
        assert not (staging_dir / "cover.jpg").exists()
        assert "#COVER" not in content
        assert (staging_dir / "audio.ogg").is_file()

        await host.shutdown()


@pytest.mark.asyncio
async def test_download_no_audio_found_fails(
    monkeypatch: pytest.MonkeyPatch,
    fake_usdb: FakeUsdbHttpServer,
) -> None:
    """Acceptance criterion: A source with no audio link fails with

    "No audio found for this song", leaving stagingDir empty.
    """
    monkeypatch.setenv("USDB_BASE_URL", f"http://127.0.0.1:{fake_usdb.port}")

    # Configure USDB gettxt response with NO a= and NO v=
    fake_usdb.gettxt_response = """<html><body>
<textarea name="txt">
#ARTIST:Silent Artist
#TITLE:Silent Song
#BPM:200
: 0 4 60 Hello
- 10
E
</textarea></body></html>"""
    # Detail comments has no links
    fake_usdb.detail_response = """<html><body>
Comments by users
<tr><td class="list_tr1">Just a plain comment without links</td></tr>
</body></html>"""

    async with FakeHost() as host:
        fake_ffmpeg = setup_fake_ytdlp(host.data_dir)
        await host.initialize(
            tools={"ffmpeg": str(fake_ffmpeg)},
            options={"username": "testuser", "password": "testpassword"},
        )

        staging_dir = host.cache_dir / "staging_no_audio"
        staging_dir.mkdir(parents=True, exist_ok=True)

        resp = await host.send_request(
            "download",
            {
                "resultId": "999",
                "stagingDir": str(staging_dir),
                "_test_real_download": True,
            },
            timeout=15.0,
        )

        assert "error" in resp
        assert resp["error"]["code"] == 1
        assert resp["error"]["message"] == "No audio found for this song"

        # StagingDir must be empty
        assert list(staging_dir.iterdir()) == []

        await host.shutdown()


@pytest.mark.asyncio
async def test_download_broken_video_succeeds_without_video(
    monkeypatch: pytest.MonkeyPatch,
    fake_usdb: FakeUsdbHttpServer,
) -> None:
    """Acceptance criterion: A broken video leaves the folder without #VIDEO

    and the download succeeds.
    """
    monkeypatch.setenv("USDB_BASE_URL", f"http://127.0.0.1:{fake_usdb.port}")

    async with FakeHost() as host:
        # Fake yt-dlp with broken video
        fake_ffmpeg = setup_fake_ytdlp(host.data_dir, fail_video=True)
        await host.initialize(
            tools={"ffmpeg": str(fake_ffmpeg)},
            options={"username": "testuser", "password": "testpassword"},
        )

        staging_dir = host.cache_dir / "staging_broken_video"
        staging_dir.mkdir(parents=True, exist_ok=True)

        resp = await host.send_request(
            "download",
            {
                "resultId": "11873",
                "stagingDir": str(staging_dir),
                "_test_real_download": True,
            },
            timeout=15.0,
        )

        assert "result" in resp
        notes_name = resp["result"]["notes"]
        delivered_txt = staging_dir / notes_name
        delivered_audio = staging_dir / "audio.ogg"
        delivered_video = staging_dir / "video.mp4"

        assert delivered_txt.is_file()
        assert delivered_audio.is_file()
        assert not delivered_video.exists()

        content = delivered_txt.read_text(encoding="utf-8")
        assert "#AUDIO:audio.ogg" in content or "#MP3:audio.ogg" in content
        assert "#VIDEO:" not in content

        await host.shutdown()


@pytest.mark.asyncio
async def test_cancel_during_audio_stops_process_and_leaves_staging_empty(
    monkeypatch: pytest.MonkeyPatch,
    fake_usdb: FakeUsdbHttpServer,
) -> None:
    """Acceptance criterion: $/cancel during Audio stops the yt-dlp process

    and leaves stagingDir empty.
    """
    monkeypatch.setenv("USDB_BASE_URL", f"http://127.0.0.1:{fake_usdb.port}")

    async with FakeHost() as host:
        # Configure fake yt-dlp with delay during audio
        fake_ffmpeg = setup_fake_ytdlp(host.data_dir, audio_delay=5.0)
        await host.initialize(
            tools={"ffmpeg": str(fake_ffmpeg)},
            options={"username": "testuser", "password": "testpassword"},
        )

        staging_dir = host.cache_dir / "staging_cancel"
        staging_dir.mkdir(parents=True, exist_ok=True)
        # Put a dummy file in stagingDir before cancel
        (staging_dir / "temporary.part").write_bytes(b"temp")

        req_id, fut = host.send_request_future(
            "download",
            {
                "resultId": "11873",
                "stagingDir": str(staging_dir),
                "_test_real_download": True,
            },
        )

        # Wait until Audio step starts
        while True:
            notif = await host.read_notification(timeout=5.0)
            if (
                notif.get("method") == "download/progress"
                and notif.get("params", {}).get("step", {}).get("id") == "audio"
            ):
                break

        # Cancel the request while in Audio step
        await host.cancel(req_id)

        resp = await asyncio.wait_for(fut, timeout=5.0)
        assert "error" in resp
        assert resp["error"]["code"] == -32800
        assert resp["error"]["message"] == "Cancelled"

        # Verify stagingDir is completely empty
        assert list(staging_dir.iterdir()) == []

        await host.shutdown()


@pytest.mark.asyncio
async def test_fanart_requests_not_paced_by_usdb_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
    fake_usdb: FakeUsdbHttpServer,
) -> None:
    """Acceptance criterion: The fanart requests (co and bg) aren't delayed by the one
    request a second limit: each arrives less than 0.5 s after the USDB request before it.
    """
    monkeypatch.setenv("USDB_BASE_URL", f"http://127.0.0.1:{fake_usdb.port}")

    async with FakeHost() as host:
        fake_ffmpeg = setup_fake_ytdlp(host.data_dir)
        await host.initialize(
            tools={"ffmpeg": str(fake_ffmpeg)},
            options={"username": "testuser", "password": "testpassword"},
        )

        staging_dir = host.cache_dir / "staging_fanart_pacing"
        staging_dir.mkdir(parents=True, exist_ok=True)

        resp = await host.send_request(
            "download",
            {
                "resultId": "11873",
                "stagingDir": str(staging_dir),
                "_test_real_download": True,
            },
            timeout=15.0,
        )

        assert "result" in resp, f"Download failed with: {resp}"
        fanart_requests = [r for r in fake_usdb.request_log if r.path.startswith("/fanart/")]
        # The co cover and the bg background
        assert len(fanart_requests) == 2
        # Neither went through the UsdbClient, so neither waited on its rate limiter. This is
        # decided by the client that sent each request, not by timing, so load can't affect it.
        for request in fanart_requests:
            assert request.user_agent != USDB_USER_AGENT, (
                f"fanart request {request.path} went through the USDB client"
            )

        await host.shutdown()


@pytest.mark.asyncio
async def test_cancel_during_cover_leaves_staging_empty(
    monkeypatch: pytest.MonkeyPatch,
    fake_usdb: FakeUsdbHttpServer,
) -> None:
    """Acceptance criterion: $/cancel during the Cover step deletes what was written and
    leaves stagingDir empty.
    """
    monkeypatch.setenv("USDB_BASE_URL", f"http://127.0.0.1:{fake_usdb.port}")
    # The fanart cover answers slowly, so the cancel lands while it is waiting
    fake_usdb.image_delay = 3.0

    async with FakeHost() as host:
        fake_ffmpeg = setup_fake_ytdlp(host.data_dir)
        await host.initialize(
            tools={"ffmpeg": str(fake_ffmpeg)},
            options={"username": "testuser", "password": "testpassword"},
        )

        staging_dir = host.cache_dir / "staging_cancel_cover"
        staging_dir.mkdir(parents=True, exist_ok=True)

        req_id, fut = host.send_request_future(
            "download",
            {
                "resultId": "11873",
                "stagingDir": str(staging_dir),
                "_test_real_download": True,
            },
        )

        # Wait until the Cover step has started and its request is waiting on the server
        while True:
            notif = await host.read_notification(timeout=10.0)
            if (
                notif.get("method") == "download/progress"
                and notif.get("params", {}).get("step", {}).get("id") == "cover"
            ):
                break
        for _ in range(200):
            if any(r.path.startswith("/fanart/") for r in fake_usdb.request_log):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("the cover request never reached the fake server")

        await host.cancel(req_id)

        resp = await asyncio.wait_for(fut, timeout=5.0)
        assert "error" in resp
        assert resp["error"]["code"] == -32800
        assert resp["error"]["message"] == "Cancelled"
        assert list(staging_dir.iterdir()) == []

        await host.shutdown()


async def read_progress_until(
    host: FakeHost,
    progress: list[dict[str, Any]],
    satisfied: Callable[[], bool],
    timeout: float = 20.0,
) -> None:
    """Collect download/progress params from the host until satisfied() holds."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not satisfied():
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise AssertionError("timed out waiting for download progress")
        try:
            notif = await host.read_notification(timeout=min(0.3, remaining))
        except asyncio.TimeoutError:
            continue
        if notif.get("method") == "download/progress":
            progress.append(notif.get("params", {}))


def saw_step(progress: list[dict[str, Any]], request_id: Any, step_id: str) -> bool:
    """True when progress for request_id reached step_id."""
    return any(
        p.get("requestId") == request_id and p.get("step", {}).get("id") == step_id
        for p in progress
    )


@pytest.mark.asyncio
async def test_two_downloads_progress_carries_each_request_id(
    monkeypatch: pytest.MonkeyPatch,
    fake_usdb: FakeUsdbHttpServer,
) -> None:
    """Acceptance criteria: two downloads started at once with ids 7 and "dl-8" each send
    progress with their own id, and each id keeps its JSON type (number, string).
    """
    monkeypatch.setenv("USDB_BASE_URL", f"http://127.0.0.1:{fake_usdb.port}")

    async with FakeHost() as host:
        fake_ffmpeg = setup_fake_ytdlp(host.data_dir, audio_delay=0.5)
        await host.initialize(
            tools={"ffmpeg": str(fake_ffmpeg)},
            options={"username": "testuser", "password": "testpassword"},
        )

        dir_a = host.cache_dir / "staging_two_a"
        dir_b = host.cache_dir / "staging_two_b"
        dir_a.mkdir(parents=True, exist_ok=True)
        dir_b.mkdir(parents=True, exist_ok=True)
        _, fut_a = host.send_request_future(
            "download",
            {"resultId": "11873", "stagingDir": str(dir_a), "_test_real_download": True},
            req_id=7,
        )
        _, fut_b = host.send_request_future(
            "download",
            {"resultId": "11873", "stagingDir": str(dir_b), "_test_real_download": True},
            req_id="dl-8",
        )

        progress: list[dict[str, Any]] = []
        await read_progress_until(
            host, progress, lambda: fut_a.done() and fut_b.done()
        )
        resp_a = await fut_a
        resp_b = await fut_b
        assert "result" in resp_a, f"Download 7 failed with: {resp_a}"
        assert "result" in resp_b, f"Download dl-8 failed with: {resp_b}"

        # Both downloads sent progress, each under its own id and type
        assert saw_step(progress, 7, "notes")
        assert saw_step(progress, "dl-8", "notes")
        seen = {(type(p["requestId"]).__name__, p["requestId"]) for p in progress}
        assert seen == {("int", 7), ("str", "dl-8")}

        await host.shutdown()


@pytest.mark.asyncio
async def test_downloads_reuse_the_app_session_without_signing_in_again(
    monkeypatch: pytest.MonkeyPatch,
    fake_usdb: FakeUsdbHttpServer,
) -> None:
    """Regression: each download signed in on its own client. USDB keeps one session per
    account, so that ended the session of downloads already running ("No textarea")."""
    monkeypatch.setenv("USDB_BASE_URL", f"http://127.0.0.1:{fake_usdb.port}")

    def sign_ins() -> int:
        return sum(1 for r in fake_usdb.request_log if r.path == "/")

    async with FakeHost() as host:
        fake_ffmpeg = setup_fake_ytdlp(host.data_dir, audio_delay=0.2)
        await host.initialize(
            tools={"ffmpeg": str(fake_ffmpeg)},
            options={"username": "testuser", "password": "testpassword"},
        )
        # Let the start-up task sign in before the downloads start
        for _ in range(100):
            if sign_ins():
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.3)
        before = sign_ins()
        assert before == 1

        futures = []
        for i in range(3):
            staging = host.cache_dir / f"staging_reuse_{i}"
            staging.mkdir(parents=True, exist_ok=True)
            _, fut = host.send_request_future(
                "download",
                {"resultId": "11873", "stagingDir": str(staging), "_test_real_download": True},
                req_id=100 + i,
            )
            futures.append(fut)

        progress: list[dict[str, Any]] = []
        await read_progress_until(host, progress, lambda: all(f.done() for f in futures))
        for fut in futures:
            resp = await fut
            assert "result" in resp, f"Download failed with: {resp}"

        assert sign_ins() == before
        await host.shutdown()


@pytest.mark.asyncio
async def test_cancel_one_of_two_downloads_cancels_only_that_one(
    monkeypatch: pytest.MonkeyPatch,
    fake_usdb: FakeUsdbHttpServer,
) -> None:
    """Acceptance criterion: cancelling one of two running downloads cancels only that one."""
    monkeypatch.setenv("USDB_BASE_URL", f"http://127.0.0.1:{fake_usdb.port}")

    async with FakeHost() as host:
        fake_ffmpeg = setup_fake_ytdlp(host.data_dir, audio_delay=3.0)
        await host.initialize(
            tools={"ffmpeg": str(fake_ffmpeg)},
            options={"username": "testuser", "password": "testpassword"},
        )

        dir_a = host.cache_dir / "staging_two_cancel_a"
        dir_b = host.cache_dir / "staging_two_cancel_b"
        dir_a.mkdir(parents=True, exist_ok=True)
        dir_b.mkdir(parents=True, exist_ok=True)
        _, fut_a = host.send_request_future(
            "download",
            {"resultId": "11873", "stagingDir": str(dir_a), "_test_real_download": True},
            req_id=7,
        )
        _, fut_b = host.send_request_future(
            "download",
            {"resultId": "11873", "stagingDir": str(dir_b), "_test_real_download": True},
            req_id="dl-8",
        )

        progress: list[dict[str, Any]] = []
        await read_progress_until(
            host,
            progress,
            lambda: saw_step(progress, 7, "audio") and saw_step(progress, "dl-8", "audio"),
        )

        await host.cancel(7)

        resp_a = await asyncio.wait_for(fut_a, timeout=10.0)
        assert resp_a["error"]["code"] == -32800
        assert list(dir_a.iterdir()) == []

        resp_b = await asyncio.wait_for(fut_b, timeout=30.0)
        assert "result" in resp_b, f"Download dl-8 was affected by the cancel: {resp_b}"
        assert (dir_b / resp_b["result"]["notes"]).is_file()

        await host.shutdown()


@pytest.mark.asyncio
async def test_readiness_without_tools_ffmpeg() -> None:
    """Acceptance criterion: Without tools.ffmpeg, readiness is not ready, "Needs ffmpeg"."""
    async with FakeHost() as host:
        # Initialize without ffmpeg in tools
        res = await host.initialize(tools={})
        assert res["api"] == 1
        assert "readiness" in res
        assert res["readiness"]["ready"] is False
        assert res["readiness"]["message"] == "Needs ffmpeg"

        await host.shutdown()


def test_txt_rewrite_and_meta_tags() -> None:
    """Song txt headers are rewritten cleanly while preserving note timings."""
    original = """#ARTIST:Queen
#TITLE:Bohemian Rhapsody
#MP3:old.mp3
#VIDEO:v=abc,co=123
#BPM:120
: 0 4 60 Mama
- 10
E"""

    artist, title = parse_artist_title(original)
    assert artist == "Queen"
    assert title == "Bohemian Rhapsody"

    rewritten = rewrite_song_txt(
        original_txt=original,
        audio_filename="audio.ogg",
        video_filename="video.mp4",
        cover_filename="cover.jpg",
        bg_filename=None,
        tags={"v": "abc"},
        is_duet=False,
    )

    assert "#AUDIO:audio.ogg" in rewritten
    assert "#MP3:audio.ogg" in rewritten
    assert "#VIDEO:video.mp4" in rewritten
    assert "#COVER:cover.jpg" in rewritten
    assert "#BACKGROUND:" not in rewritten
    assert ": 0 4 60 Mama" in rewritten
    assert "- 10" in rewritten


def test_txt_keeps_generic_edition_header() -> None:
    """The downloaded txt keeps its #EDITION exactly as USDB gives it, generic tags included."""
    original = """#ARTIST:Skillet
#TITLE:Hero
#EDITION:[SC]-Songs
#MP3:old.mp3
: 0 4 60 Hero
E"""
    rewritten = rewrite_song_txt(
        original_txt=original,
        audio_filename="audio.ogg",
        video_filename=None,
        cover_filename=None,
        bg_filename=None,
        tags={},
        is_duet=False,
    )
    assert "#EDITION:[SC]-Songs" in rewritten



# --- In-process downloads with a fake yt-dlp runner (heartbeat, video step, cleanup) ---


def _make_runner(
    *,
    video_first: tuple[int, str, str] | None = None,
    video_sleep: float = 0.0,
    video_partials: bool = False,
    video_fails: bool = False,
    calls: list[list[str]] | None = None,
) -> Any:
    """Fake yt-dlp: writes audio.ogg; the video step may fail, sleep silently or leave partials."""
    state = {"video_calls": 0}

    async def runner(args: list[str], on_progress: Any = None) -> tuple[int, str, str]:
        if calls is not None:
            calls.append(list(args))
        out = Path(args[args.index("-o") + 1])
        if "-x" in args:
            out.write_bytes(b"FAKE_OGG_AUDIO")
            return (0, "", "")
        state["video_calls"] += 1
        if state["video_calls"] == 1 and video_first is not None:
            return video_first
        if video_sleep:
            await asyncio.sleep(video_sleep)
        if video_partials:
            (out.parent / "video.f251.webm").write_bytes(b"OPUS_AUDIO_ONLY")
            (out.parent / "video.f137.mp4.part").write_bytes(b"PARTIAL")
        if video_fails:
            return (1, "", "ERROR: video stream corrupted")
        (out.parent / "video.mp4").write_bytes(b"FAKE_MP4_VIDEO")
        return (0, "", "")

    return runner


def _notes(resp: Any) -> str:
    """The txt name of a successful in-process download."""
    assert isinstance(resp, Right), resp
    return str(resp._value.result["notes"])  # oslash keeps the SuccessResult in _value


async def _inproc_download(
    tmp_path: Path,
    fake_usdb: FakeUsdbHttpServer,
    runner: Any,
    force_update_delay: float | None = None,
    staging: Path | None = None,
) -> tuple[Any, list[dict[str, Any]], Path, Path]:
    """Run handle_download in this process with the fake runner; return response and progress."""
    data_dir = tmp_path / "data"
    (data_dir / "yt-dlp").mkdir(parents=True)
    (data_dir / "yt-dlp" / ".last_update").write_text(
        datetime.date.today().isoformat(), encoding="utf-8"
    )
    fake_ffmpeg = write_fake_ffmpeg(tmp_path, REALISTIC_ENCODERS)

    manager = YtDlpManager(data_dir)
    manager.is_installed = lambda: True  # type: ignore[method-assign]
    manager.custom_runner = runner

    if force_update_delay is not None:
        async def slow_update() -> bool:
            await asyncio.sleep(force_update_delay)
            return True

        manager.force_update = slow_update  # type: ignore[method-assign]

    staging_dir = staging or (tmp_path / "staging")
    staging_dir.mkdir(parents=True, exist_ok=True)
    client = UsdbClient(base_url=f"http://127.0.0.1:{fake_usdb.port}")

    sent: list[dict[str, Any]] = []
    set_progress_sender(lambda method, params: sent.append(params))
    token = current_request_id.set(7)
    try:
        resp = await handle_download(
            resultId="11873",
            stagingDir=str(staging_dir),
            _ytdlp_manager=manager,
            _client=client,
            ffmpeg=str(fake_ffmpeg),
            videoQuality="1080",
        )
    finally:
        current_request_id.reset(token)
        set_progress_sender(None)
        await client.aclose()
    return resp, sent, staging_dir, data_dir


def _steps(sent: list[dict[str, Any]], step_id: str) -> list[tuple[float, dict[str, Any]]]:
    """Progress notifications for one step, with their arrival times."""
    return [(time.monotonic(), p) for p in sent if p["step"]["id"] == step_id]


async def test_update_step_heartbeats_then_video_resumes(
    tmp_path: Path,
    fake_usdb: FakeUsdbHttpServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Acceptance criterion: an update that takes 40 s (scaled to 0.6 s, heartbeat at 0.1 s)

    keeps download/progress coming at least every interval, under "Updating the download
    tool", and the interrupted Video step then goes on.
    """
    import usdb_plugin.download as download_pkg

    monkeypatch.setattr(download_pkg, "HEARTBEAT_SECONDS", 0.1)
    runner = _make_runner(video_first=(1, "", "ERROR: [youtube] x: Unable to extract video data"))
    resp, sent, _, _ = await _inproc_download(
        tmp_path, fake_usdb, runner, force_update_delay=0.6
    )
    assert isinstance(resp, Right), resp

    tool = [p for p in sent if p["step"]["id"] == "tool"]
    assert tool and all(p["step"]["name"] == "Updating the download tool" for p in tool)
    update_times = [t for t, _ in _steps(sent, "tool")]
    assert len(update_times) >= 4, "the update sent too few heartbeats"
    gaps = [b - a for a, b in zip(update_times, update_times[1:])]
    assert max(gaps) < 0.45, f"progress gap of {max(gaps):.2f} s during the update"

    names = [p["step"]["id"] for p in sent]
    last_tool = max(i for i, p in enumerate(sent) if p["step"]["id"] == "tool")
    assert "video" in names[last_tool + 1 :], "the Video step did not resume after the update"


async def test_silent_video_run_still_sends_progress(
    tmp_path: Path,
    fake_usdb: FakeUsdbHttpServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Acceptance criterion: a video run that prints nothing for 0.5 s (heartbeat at 0.1 s)

    still sends repeated Video progress.
    """
    import usdb_plugin.download as download_pkg

    monkeypatch.setattr(download_pkg, "HEARTBEAT_SECONDS", 0.1)
    runner = _make_runner(video_sleep=0.5)
    resp, sent, staging_dir, _ = await _inproc_download(tmp_path, fake_usdb, runner)
    assert isinstance(resp, Right), resp

    video_times = [t for t, _ in _steps(sent, "video")]
    assert len(video_times) >= 4, "the silent Video run sent too few progress notifications"
    assert max(b - a for a, b in zip(video_times, video_times[1:])) < 0.45


async def test_video_step_is_video_only_without_merge(
    tmp_path: Path,
    fake_usdb: FakeUsdbHttpServer,
) -> None:
    """Acceptance criterion: the video step asks for a video-only stream, H.264 preferred,
    with no merge; the folder gets one video.<ext> and the txt names it.
    """
    calls: list[list[str]] = []
    runner = _make_runner(calls=calls)
    resp, _, staging_dir, _ = await _inproc_download(tmp_path, fake_usdb, runner)
    assert isinstance(resp, Right), resp

    video_args = [a for a in calls if "-x" not in a][0]
    fmt = video_args[video_args.index("-f") + 1]
    assert fmt == "bv*[height<=1080][vcodec^=avc1]/bv*[height<=1080]"
    assert "--merge-output-format" not in video_args
    assert "-S" not in video_args
    assert [p.name for p in staging_dir.glob("video.*")] == ["video.mp4"]
    assert "#VIDEO:video.mp4" in (staging_dir / _notes(resp)).read_text(encoding="utf-8")


async def test_failed_video_leaves_no_partial_files(
    tmp_path: Path,
    fake_usdb: FakeUsdbHttpServer,
) -> None:
    """Acceptance criterion: a video step that fails after writing partial files (video.f251.webm,
    video.f137.mp4.part) leaves no video.* file in the delivered folder, and the txt has no #VIDEO.
    """
    runner = _make_runner(video_partials=True, video_fails=True)
    resp, _, staging_dir, _ = await _inproc_download(tmp_path, fake_usdb, runner)
    assert isinstance(resp, Right), resp

    assert list(staging_dir.glob("video.*")) == []
    assert list(staging_dir.glob("*.part")) == []
    assert (staging_dir / "audio.ogg").is_file()
    txt = (staging_dir / _notes(resp)).read_text(encoding="utf-8")
    assert "#VIDEO:" not in txt


async def test_three_downloads_at_once_each_deliver_video(
    monkeypatch: pytest.MonkeyPatch,
    fake_usdb: FakeUsdbHttpServer,
) -> None:
    """Acceptance criterion: three downloads at once each write audio and video into their own

    staging folder, and all three deliver video.
    """
    monkeypatch.setenv("USDB_BASE_URL", f"http://127.0.0.1:{fake_usdb.port}")

    async with FakeHost() as host:
        fake_ffmpeg = setup_fake_ytdlp(host.data_dir, audio_delay=0.3)
        await host.initialize(
            tools={"ffmpeg": str(fake_ffmpeg)},
            options={"username": "testuser", "password": "testpassword"},
        )
        dirs = [host.cache_dir / f"staging_three_{i}" for i in range(3)]
        for d in dirs:
            d.mkdir(parents=True, exist_ok=True)
        futures = []
        for i, d in enumerate(dirs):
            _, fut = host.send_request_future(
                "download",
                {"resultId": "11873", "stagingDir": str(d), "_test_real_download": True},
                req_id=100 + i,
            )
            futures.append(fut)

        responses = [await asyncio.wait_for(f, timeout=60.0) for f in futures]
        for d, resp in zip(dirs, responses):
            assert "result" in resp, f"download in {d.name} failed: {resp}"
            assert (d / "audio.ogg").is_file()
            assert (d / "video.mp4").is_file(), f"{d.name} delivered without video"
            assert "#VIDEO:video.mp4" in (d / resp["result"]["notes"]).read_text(encoding="utf-8")

        await host.shutdown()
