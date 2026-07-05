"""Tests for pdf/download.py: atomic temp+rename writes and truncation detection."""

from __future__ import annotations

import pytest

from pdfscan.pdf.download import DownloadError, download_to_file


class _FakeResponse:
    def __init__(self, chunks: list[bytes], headers: dict[str, str] | None = None):
        self._chunks = chunks
        self.headers = headers or {}

    def raise_for_status(self) -> None:
        pass

    def iter_content(self, chunk_size: int = 65536):
        yield from self._chunks

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeSession:
    def __init__(self, response: _FakeResponse):
        self._response = response

    def get(self, url, stream=True, timeout=30, verify=True):
        return self._response


def test_download_complete_writes_dest_and_no_part(tmp_path):
    dest = tmp_path / "out.pdf"
    body = b"%PDF-1.7 hello"
    resp = _FakeResponse([body], headers={"Content-Length": str(len(body))})
    result = download_to_file("https://x/a.pdf", dest, session=_FakeSession(resp))
    assert result == dest
    assert dest.read_bytes() == body
    assert not (tmp_path / "out.pdf.part").exists()


def test_download_truncated_raises_and_leaves_no_dest(tmp_path):
    dest = tmp_path / "out.pdf"
    resp = _FakeResponse([b"%PDF-1.7 par"], headers={"Content-Length": "100"})
    with pytest.raises(DownloadError, match="truncated"):
        download_to_file("https://x/a.pdf", dest, session=_FakeSession(resp))
    assert not dest.exists()
    assert not (tmp_path / "out.pdf.part").exists()


def test_download_content_encoded_body_skips_length_check(tmp_path):
    # Content-Length describes the encoded body; the decoded size legitimately
    # differs, so no truncation error.
    dest = tmp_path / "out.pdf"
    resp = _FakeResponse(
        [b"%PDF-1.7 decoded-longer-than-header"],
        headers={"Content-Length": "5", "Content-Encoding": "gzip"},
    )
    download_to_file("https://x/a.pdf", dest, session=_FakeSession(resp))
    assert dest.exists()


def test_download_max_bytes_raises_and_cleans_up(tmp_path):
    dest = tmp_path / "out.pdf"
    resp = _FakeResponse([b"x" * 100])
    with pytest.raises(DownloadError, match="max_bytes"):
        download_to_file("https://x/a.pdf", dest, session=_FakeSession(resp), max_bytes=10)
    assert not dest.exists()
    assert not (tmp_path / "out.pdf.part").exists()
