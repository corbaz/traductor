"""A download stopped by the network's web filter says so, instead of talking about tokens.

The three downloads run for real against a server on this machine that answers as the filter does.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import huggingface_hub
import pytest
from piper_tts import download_voices

from traductor.application import model_manager
from traductor.application.download_errors import DownloadBlockedError
from traductor.application.model_manager import LocalModelManager

PARTS = ("reader", "translator", "voice")
FILTER_HEADERS = {"Server": "Zscaler/6.2", "Content-Type": "text/html"}

Answer = Callable[[int, dict[str, str]], str]


@pytest.fixture
def site() -> Iterator[Answer]:
    """Start a site that answers every request with one status and those headers, and no others."""
    servers: list[ThreadingHTTPServer] = []

    def _start(status: int, headers: dict[str, str]) -> str:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = b"<html><body>Not allowed</body></html>"
                self.send_response_only(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            do_HEAD = do_GET  # noqa: N815

            def log_message(self, *_args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{server.server_port}"

    yield _start
    for server in servers:
        server.shutdown()
        server.server_close()


def _fetch(part: str, address: str, monkeypatch: pytest.MonkeyPatch, folder: Path) -> Exception:
    """Ask the manager for one model whose files are at that address; returns how it failed."""
    from_there = partial(huggingface_hub.snapshot_download, endpoint=address)
    monkeypatch.setattr(model_manager, "snapshot_download", from_there)
    monkeypatch.setattr(huggingface_hub, "snapshot_download", from_there)
    monkeypatch.setattr(
        download_voices,
        "URL_FORMAT",
        download_voices.URL_FORMAT.replace("https://huggingface.co", address),
    )
    monkeypatch.setattr(
        download_voices,
        "VOICES_JSON",
        download_voices.VOICES_JSON.replace("https://huggingface.co", address),
    )
    manager = LocalModelManager(cache_root=folder)
    ask = {
        "reader": lambda: manager.get_asr("small.en"),
        "translator": manager.get_mt,
        "voice": lambda: manager.get_tts("es_ES-davefx-medium"),
    }[part]
    with pytest.raises(Exception) as raised:
        ask()
    return raised.value


@pytest.mark.parametrize("part", PARTS)
def test_a_download_the_web_filter_stops_names_the_filter(part, site, monkeypatch, tmp_path) -> None:
    address = site(403, FILTER_HEADERS)
    error = _fetch(part, address, monkeypatch, tmp_path)

    assert isinstance(error, DownloadBlockedError)
    said = str(error)
    assert "web filter" in said
    assert "Zscaler" in said
    # What whoever manages the network has to allow: the site, and where its files come from.
    assert "huggingface.co" in said
    assert "*.hf.co" in said
    assert "token" not in said
    # The address that was refused stays, for whoever looks into it.
    assert f"403 from {address}/" in said
    assert error.__cause__ is not None


def test_a_filter_that_does_not_give_its_name_is_still_told_apart(site, monkeypatch, tmp_path) -> None:
    address = site(403, {"Content-Type": "text/html; charset=utf-8"})
    error = _fetch("translator", address, monkeypatch, tmp_path)
    assert isinstance(error, DownloadBlockedError)
    assert "web filter" in str(error)
    assert "None" not in str(error)


@pytest.mark.parametrize("part", PARTS)
@pytest.mark.parametrize(
    ("status", "headers"),
    [
        # Hugging Face signs every refusal of its own.
        (403, {"Content-Type": "text/html", "X-Request-Id": "Root=1-abc"}),
        (403, {"Content-Type": "text/html", "X-Error-Message": "Access is disabled."}),
        # So does the network its files come from, which refuses with a page too.
        (403, {"Server": "CloudFront", "Content-Type": "text/html", "X-Amz-Cf-Id": "abc"}),
        (403, {"Content-Type": "application/json"}),
        (404, FILTER_HEADERS),
    ],
)
def test_any_other_refusal_arrives_as_it_was(part, status, headers, site, monkeypatch, tmp_path) -> None:
    error = _fetch(part, site(status, headers), monkeypatch, tmp_path)
    assert not isinstance(error, DownloadBlockedError)
    assert str(status) in str(error)


def test_no_network_at_all_arrives_as_it_was(monkeypatch, tmp_path) -> None:
    error = _fetch("translator", "http://127.0.0.1:9", monkeypatch, tmp_path)
    assert not isinstance(error, DownloadBlockedError)
    assert "ConnectError" in str(error)
