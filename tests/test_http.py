"""Protocol fixtures from local byte streams. No account, origin or proxy is contacted."""

import asyncio
import gzip

import pytest

from genius import door, http


def stream(data: bytes) -> asyncio.StreamReader:
    source = asyncio.StreamReader()
    source.feed_data(data)
    source.feed_eof()
    return source


def test_http_decodes_a_complete_chunked_request_with_trailers() -> None:
    async def life() -> None:
        head = b"POST / HTTP/1.1\r\nHost: local.test\r\nTransfer-Encoding: chunked\r\n\r\n"
        data = b"3;label=a\r\nabc\r\n2\r\nde\r\n0\r\nX-Complete: yes\r\n\r\n"
        assert await http.read_body(stream(data), head) == b"abcde"

    asyncio.run(life())


@pytest.mark.parametrize(
    "framing", [b"Content-Length: 5", b"Connection: close", b"Transfer-Encoding: chunked"]
)
def test_size_bound_covers_every_response_framing(framing: bytes, monkeypatch: pytest.MonkeyPatch) -> None:
    async def life() -> None:
        data = b"5\r\nhello\r\n0\r\n\r\n" if b"chunked" in framing else b"hello"
        head = b"HTTP/1.1 200 OK\r\n" + framing + b"\r\n\r\n"
        monkeypatch.setattr(http, "BODY", 5)
        assert await http.read_body(stream(data), head, response_to="POST") == b"hello"
        monkeypatch.setattr(http, "BODY", 4)
        with pytest.raises(http.Refused) as exc:
            await http.read_body(stream(data), head, response_to="POST")
        assert exc.value.status == 413

    asyncio.run(life())


def test_interim_status_cannot_be_the_outcome_and_a_partial_answer_is_not_complete() -> None:
    async def life() -> None:
        interim = b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 103 Early Hints\r\n\r\n"
        final = b"HTTP/1.1 201 Created\r\nContent-Length: 5\r\n\r\n"
        reader = stream(interim + final + b"yes")
        top, status = await http.response_head(reader)
        assert top == final and status == 201
        with pytest.raises(http.Refused):
            await http.read_body(reader, top, response_to="POST")
        with pytest.raises(ConnectionError):
            await http.response_head(stream(interim))

    asyncio.run(life())


def test_a_compressed_response_must_be_complete_and_fit_after_decoding(monkeypatch) -> None:
    monkeypatch.setattr(door, "BODY", 6)
    assert door.decompress(gzip.compress(b"hello!")) == b"hello!"
    with pytest.raises(ConnectionError):
        door.decompress(gzip.compress(b"hello!!"))
    with pytest.raises(ConnectionError):
        door.decompress(gzip.compress(b"hello")[:-2])
