"""The chat. One bot, one person, and nobody else gets an answer.

The bot learns who its person is once, from a code that only they were shown.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import logging
import os
import re
import secrets
import socket
import sqlite3
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable
from contextlib import suppress
from html import escape
from itertools import groupby
from pathlib import Path
from typing import Any
from uuid import uuid4

from genius.store import Store

LOG = logging.getLogger("telegram")
Heard = Callable[[str, str], Awaitable[None]]  # the words, and which message they came in
Tapped = Callable[[int, str, int, bool], Awaitable[bool]]  # which request, its mark, the card, and the answer
API = os.environ.get("TELEGRAM_API", "https://api.telegram.org")
FILES, VOICES = ("audio", "document", "video", "animation"), ("voice", "video_note")
INSIST = (1.0, 2.0, 5.0, 10.0, 20.0, 40.0)  # and then every 40 s: an answer may be the only copy
POLL = 25  # seconds to wait for something new. An answer lost on the way costs them this much, so it is short
REACH = 4  # seconds to get there. A connection that does not open by then never does, and the next one opens
ROOM, HEAD, PARTS = 3500, 700, 10  # of the 4096 a message holds, so that what we add still fits
MARKS = (
    (re.compile(r"^#{1,6} +(.+?) *#*$", re.M), r"<b>\1</b>"),
    (re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*"), r"<b>\1</b>"),
    (re.compile(r"~~(?=\S)(.+?)(?<=\S)~~"), r"<s>\1</s>"),
    (re.compile(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])"), r"<i>\1</i>"),
    (re.compile(r"(?<!\w)_(?=\S)([^_\n]+?)(?<=\S)_(?!\w)"), r"<i>\1</i>"),
    (re.compile(r"^( *)[-*+] +", re.M), r"\1• "),
    (re.compile(r"((?:^&gt;.*(?:\n|$))+)", re.M), lambda found: quotation(found[1])),
)


def quotation(lines: str) -> str:
    inside = re.sub(r"^&gt; ?", "", lines, flags=re.M)
    return f"<blockquote>{inside.rstrip()}</blockquote>" + ("\n" if lines.endswith("\n") else "")


class Unconfirmed(OSError):
    """A message may have reached Telegram. Repeating it could duplicate it."""


class RetryLater(asyncio.CancelledError):
    """Shutting down while waiting to retry a known rejection, before any part got through."""


class Refused(OSError):
    """Telegram got the request and did not want it."""

    def __init__(self, method: str, code: int, about: dict[str, Any]) -> None:
        super().__init__(f"{method}: {code} {about.get('description', '')}")
        self.code = code
        self.wait = float((about.get("parameters") or {}).get("retry_after", 0))


def length(text: str) -> int:
    """As Telegram counts it, where an emoji is two."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def pieces(text: str, size: int = 4000, *, keep: bool = False) -> list[str]:
    """Cut a long answer at the end of a paragraph, of a line or of a word, in that order."""
    out = []
    while length(text) > size:
        end = size
        while (over := length(text[:end]) - size) > 0:
            end -= (over + 1) // 2
        cut = next((c for mark in ("\n\n", "\n", " ") if (c := text.rfind(mark, end // 2, end)) > 0), end)
        out.append(text[:cut])
        text = text[cut:] if keep else text[cut:].lstrip()
    return [*out, text] if keep or text.strip() else out


def card_parts(title: str, facts: str, text: str) -> list[str]:
    """The whole card fits beside its buttons, or it must reach the person in full before the buttons."""
    whole = "\n\n".join(part for part in (facts, text) if part)
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]", title + whole):
        raise ValueError("unreadable characters on the card")
    if length(title) > 400 or length(whole) > PARTS * ROOM:
        raise ValueError("the request does not fit on a card")
    above = pieces(whole, ROOM, keep=True) if length(title + whole) > ROOM else []
    if len(above) > PARTS:
        raise ValueError(f"it takes {len(above)} messages, and nobody reads that: put it in a file")
    return above


def dressed(text: str) -> str:
    """The Markdown a model writes, as the little HTML Telegram shows. What is not known stays as it is."""
    kept: list[str] = []

    def keep(shape: str) -> Callable[[re.Match[str]], str]:
        def put(found: re.Match[str]) -> str:
            kept.append(shape.format(*(escape(part or "") for part in found.groups())))
            return f"\0{len(kept) - 1}\0"

        return put

    text = text.replace("\0", "")
    text = re.sub(r"```[\w+-]*\n?(.*?)\n?```", keep("<pre>{0}</pre>"), text, flags=re.S)
    text = re.sub(r"`([^`\n]+)`", keep("<code>{0}</code>"), text)
    link = r"\[([^\]\n]+)\]\((https?://(?:[^\s()]|\([^\s()]*\))+)\)"
    text = re.sub(link, keep('<a href="{1}">{0}</a>'), text)
    text = re.sub(r"(https?://[^\s<>]+)", keep("{0}"), text)
    text = escape(text, quote=False)
    for mark, shape in MARKS:
        text = mark.sub(shape, text)
    return re.sub(r"\0(\d+)\0", lambda found: kept[int(found[1])], text)


def album(update: dict[str, Any]) -> str:
    return str((update.get("message") or {}).get("media_group_id") or "")


class Way(http.client.HTTPSConnection):
    """One connection to Telegram, that is quick to find out that it goes nowhere."""

    def connect(self) -> None:
        patience, self.timeout = self.timeout, REACH
        super().connect()
        self.sock.settimeout(patience)


class Ways(urllib.request.HTTPSHandler):
    known = ssl.create_default_context()

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(Way, req, context=self.known)


OPEN = urllib.request.build_opener(Ways()).open


async def nobody(text: str) -> None: ...


class Telegram:
    def __init__(
        self, token: str, code: str, store: Store, files: Path, voice: Path, words: dict[str, str]
    ) -> None:
        self._token, self.code, self.store, self.words = token, code, store, words
        self.files, self.voice = files, voice  # the folder the two share, and what is only to be heard
        self.owner = int(store.fact("owner") or 0)
        self.told: Callable[[str], Awaitable[None]] = nobody  # what did reach the person
        self._turn = asyncio.Lock()  # what takes more than one message goes together, and in order

    # Sending
    async def say(self, text: str, link: str = "", label: str = "") -> None:
        parts = pieces(text)
        async with self._turn:
            for number, part in enumerate(parts, 1):
                options: dict[str, Any] = {}
                if link.startswith("https://") and number == len(parts):
                    button = {"text": label or self.words["open"], "url": link}
                    options = {"reply_markup": {"inline_keyboard": [[button]]}}
                try:
                    await self._part(part, options)
                except RetryLater:
                    if number > 1:  # replaying the whole answer would repeat the first part
                        raise asyncio.CancelledError from None
                    raise
        await self.told(text)

    async def _part(self, part: str, options: dict[str, Any]) -> None:
        try:
            await self._write(dressed(part), options)
        except Refused as error:  # better plain than not at all
            LOG.warning("said it plain: HTTP %s", error.code)
            await self._write(escape(part, quote=False), options)

    async def _write(self, html: str, options: dict[str, Any] | None = None) -> int:
        message = {"chat_id": self.owner, "text": html, "parse_mode": "HTML"}
        message["link_preview_options"] = {"is_disabled": True}
        return int((await self._deliver("sendMessage", message | (options or {})))["message_id"])

    async def typing(self) -> None:
        with suppress(OSError):
            await self._call("sendChatAction", {"chat_id": self.owner, "action": "typing"})

    # Asking. The words of the Genius are bare, and the ones that go out are always inside a quote, so that
    # nothing written there passes for the card.
    async def show(self, ask: sqlite3.Row) -> int:
        """The whole request, as it will go out, and the buttons only after the last of it has got there."""
        above = self._above(ask)
        async with self._turn:
            for number, part in enumerate(above, 1):
                title = self.words["part"].format(title=ask["title"], number=number, parts=len(above))
                await self._write(f"<b>{escape(title)}</b>\n<blockquote>{escape(part)}</blockquote>")
            data = f"{ask['id']}:{ask['mark']}"
            buttons = [
                {"text": self.words[said], "callback_data": f"{said}:{data}"} for said in ("yes", "no")
            ]
            return await self._write(self._face(ask), {"reply_markup": {"inline_keyboard": [buttons]}})

    async def mark(self, ask: sqlite3.Row) -> None:
        """The same card, with no buttons, saying how it ended."""
        if ask["card"]:
            text = f"{self._face(ask)}\n\n<b>{escape(self.words['was_' + ask['state']])}</b>"
            edit = {"chat_id": self.owner, "message_id": ask["card"], "text": text, "parse_mode": "HTML"}
            await self._deliver("editMessageText", edit)

    @staticmethod
    def _above(ask: sqlite3.Row) -> list[str]:
        """What does not fit beside the buttons, and so goes before them."""
        return card_parts(ask["title"], ask["facts"], ask["text"])

    def _face(self, ask: sqlite3.Row) -> str:
        above, facts, text = self._above(ask), ask["facts"], ask["text"]
        lines = [f"<b>{escape(ask['title'])}</b>"]
        if not ask["same"]:  # the account asks, and not the assistant
            lines += ["", escape(self.words["differs"])]
        if above and length(facts) > HEAD:
            facts = f"{pieces(facts, HEAD)[0]}…"
        if facts:
            lines += ["", f"<blockquote>{escape(facts)}</blockquote>"]
        if text and not above:
            lines += [f"<blockquote>{escape(text)}</blockquote>"]
        if above:
            lines += ["", escape(self.words["above"].format(parts=len(above)))]
        previous_request = self.store.find(ask["before"]) if ask["before"] else None
        if previous_request and previous_request["state"] in ("restored", "doubt"):
            lines += ["", escape(self.words["check_first"])]
        elif ask["again"]:
            lines += ["", escape(self.words["again"])]
        elif previous_request:
            what = " ".join(f"{previous_request['title']} {previous_request['facts']}".split())[:200]
            minutes = max(1, int(ask["made"] - previous_request["settled"]) // 60)
            lines += ["", escape(self.words["already"].format(minutes=minutes, what=what))]
        return "\n".join(lines)

    async def file(self, path: Path, caption: str = "") -> None:
        await self.send(caption, {"name": path.name}, path.read_bytes())

    async def send(self, text: str, options: dict[str, str], attachment: bytes | None) -> None:
        if attachment is None:
            await self.say(text, options.get("link", ""), options.get("label", ""))
            return
        caption, filename = text, options["name"]
        mark = uuid4().hex
        head = "".join(
            f'--{mark}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
            for name, value in (("chat_id", self.owner), ("caption", caption[:1000]))
        )
        name = re.sub(r'[\r\n"]', "_", filename)
        head += f'--{mark}\r\nContent-Disposition: form-data; name="document"; filename="{name}"\r\n\r\n'
        body = head.encode() + attachment + f"\r\n--{mark}--\r\n".encode()
        async with self._turn:
            await self._deliver("sendDocument", body, kind=f"multipart/form-data; boundary={mark}")
        await self.told(f"[{filename}] {caption}".strip())

    # Hearing
    async def listen(
        self,
        heard: Heard,
        tapped: Tapped,
    ) -> None:
        while True:
            after = int(self.store.fact("telegram") or 0)
            try:
                updates = await self._whole(after)
            except OSError as error:
                LOG.warning(
                    "telegram poll: %s", error.code if isinstance(error, Refused) else type(error).__name__
                )
                await asyncio.sleep(3)
                continue
            for _, group in groupby(updates, lambda update: album(update) or update["update_id"]):
                together = list(group)
                try:
                    await self._update(together, heard, tapped)
                except sqlite3.Error:
                    raise
                except Exception as error:  # one bad update is not the end of the others
                    LOG.warning("update dropped: %s", type(error).__name__)
                    with suppress(OSError):
                        await self.say(self.words["unread"])
                # Only now: after a fall it comes again, and neither a message nor a tap counts twice.
                self.store.fact("telegram", str(together[-1]["update_id"]))

    async def _whole(self, after: int) -> list[dict[str, Any]]:
        """What is new. An album comes one photo at a time, and the last may still be on its way."""
        ask = {"offset": after + 1}
        updates: list[dict[str, Any]] = await self._call("getUpdates", ask | {"timeout": POLL}, wait=POLL + 8)
        while updates and album(updates[-1]):
            await asyncio.sleep(1)
            batch = await self._call("getUpdates", ask | {"timeout": 0})
            if len(batch) <= len(updates):
                break
            updates = batch
        return updates

    async def _update(self, together: list[dict[str, Any]], heard: Heard, tapped: Tapped) -> None:
        """One thing they did: a tap, a message, or an album, that is many messages and one thing said."""
        if tap := together[0].get("callback_query"):
            if tap["from"]["id"] == self.owner:
                await self._tap(tap, tapped)
            return
        messages = [update["message"] for update in together if "message" in update]
        if not messages or messages[0]["chat"]["type"] != "private":
            return
        if not self.owner:
            await self._pair(messages[0])
            return
        if messages[0]["from"]["id"] != self.owner:
            self.store.log("telegram", "message", "", "a stranger, not answered", None, [])
            return
        await self.typing()
        said = [self._quoted(messages[0]), *(m.get("text") or m.get("caption") or "" for m in messages)]
        said += [await self._fetched(message) for message in messages]
        if text := "\n".join(part for part in said if part):
            await heard(text, str(together[0]["update_id"]))

    @staticmethod
    def _quoted(message: dict[str, Any]) -> str:
        """What they are answering, when they pointed at it."""
        old = message.get("reply_to_message") or {}
        name = (old.get("document") or {}).get("file_name")
        words = " ".join(
            part for part in (name and f"[{name}]", old.get("text") or old.get("caption")) if part
        )
        whose = "your" if (old.get("from") or {}).get("is_bot") else "their own"
        return f"(answering {whose} “{words[:600]}”)" if words else ""

    async def _tap(self, tap: dict[str, Any], tapped: Tapped) -> None:
        action = re.fullmatch(r"(yes|no):([1-9][0-9]{0,18}):([^:]+)", tap["data"])
        card = tap["message"]["message_id"]
        known = False
        if action and (number := int(action[2])) < 2**63:
            # A card can be visible before sendMessage returns its number. Let that send finish first.
            if self._turn.locked() and (row := self.store.find(number)) and row["card"] is None:
                async with self._turn:
                    pass
            known = await tapped(number, action[3], card, action[1] == "yes")
        with suppress(OSError):  # an old tap has nobody left to answer
            told = {} if known else {"text": self.words["was_unknown"], "show_alert": True}
            await self._call("answerCallbackQuery", {"callback_query_id": tap["id"]} | told)
        if not known:
            await self._call("editMessageReplyMarkup", {"chat_id": self.owner, "message_id": card})

    async def _pair(self, message: dict[str, Any]) -> None:
        """The first one to say the code is the person, for good. After twenty misses it stops listening."""
        misses = int(self.store.fact("misses") or 0)
        said = (message.get("text") or "").strip()
        if misses >= 20 or not self.code:
            return
        if not secrets.compare_digest(said.encode(), self.code.encode()):
            self.store.fact("misses", str(misses + 1))
            return
        self.owner = message["from"]["id"]
        self.store.fact("owner", str(self.owner))
        await self.say(self.words["paired"])

    async def _fetched(self, message: dict[str, Any]) -> str:
        """What came with the words, where the assistant finds it. Its name is a name, and never an order."""
        voice = next((message[kind] for kind in VOICES if kind in message), None)
        photo = (message.get("photo") or [None])[-1]
        found = voice or photo or next((message[kind] for kind in FILES if kind in message), None)
        if not found:
            return ""
        name = re.sub(r"[^\w. ()-]", "_", Path(found.get("file_name") or "").name)[-120:].strip()
        try:
            inner, data = await self._download(found["file_id"])
        except (OSError, http.client.HTTPException) as error:  # Telegram hands over up to 20 MB
            return f"(they sent {name or 'something'}, and it did not get here: {error})"
        end = Path(inner).suffix
        if voice:
            kept = self.voice / f"{message['message_id']}{end}"
            kept.write_bytes(data)
            return f"(voice: {kept.name})"
        when = time.strftime("%Y-%m-%d", time.localtime(message.get("date") or time.time()))
        path = self._place(name or f"{when} {message['message_id']}{end}", data)
        return f"(file: ~/{self.files.name}/{path.relative_to(self.files)})"

    async def _download(self, file_id: str) -> tuple[str, bytes]:
        """Where it was, and what is in it. A connection does not open now and then, and the next one does."""
        tries = 0
        while True:
            try:
                inner = str((await self._call("getFile", {"file_id": file_id}))["file_path"])
                return inner, await asyncio.to_thread(self._get, f"{API}/file/bot{self._token}/{inner}")
            except (OSError, http.client.HTTPException) as error:
                tries += 1
                if tries == 3 or isinstance(error, Refused):
                    raise
                LOG.warning("a file did not get here, again in %ss: %s", INSIST[0], type(error).__name__)
                await asyncio.sleep(INSIST[0])

    def hush(self) -> None:
        """What was heard is words by now, and words can be forgotten. The sound does not stay."""
        waiting = " ".join(row["text"] for row in self.store.unheard())
        for sound in self.voice.iterdir():
            if sound.name not in waiting and time.time() - sound.stat().st_mtime > 60:
                sound.unlink()

    def _place(self, name: str, data: bytes) -> Path:
        """A place of its own in the folder. The same file sent again is the same file."""
        folder = self.files / self.words["sent"]
        if not folder.exists():
            folder.mkdir()
            folder.chmod(0o777)  # the assistant puts it where it belongs, and they may too
        path, number = folder / name, 1
        while path.exists() and path.read_bytes() != data:
            number += 1
            path = folder / f"{Path(name).stem} ({number}){Path(name).suffix}"
        path.write_bytes(data)
        path.chmod(0o666)
        return path

    @staticmethod
    def _get(url: str) -> bytes:
        with OPEN(url, timeout=120) as reply:
            return bytes(reply.read())

    async def _deliver(self, method: str, data: dict[str, Any] | bytes, *, kind: str = "") -> Any:
        """Until Telegram takes it, or does not want it."""
        tries = 0
        while True:
            pause = INSIST[min(tries, len(INSIST) - 1)]
            tries += 1
            try:
                return await self._call(method, data, kind=kind, wait=60)
            except Refused as error:
                if error.code != 429 and error.code < 500:
                    raise
                pause = max(pause, error.wait)
            except Unconfirmed:
                raise
            except OSError as error:
                LOG.warning("%s, again in %ss", type(error).__name__, pause)
            try:
                await asyncio.sleep(pause)
            except asyncio.CancelledError:
                raise RetryLater from None

    async def _call(
        self, method: str, data: dict[str, Any] | bytes, *, kind: str = "", wait: int = 30
    ) -> Any:
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        return await asyncio.to_thread(self._post, method, body, kind or "application/json", wait)

    def _post(self, method: str, body: bytes, kind: str, wait: int) -> Any:
        request = urllib.request.Request(
            f"{API}/bot{self._token}/{method}", data=body, headers={"Content-Type": kind}
        )
        try:
            with OPEN(request, timeout=wait) as reply:
                return json.load(reply)["result"]
        except urllib.error.HTTPError as error:  # the address carries the token, so it never gets out
            if error.code >= 500 and method in ("sendMessage", "sendDocument"):
                raise Unconfirmed(method) from None
            try:
                about = json.load(error)
            except OSError, ValueError, http.client.HTTPException:
                about = {}
            raise Refused(method, error.code, about if isinstance(about, dict) else {}) from None
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as error:
            reason = getattr(error, "reason", error)
            failed_before_sending = isinstance(
                reason, (socket.gaierror, ConnectionRefusedError, ssl.SSLCertVerificationError)
            )
            if not failed_before_sending and method in ("sendMessage", "sendDocument"):
                raise Unconfirmed(method) from None
            raise OSError(f"{method}: no connection ({type(reason).__name__})") from None
