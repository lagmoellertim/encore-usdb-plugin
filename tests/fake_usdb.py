"""Fake USDB HTTP server serving recorded fixtures for integration tests."""

from __future__ import annotations

import http.server
import threading
import urllib.parse
from pathlib import Path
from typing import Any

# The fixture's co is a live fanart URL; the fake serves it from /fanart/ instead
FIXTURE_CO_URL = "co=https://m.media-amazon.com/images/I/51XjAPo+HEL.jpg"
FAKE_CO = "co=cover-custom.jpg"


class FakeUsdbServer:
    """Local in-process HTTP server serving fixture USDB responses."""

    def __init__(self, fixtures_dir: Path | None = None) -> None:
        self.fixtures_dir = fixtures_dir or (Path(__file__).parent / "fixtures")
        self.server: http.server.HTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.port: int = 0
        self.error_mode: bool = False
        self.login_valid: bool = True
        self.register_taken: bool = False
        self.song_not_found: bool = False
        self.registered_users: dict[str, str] = {}
        self.requests_log: list[tuple[str, str, dict[str, list[str]]]] = []

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                parsed_url = urllib.parse.urlparse(self.path)
                query = urllib.parse.parse_qs(parsed_url.query)
                outer.requests_log.append(("GET", parsed_url.path, query))

                if outer.error_mode:
                    self.send_response(503)
                    self.send_header("Content-Type", "text/plain")
                    self.end_headers()
                    self.wfile.write(b"Service Unavailable")
                    return

                # Detail page
                if "link=detail" in parsed_url.query or query.get("link") == ["detail"]:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    text = (outer.fixtures_dir / "detail.html").read_text(encoding="utf-8")
                    self.wfile.write(text.encode("utf-8"))
                    return

                # Dummy cover image (USDB cover, and fanart.tv covers and backgrounds)
                if parsed_url.path.startswith(("/data/cover/", "/fanart/")):
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.end_headers()
                    self.wfile.write(
                        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
                        b"\xff\xdb\x00C\x00\x08\x06\x06\x07\x06\x05\x08\x07\x07\x07\t\t\x08\n\x0c"
                        b"\x14\r\x0c\x0b\x0b\x0c\x19\x12\x13\x0f\x14\x1d\x1a\x1f\x1e\x1d\x1a\x1c"
                        b"\x1c $.' \",#\x1c\x1c(7),01444\x1f'9=82<.342\xff\xc0\x00\x0b\x08\x00\x01"
                        b"\x00\x01\x01\x01\x11\x00\xff\xc4\x00\x1f\x00\x00\x01\x05\x01\x01\x01\x01"
                        b"\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x01\x02\x03\x04\x05\x06\x07\x08"
                        b"\t\n\x0b\xff\xda\x00\x08\x01\x01\x00\x00?\x00\xbf\x00\xff\xd9"
                    )
                    return

                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"<html><body>OK</body></html>")

            def do_POST(self) -> None:
                parsed_url = urllib.parse.urlparse(self.path)
                query = urllib.parse.parse_qs(parsed_url.query)
                content_len = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_len).decode("utf-8", errors="replace")
                form_data = urllib.parse.parse_qs(body)
                outer.requests_log.append(("POST", parsed_url.path, form_data))

                if outer.error_mode:
                    self.send_response(503)
                    self.send_header("Content-Type", "text/plain")
                    self.end_headers()
                    self.wfile.write(b"Service Unavailable")
                    return

                # 1. gettxt endpoint
                if query.get("link") == ["gettxt"] or "link=gettxt" in parsed_url.query:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    if outer.song_not_found:
                        self.wfile.write(b"Datensatz nicht gefunden")
                    else:
                        text = (outer.fixtures_dir / "gettxt.html").read_text(encoding="utf-8")
                        # The fixture's co is a live URL; serve that cover from the fake instead
                        text = text.replace(FIXTURE_CO_URL, FAKE_CO)
                        self.wfile.write(text.encode("utf-8"))
                    return

                # 2. register endpoint
                if query.get("link") == ["register"] or "link=register" in parsed_url.query:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    user = form_data.get("user", [""])[0]
                    password = form_data.get("pass", [""])[0]
                    if outer.register_taken or user == "taken":
                        self.wfile.write(b"Username is already taken, choose another one.")
                    else:
                        outer.registered_users[user] = password
                        fix_file = outer.fixtures_dir / "register.html"
                        reg_html = fix_file.read_text(encoding="utf-8")
                        self.wfile.write(reg_html.encode("utf-8"))
                    return

                # 3. list endpoint
                if query.get("link") == ["list"] or "link=list" in parsed_url.query:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()

                    order = form_data.get("order", ["id"])[0]
                    start = int(form_data.get("start", ["0"])[0])

                    if order == "lastchange":
                        fix_file = outer.fixtures_dir / "list_lastchange.html"
                        text = fix_file.read_text(encoding="utf-8")
                        self.wfile.write(text.encode("utf-8"))
                        return

                    # Default order=id
                    fix_file = outer.fixtures_dir / "list_page1.html"
                    page1_text = fix_file.read_text(encoding="utf-8")
                    if start == 0:
                        # Page 1: 100 rows, 2 pages total
                        modified = page1_text.replace(
                            "There are  28895  results on  289 page(s)",
                            "There are  105  results on  2 page(s)",
                        )
                        self.wfile.write(modified.encode("utf-8"))
                        return
                    else:
                        # Page 2: short page with ~5 rows so len(songs) < 100 -> last page
                        idx = page1_text.find('<tr class="list_tr2" data-songid="3"')
                        if idx != -1:
                            end_idx = page1_text.find('<tr class="list_tr2" data-songid="11"', idx)
                            if end_idx == -1:
                                end_idx = idx + 2000
                            rows = page1_text[idx:end_idx]
                        else:
                            rows = ""
                        head = (
                            "<tr class='list_head'><td>Sample</td><td>Cover</td>"
                            "<td>Artist</td><td>Title</td><td>Genre</td><td>Year</td>"
                            "<td>Edition</td><td>Golden Notes</td><td>Language</td>"
                            "<td>Creator</td><td>Rating</td><td>Views</td><td>&nbsp;</td></tr>"
                        )
                        short_page = (
                            "<html><body>"
                            "<br>There are  105  results on  2 page(s)<br><br>"
                            f"<table class='tablebg'>{head}{rows}</table></body></html>"
                        )
                        self.wfile.write(short_page.encode("utf-8"))
                        return

                # 4. Sign-in / login endpoint (POST / or POST /index.php)
                user = form_data.get("user", [""])[0]
                password = form_data.get("pass", [""])[0]

                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()

                if not outer.login_valid or user == "wrong" or password == "bad":
                    ref_file = outer.fixtures_dir / "login_refused.html"
                    refused = ref_file.read_text(encoding="utf-8")
                    self.wfile.write(refused.encode("utf-8"))
                else:
                    welcome_html = (
                        f"<html><body>Welcome {user}<a href='?link=logout'>Logout</a></body></html>"
                    )
                    self.wfile.write(welcome_html.encode("utf-8"))

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    def __enter__(self) -> FakeUsdbServer:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.stop()
