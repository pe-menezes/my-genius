"""The little of HTTP that the doors of this service speak."""

from __future__ import annotations

import asyncio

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


def fields(head: bytes) -> dict[bytes, bytes]:
    pairs = (line.partition(b":") for line in head.split(b"\r\n")[1:] if b":" in line)
    return {name.strip().lower(): value.strip() for name, _, value in pairs}


async def read_body(reader: asyncio.StreamReader, head: dict[bytes, bytes]) -> bytes:
    if b"chunked" in head.get(b"transfer-encoding", b"").lower():
        parts, total = [], 0
        while size := int((await reader.readline()).split(b";")[0], 16):
            total += size
            if total > BODY:
                raise Refused(413, "too big")
            parts.append(await reader.readexactly(size))
            await reader.readexactly(2)
        while await reader.readline() not in (b"\r\n", b"\n", b""):
            pass
        return b"".join(parts)
    size = int(head.get(b"content-length", b"0"))
    if size > BODY:
        raise Refused(413, "too big")
    return await reader.readexactly(size) if size else b""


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
