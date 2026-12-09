"""Security boundaries for cloud addresses, CLI arguments, and viewer HTML."""

import io
import os
from argparse import Namespace
from contextlib import nullcontext
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace

import httpx
import pytest

from hikcloudstream.cli._common import (
    credentials_from_args,
    normalize_camera_args,
    verification_code_from_args,
)
from hikcloudstream.client import HikConnectClient, _trusted_cloud_origin
from hikcloudstream.exceptions import AuthenticationError
from hikcloudstream.models import Camera, Credentials, StreamType
from hikcloudstream.stream import session as stream_session
from hikcloudstream.stream.adapter import HikConnectStreamAdapter
from hikcloudstream.stream.sinks import http as stream_http
from hikcloudstream.stream.sinks.http import viewer_html


@pytest.mark.parametrize(
    "address",
    [
        "http://api.hik-connect.com",
        "https://api.hik-connect.com.evil.example",
        "https://api.hik-connect.com@evil.example",
        "https://api.hik-connect.com/path",
        "https://api.hik-connect.com:8443",
    ],
)
def test_untrusted_cloud_address_rejected(address: str) -> None:
    with pytest.raises(AuthenticationError):
        _trusted_cloud_origin(address)


def test_regional_cloud_address_accepted() -> None:
    assert _trusted_cloud_origin("apiie.ezvizlife.com") == "https://apiie.ezvizlife.com"


def test_login_rejects_untrusted_redirect() -> None:
    with HikConnectClient() as client:
        client._login_once = lambda _credentials: "evil.example"  # type: ignore[method-assign]
        with pytest.raises(AuthenticationError):
            client.login(Credentials("user@example.com", "password"))


def test_camera_number_with_environment_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HIK_CONNECT_USER", "user@example.com")
    args = Namespace(username="2", password=None, camera=None)
    normalize_camera_args(args)
    assert (args.username, args.camera) == (None, 2)


def test_cli_reads_dotenv_without_overriding_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text(
        "HIK_CONNECT_USER=file-user\n"
        "HIK_CONNECT_PASSWORD=${OTHER_SETTING}\n"
        "HIK_CONNECT_VALIDATE_CODE=file-code\n"
        "OTHER_SETTING=ignored\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HIK_CONNECT_USER", "exported-user")
    monkeypatch.delenv("HIK_CONNECT_PASSWORD", raising=False)
    monkeypatch.delenv("HIK_CONNECT_VALIDATE_CODE", raising=False)
    monkeypatch.delenv("OTHER_SETTING", raising=False)
    args = Namespace(username="1", password=None, camera=None, validate_code=None)
    normalize_camera_args(args)
    assert args.camera == 1
    assert credentials_from_args(args) == Credentials("exported-user", "${OTHER_SETTING}")
    assert verification_code_from_args(args) == "file-code"
    assert "OTHER_SETTING" not in os.environ
    assert "HIK_CONNECT_PASSWORD" not in os.environ
    assert "HIK_CONNECT_VALIDATE_CODE" not in os.environ
    assert credentials_from_args(
        Namespace(username="arg-user", password="arg-password")
    ) == Credentials("arg-user", "arg-password")


