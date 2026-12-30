"""Media fetching behind HTTP basic auth (the prod site gates /media/* with it)."""
import base64
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from sync.config import ConfigError, load_config
from sync.media import MediaAuthError, MediaFetcher

GOOD = "Basic " + base64.b64encode(b"alice:p@ss:word").decode()


def serve(handler_cls):
    server = HTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def media_server():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            if self.headers.get("Authorization") != GOOD:
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="x"')
                self.end_headers()
            elif self.path.endswith("missing.jpg"):
                self.send_response(404)
                self.end_headers()
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"image-bytes")

    server = serve(Handler)
    yield f"http://127.0.0.1:{server.server_port}/media", seen
    server.shutdown()


def fetcher(tmp_path, url, **kw):
    return MediaFetcher(tmp_path / "dest", source_url=url, **kw)


def test_fetches_with_credentials_even_with_a_colon_in_the_password(media_server, tmp_path):
    url, _ = media_server
    media = fetcher(tmp_path, url, user="alice", password="p@ss:word")
    media.fetch("1_0.jpg")
    assert (tmp_path / "dest" / "1_0.jpg").read_bytes() == b"image-bytes"
    assert media.copied == 1


def test_missing_file_is_still_reported_not_fatal(media_server, tmp_path):
    url, _ = media_server
    media = fetcher(tmp_path, url, user="alice", password="p@ss:word")
    media.fetch("missing.jpg")
    assert media.missing == ["missing.jpg"]


@pytest.mark.parametrize("creds, hint", [
    ({}, "set media_user and media_password"),
    ({"user": "alice", "password": "wrong"}, "check media_user / media_password"),
])
def test_refused_credentials_fail_loudly_and_leave_no_partial_file(media_server, tmp_path, creds, hint):
    url, _ = media_server
    media = fetcher(tmp_path, url, **creds)
    with pytest.raises(MediaAuthError, match=hint):
        media.fetch("1_0.jpg")
    assert not list((tmp_path / "dest").glob("*"))


def test_credentials_are_not_forwarded_when_redirected_elsewhere(tmp_path):
    other_seen = []

    class Other(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            other_seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"elsewhere")

    other = serve(Other)

    class Redirect(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{other.server_port}/x.jpg")
            self.end_headers()

    first = serve(Redirect)
    try:
        media = fetcher(tmp_path, f"http://127.0.0.1:{first.server_port}/media", user="alice", password="p@ss:word")
        media.fetch("1_0.jpg")
    finally:
        first.shutdown(); other.shutdown()
    assert other_seen == [None]


def write(tmp_path, entry):
    path = tmp_path / "sync.yml"
    path.write_text("environments:\n  prod:\n    url: postgresql://h/prod\n" + entry)
    return path


def test_config_reads_credentials_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("MU", "alice"); monkeypatch.setenv("MP", "pw")
    env = load_config(write(tmp_path, "    media_url: https://x.example/media\n    media_user: ${MU}\n    media_password: ${MP}\n")).get("prod")
    assert (env.media_user, env.media_password) == ("alice", "pw")


@pytest.mark.parametrize("entry, message", [
    ("    media_url: https://x/media\n    media_user: a\n", "together"),
    ("    media_url: https://x/media\n    media_password: a\n", "together"),
    ("    media_user: a\n    media_password: b\n", "needs media_url"),
    ("    media_url: http://x.example/media\n    media_user: a\n    media_password: b\n", "only sent over https"),
    ("    media_url: https://x/media\n    media_user: 'a:b'\n    media_password: b\n", "must not contain"),
    ("    media_url: https://x/media\n    media_user: ${NOPE_UNSET_MU}\n    media_password: b\n", "NOPE_UNSET_MU"),
])
def test_config_rejects_bad_credential_setups(tmp_path, entry, message):
    with pytest.raises(ConfigError, match=message):
        load_config(write(tmp_path, entry))


def test_config_allows_plain_http_to_this_machine(tmp_path):
    env = load_config(write(tmp_path, "    media_url: http://localhost:8001/media\n    media_user: a\n    media_password: b\n")).get("prod")
    assert env.media_user == "a"
