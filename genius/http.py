"""The little of HTTP that the doors of this service speak."""

from __future__ import annotations

import asyncio

import h11

HEAD, BODY = 256 * 1024, 200 * 1024 * 1024


class Refused(Exception):
    def __init__(self, status: int, text: str) -> None:
        super().__init__(text)
        self.status, self.text = status, text


async def read_head(reader: asyncio.StreamReader) -> bytes | None:
    try:
        return await reader.readuntil(b"\r\n\r\n")
    except asyncio.IncompleteReadError, ConnectionError:
        return None
    except asyncio.LimitOverrunError:
        raise ConnectionError("HTTP headers too large") from None


def fields(head: bytes) -> dict[bytes, bytes]:
    pairs = (line.partition(b":") for line in head.split(b"\r\n")[1:] if b":" in line)
    return {name.strip().lower(): value.strip() for name, _, value in pairs}


async def response_head(reader: asyncio.StreamReader) -> tuple[bytes, int]:
    """Skip interim replies. An upgrade switches protocols and is final for HTTP."""
    while head := await read_head(reader):
        try:
            status = int(head.split(b" ", 2)[1])
        except ValueError, IndexError:
            raise ConnectionError("invalid HTTP status") from None
        if status == 101 or status >= 200:
            return head, status
    raise ConnectionError("closed without a final answer")


async def read_body(reader: asyncio.StreamReader, head: bytes, *, response_to: str = "") -> bytes:
    """Read one bounded HTTP/1 message. Each socket serves one request, or becomes a tunnel.

    The policy and credential checks still need the original headers, including repeated cookies.
    h11 handles message lengths, transfer coding, trailers and unexpected EOF.
    """
    parser = h11.Connection(h11.CLIENT if response_to else h11.SERVER, max_incomplete_event_size=HEAD)
    try:
        if response_to:
            # Supply request context to the parser. These bytes never go on the wire.
            parser.send(h11.Request(method=response_to, target="/", headers=[("Host", "upstream")]))
            parser.send(h11.EndOfMessage())
        parser.receive_data(head)
        message = parser.next_event()
        if not isinstance(message, (h11.Request, h11.Response)):
            raise Refused(400, "expected HTTP message")
        if int(dict(message.headers).get(b"content-length", b"0")) > BODY:
            raise Refused(413, "too big")
        body = bytearray()
        while True:
            event = parser.next_event()
            if event is h11.NEED_DATA:
                parser.receive_data(await reader.read(64 * 1024))
            elif isinstance(event, h11.Data):
                if len(body) + len(event.data) > BODY:
                    raise Refused(413, "too big")
                body.extend(event.data)
            elif isinstance(event, h11.EndOfMessage):
                return bytes(body)
            else:
                raise Refused(400, "incomplete HTTP message")
    except h11.ProtocolError:
        raise Refused(400, "invalid HTTP message") from None


def without(head: bytes, names: set[bytes]) -> list[bytes]:
    first, *lines = head.rstrip(b"\r\n").split(b"\r\n")
    return [first, *(line for line in lines if line.partition(b":")[0].strip().lower() not in names)]


def answer(status: int, text: str, kind: str = "text/plain; charset=utf-8", extra: str = "") -> bytes:
    body = text.encode()
    top = f"HTTP/1.1 {status} Genius\r\nContent-Type: {kind}\r\nContent-Length: {len(body)}\r\n"
    return f"{top}{extra}Connection: close\r\n\r\n".encode() + body


def bare(method: str, status: int) -> bool:
    """An answer that has no body, whatever its size says."""
    return method == "HEAD" or status in (204, 304) or status < 200