@pytest.mark.parametrize("use_adapter", [False, True])
def test_session_requests_are_restricted_to_the_https_origin(use_adapter: bool) -> None:
    received = []

    def respond(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(200, json={"ok": True})

    with HikConnectClient() as client:
        client._http.close()
        client._http = httpx.Client(transport=httpx.MockTransport(respond))
        client.session_id = "dummy-session"
        request = (
            HikConnectStreamAdapter(client)._request_json if use_adapter else client.request_json
        )
        for url in (
            "http://api.hik-connect.com/info",
            "https://other.example/info",
            "//other.example/info",
            "https://api.hik-connect.com:8443/info",
        ):
            with pytest.raises(AuthenticationError):
                request("GET", url)
        assert received == []
        assert request("GET", "/info") == {"ok": True}
        assert request("GET", "https://api.hik-connect.com:443/info") == {"ok": True}
        assert [call.headers["sessionId"] for call in received] == ["dummy-session"] * 2


def test_proxy_requires_auth_for_viewer_and_all_media(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ready = Event()
    servers: list[ThreadingHTTPServer] = []

    class TestServer(ThreadingHTTPServer):
        def serve_forever(self, poll_interval: float = 0.5) -> None:
            servers.append(self)
            ready.set()
            super().serve_forever(poll_interval)

    (tmp_path / "index.m3u8").write_text("#EXTM3U\nsegment.m4s\n")
    (tmp_path / "segment.m4s").write_bytes(b"segment")
    monkeypatch.setattr(stream_http, "ThreadingHTTPServer", TestServer)
    monkeypatch.setattr(stream_http, "require_ffmpeg", lambda _path: "ffmpeg")
    monkeypatch.setattr(stream_http, "_resolve_stream_decrypt_key", lambda *_args: None)
    monkeypatch.setattr(
        stream_http,
        "_bootstrap_hls_ingest",
        lambda *_args, **_kwargs: (tmp_path, Event(), None, 2, ""),
    )

    opened = []

    def open_stream(*_args, **_kwargs):
        opened.append(True)
        return nullcontext(SimpleNamespace(start=lambda: None, _client=object()))

    def write_media(_client, sink, **_kwargs):
        sink.write(b"media")

    monkeypatch.setattr(stream_http, "open_live_stream", open_stream)
    monkeypatch.setattr(stream_http, "stream_mjpeg", write_media)
    monkeypatch.setattr(stream_http, "remux_stream_to_mpegts", write_media)
    camera = Camera(1, "Test Camera", "dummy", 1, "Dummy")
    with HikConnectClient() as camera_client:
        worker = Thread(
            target=stream_http.serve_stream_proxy,
            args=(camera_client, camera),
            kwargs={"port": 0, "stream_type": StreamType.SUB, "viewer_password": "dummy-pass"},
            daemon=True,
        )
        worker.start()
        assert ready.wait(5)
        server = servers[0]
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False
            ) as http:
                paths = ("/", "/hls/index.m3u8", "/hls/segment.m4s", "/mjpeg", "/dummy-1.ts")
                for path in paths:
                    assert http.get(path).status_code == 401
                    assert http.get(path, auth=("viewer", "wrong")).status_code == 401
                assert opened == []
                responses = [http.get(path, auth=("viewer", "dummy-pass")) for path in paths]
                assert [response.status_code for response in responses] == [200] * len(paths)
                assert "/hls/index.m3u8" in responses[0].text
                assert "segment.m4s" in responses[1].text
                assert responses[2].content == b"segment"
                assert "access-control-allow-origin" not in responses[1].headers
                assert [response.content for response in responses[3:]] == [b"media", b"media"]
        finally:
            server.shutdown()
            worker.join(5)


def test_ffplay_receives_media_without_credentials_in_its_arguments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media = io.BytesIO()
    commands = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Basic dmlld2VyOmR1bW15LXBhc3M="
        return httpx.Response(200, content=b"synthetic media")

    def launch(command, *, stdin):
        commands.append(command)
        return nullcontext(SimpleNamespace(stdin=media))

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        monkeypatch.setattr(
            stream_http.httpx, "stream",
            lambda method, url, **kwargs: http.stream(method, url, auth=kwargs["auth"]),
        )
        monkeypatch.setattr(stream_http.shutil, "which", lambda _name: "ffplay")
        monkeypatch.setattr(stream_http.subprocess, "Popen", launch)
        stream_http.play_url("http://127.0.0.1/dummy.ts", viewer_password="dummy-pass")

    assert media.getvalue() == b"synthetic media"
    assert commands[0][-1] == "pipe:0"
    assert "dummy-pass" not in " ".join(commands[0])


def test_viewer_escapes_camera_name() -> None:
    page = viewer_html(
        title="<script>alert(1)</script>",
        camera_name="<img src=x onerror=alert(1)>",
        vlc_url="/stream?x=<bad>",
    ).decode()
    assert "<script>alert(1)</script>" not in page
    assert "<img src=x onerror=alert(1)>" not in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page
    assert "/stream?x=&lt;bad&gt;" in page


def test_recording_failure_preserves_existing_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output = tmp_path / "clip.ts"
    output.write_bytes(b"existing recording")
    monkeypatch.setattr(stream_session, "require_ffmpeg", lambda _path: "ffmpeg")

    def fail_remux(*_args: object, **_kwargs: object) -> None:
        raise stream_session.StreamNegotiationError("stream failed")

    monkeypatch.setattr(stream_session, "remux_stream_incremental", fail_remux)
    fake_session = SimpleNamespace(start=lambda: SimpleNamespace(result=0), _client=object())
    with pytest.raises(stream_session.StreamNegotiationError):
        stream_session.record_to_file(fake_session, output)
    assert output.read_bytes() == b"existing recording"


def test_undecodable_recording_preserves_existing_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output = tmp_path / "clip.ts"
    output.write_bytes(b"existing recording")
    monkeypatch.setattr(stream_session, "require_ffmpeg", lambda _path: "ffmpeg")

    def write_bad_video(_stream: object, handle: object, **_kwargs: object) -> None:
        handle.write(b"remuxed but undecodable")

    def reject_video(
        _path: Path, *, ffmpeg_path: str, verification_code_supplied: bool
    ) -> None:
        assert ffmpeg_path == "ffmpeg"
        assert verification_code_supplied is False
        raise stream_session.EncryptedStreamError("no frame")

    monkeypatch.setattr(stream_session, "remux_stream_incremental", write_bad_video)
    monkeypatch.setattr(stream_session, "_verify_recording", reject_video)
    fake_session = SimpleNamespace(start=lambda: SimpleNamespace(result=0), _client=object())
    with pytest.raises(stream_session.EncryptedStreamError):
        stream_session.record_to_file(fake_session, output)
    assert output.read_bytes() == b"existing recording"
