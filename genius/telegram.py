"""The chat. One bot, one person, and nobody else gets an answer.

The bot learns who its person is once, from a code that only they were shown.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

from genius.store import Store

LOG = logging.getLogger("telegram")
API = os.environ.get("TELEGRAM_API", "https://api.telegram.org")
FILES = ("voice", "audio", "document", "video", "video_note", "animation")


def pieces(text: str, size: int = 4000) -> list[str]:
    """Cut a long answer at the end of a paragraph, of a line or of a word, in that order."""
    out = []
    while len(text) > size:
        cut = next((c for mark in ("\n\n", "\n", " ") if (c := text.rfind(mark, size // 2, size)) > 0), size)
        out.append(text[:cut])
        text = text[cut:].lstrip()
    return [*out, text] if text.strip() else out


class Telegram:
    def __init__(self, token: str, code: str, store: Store, inbox: Path, words: dict[str, str]) -> None:
        self._token, self.code, self.store, self.inbox, self.words = token, code, store, inbox, words
        self.owner = int(store.fact("owner") or 0)

    # Sending
    async def say(self, text: str, link: str = "", label: str = "") -> None:
        parts = pieces(text)
        for number, part in enumerate(parts, 1):
            extra: dict[str, Any] = {}
            if link.startswith("https://") and number == len(parts):
                button = {"text": label or self.words["open"], "url": link}
                extra["reply_markup"] = {"inline_keyboard": [[button]]}
            await self._call("sendMessage", {"chat_id": self.owner, "text": part} | extra)

    async def card(self, ask_id: int, title: str, detail: str) -> None:
        """The whole request, as it will go out. If it does not fit, it says so and shows the start."""
        shown = detail if len(detail) < 3500 else f"{detail[:3400]}\n\n{self.words['cut']}"
        buttons = [
            {"text": self.words["yes"], "callback_data": f"yes:{ask_id}"},
            {"text": self.words["no"], "callback_data": f"no:{ask_id}"},
        ]
        await self._call(
            "sendMessage",
            {
                "chat_id": self.owner,
                "text": f"{title}\n\n{shown}".strip(),
                "reply_markup": {"inline_keyboard": [buttons]},
            },
        )

    async def file(self, path: Path, caption: str = "") -> None:
        mark = uuid4().hex
        head = "".join(
            f'--{mark}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
            for name, value in (("chat_id", self.owner), ("caption", caption[:1000]))
        )
        name = re.sub(r'[\r\n"]', "_", path.name)
        head += f'--{mark}\r\nContent-Disposition: form-data; name="document"; filename="{name}"\r\n\r\n'
        body = head.encode() + path.read_bytes() + f"\r\n--{mark}--\r\n".encode()
        await self._call("sendDocument", body, kind=f"multipart/form-data; boundary={mark}")

    # Hearing
    async def listen(
        self,
        heard: Callable[[str], Awaitable[None]],
        tapped: Callable[[int, bool], Awaitable[str]],
    ) -> None:
        while True:
            after = int(self.store.fact("telegram") or 0)
            try:
                updates = await self._call("getUpdates", {"offset": after + 1, "timeout": 50}, wait=65)
            except OSError as error:
                LOG.warning("telegram: %s", error)
                await asyncio.sleep(3)
                continue
            for update in updates:
                # Written down before it is handled: a crash may lose one update, never repeat a tap.
                self.store.fact("telegram", str(update["update_id"]))
                try:
                    await self._update(update, heard, tapped)
                except (OSError, KeyError, ValueError) as error:
                    LOG.warning("update dropped: %s", type(error).__name__)

    async def _update(
        self,
        update: dict[str, Any],
        heard: Callable[[str], Awaitable[None]],
        tapped: Callable[[int, bool], Awaitable[str]],
    ) -> None:
        if tap := update.get("callback_query"):
            if tap["from"]["id"] != self.owner:
                return
            said, _, ask_id = tap["data"].partition(":")
            state = await tapped(int(ask_id), said == "yes")
            await self._call("answerCallbackQuery", {"callback_query_id": tap["id"]})
            shown = self.words.get(f"was_{state}", state)
            card = tap["message"]
            text = f"{card.get('text', '')}\n\n{shown}"
            edit = {"chat_id": self.owner, "message_id": card["message_id"], "text": text}
            await self._call("editMessageText", edit)
            return
        message = update.get("message")
        if not message or message["chat"]["type"] != "private":
            return
        if not self.owner:
            await self._pair(message)
            return
        if message["from"]["id"] != self.owner:
            return
        text = message.get("text") or message.get("caption") or ""
        if quoted := (message.get("reply_to_message") or {}).get("text"):
            text = f"(answering your “{quoted[:300]}”) {text}"
        await self._call("sendChatAction", {"chat_id": self.owner, "action": "typing"})
        if path := await self._download(message):
            text = f"{text}\n(file: ~/inbox/{path.name})".strip()
        if text:
            await heard(text)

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

    async def _download(self, message: dict[str, Any]) -> Path | None:
        photo = message.get("photo")
        found = photo[-1] if photo else next((message[k] for k in FILES if k in message), None)
        if not found:
            return None
        info = await self._call("getFile", {"file_id": found["file_id"]})
        inner = info["file_path"]
        name = found.get("file_name") or Path(inner).name
        safe = re.sub(r"[^\w. ()-]", "_", Path(name).name)[-120:]
        path = self.inbox / f"{message['message_id']}-{safe}"
        data = await asyncio.to_thread(self._get, f"{API}/file/bot{self._token}/{inner}")
        path.write_bytes(data)
        path.chmod(0o644)
        return path

    @staticmethod
    def _get(url: str) -> bytes:
        with urllib.request.urlopen(url, timeout=120) as reply:
            return bytes(reply.read())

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
            with urllib.request.urlopen(request, timeout=wait) as reply:
                return json.load(reply)["result"]
        except urllib.error.HTTPError as error:  # the address carries the token, so it never gets out
            raise OSError(f"{method}: {error.code}") from None
        except urllib.error.URLError:
            raise OSError(f"{method}: no connection") from None
