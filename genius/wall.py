"""The wall between the service and the assistant's computer, and the ways out of it.

The computer has no network at all. What it can reach are a few socket files in one folder that both
see, and each of them is a door of this service.
"""

from __future__ import annotations

import asyncio
import ipaddress
import ssl
from collections.abc import Awaitable, Callable
from pathlib import Path

from genius.http import HEAD, Refused

Pipe = tuple[asyncio.StreamReader, asyncio.StreamWriter]
Client = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]
DIAL = 8  # seconds for one connection


async def opening(path: Path, client: Client, limit: int) -> asyncio.Server:
    path.unlink(missing_ok=True)  # one that a fall left behind
    server = await asyncio.start_unix_server(client, path, limit=limit)
    path.chmod(0o666)  # who gets to this folder was settled where the two were put together
    return server


async def copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(64 * 1024):
        writer.write(data)
        await writer.drain()


async def outside(host: str, port: int) -> list[str]:
    """The addresses to dial. Nobody uses the ways out to look around the inner network."""
    found = await asyncio.get_running_loop().getaddrinfo(host, port, type=1)
    if addresses := [str(at[0]) for *_, at in found if ipaddress.ip_address(at[0]).is_global]:
        return addresses
    raise Refused(403, "that address is inside the house")


async def dial(host: str, ways: list[tuple[int, ssl.SSLContext | None]], exits: list[str]) -> Pipe:
    """Reach a site, at the first of these ports that answers. An exit is a SOCKS5 of the person, like the one
    that `ssh -R` opens to their house, for a site that does not serve the country where this runs. An empty
    one is the network that is here."""
    last: OSError = OSError("nowhere to go")
    for address in await outside(host, ways[0][0]):
        for exit in exits:
            for port, safe in ways:
                try:
                    async with asyncio.timeout(DIAL):
                        reader, writer = await _connect(address, port, exit)
                        if safe:
                            await writer.start_tls(safe, server_hostname=host)
                        return reader, writer
                except (OSError, asyncio.IncompleteReadError) as error:
                    last = error if isinstance(error, OSError) else OSError("the exit closed")
    raise last


async def _connect(address: str, port: int, exit: str) -> Pipe:
    if not exit:
        return await asyncio.open_connection(address, port, limit=HEAD)
    at, _, number = exit.rpartition(":")
    reader, writer = await asyncio.open_connection(at, int(number), limit=HEAD)
    ip = ipaddress.ip_address(address)
    writer.write(b"\x05\x01\x00")  # one way of saying who we are, and it is none
    good = await reader.readexactly(2) == b"\x05\x00"
    writer.write(b"\x05\x01\x00" + (b"\x01" if ip.version == 4 else b"\x04") + ip.packed + port.to_bytes(2))
    said = await reader.readexactly(4)
    if not good or said[1]:
        writer.close()
        raise OSError("the exit could not get there")
    await reader.readexactly({1: 4, 4: 16}[said[3]] + 2)  # from where it went, that is of no use
    return reader, writer
