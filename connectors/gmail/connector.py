"""What the names of Gmail's tools do not tell: which e-mail an id is, and what a label does.

In Gmail a label is also how an e-mail goes to the trash or to the spam, and a filter acts by itself on every
e-mail from then on, with nobody looking. So a label never puts anything away, and a filter never deletes.
"""

from __future__ import annotations

import json
import unicodedata
from email.utils import parseaddr
from typing import Any
from urllib.parse import quote

from genius.rules import Finding, Read, ReadError, fact

AWAY = {"TRASH", "SPAM"}
MAY = {
    "addLabelIds": ("STARRED", "IMPORTANT", "CATEGORY_"),
    "removeLabelIds": ("INBOX", "UNREAD"),
}  # what a filter may do, besides the labels of the person
KNOWN = ("criteria", "action")
PLAIN = "GET https://gmail.googleapis.com/gmail/v1/users/me/"
QUIET = {"SENT", "DRAFT", "CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL"}
READS = True  # what came is for the assistant to go and read, and here it is only told since when
Words = dict[str, str]


async def see(tool: str, given: dict[str, Any], read: Read, words: Words) -> Finding | None:
    if tool == "create_filter":
        return await filter_of(given, read, words)
    if "label" in tool:
        named = [*given.get("labelIds", ()), *given.get("addLabelIds", ()), *given.get("removeLabelIds", ())]
        if AWAY & {str(name).upper() for name in named}:
            return {"act": "deny", "why": "Use trash_thread or mark_thread_spam: they have to see what goes."}
        return None
    if tool in ("reply", "forward") and not (given.get("to") or given.get("cc") or given.get("bcc")):
        return {"act": "deny", "why": "Fill to: they have to see who gets it."}
    if "threadId" in given:
        thread = await read("get_thread", {"threadId": given["threadId"], "messageFormat": "MINIMAL"})
        subject = f"{line(thread['messages'], words)} [{given['threadId']}]"
        return {"show": {"threadId": fact("", subject)}, "names": names(thread["messages"])}
    if "messageId" in given:
        whole = "PLAIN_TEXT" if tool == "forward" else "MINIMAL"  # only the whole one lists its files
        message = await read("get_message", {"messageId": given["messageId"], "messageFormat": whole})
        text, files = line([message], words), message.get("attachments") or []
        if files:
            text += ", " + words["files"].format(names=", ".join(str(file.get("filename")) for file in files))
        label = {"reply": words["answers"], "forward": words["sends"]}.get(tool, "")
        return {
            "show": {"messageId": fact(label, f"{text} [{given['messageId']}]")},
            "names": names([message]),
        }
    return None


def names(messages: list[dict[str, Any]]) -> str:
    """Who is in them. Gmail's own question names these, and the card does not have to."""
    found = [message.get(name) for message in messages for name in ("sender", "toRecipients", "ccRecipients")]
    return " ".join(str(one) for one in found if one)


async def news(read: Read, mark: str, words: Words) -> tuple[list[str], str]:
    """Only that something came to the inbox after the last look. To read it, and to know what matters, is for
    who is told. What only sells or tells of a network wakes nobody. The mark is a point in its history."""

    def position(page: dict[str, Any]) -> str:
        number = str(page["historyId"])
        if not number.isascii() or not number.isdigit():
            raise ValueError("invalid history position")
        return number

    async def begins() -> str:
        return position(await read(f"{PLAIN}profile", {}))

    if not mark:
        return [], await begins()
    if not mark.isascii() or not mark.isdigit():
        # The previous format stored the message IDs and a time, not a history number.
        if not {"ids", "from"} <= json.loads(mark).keys():
            raise ValueError("unknown inbox position")
        return [words["looked"]], await begins()
    wakes, page_query = False, ""
    tokens_seen: set[str] = set()
    while True:
        asked = f"{PLAIN}history?startHistoryId={mark}&historyTypes=messageAdded&labelId=INBOX{page_query}"
        try:
            page = await read(asked, {})
        except ReadError as error:
            if error.status != 404:
                raise
            return [words["looked"]], await begins()  # it is from too long ago for Gmail to tell
        for entry in page.get("history", ()):
            for added in entry.get("messagesAdded", ()):
                if not QUIET & set(added["message"].get("labelIds", ())):
                    wakes = True
        if not (token := page.get("nextPageToken")):
            break
        if token in tokens_seen:
            raise ValueError("repeated history page")
        tokens_seen.add(token)
        page_query = f"&pageToken={quote(token, safe='')}"
    latest = position(page)
    if int(latest) < int(mark):
        raise ValueError("history moved backwards")
    return [words["looked"]] * wakes, latest


def line(messages: list[dict[str, Any]], words: Words) -> str:
    """One e-mail, or a conversation of many, in one line: what it is about, from whom and when."""
    first, last = messages[0], messages[-1]
    name, address = parseaddr(str(last["sender"]))
    who = f"{name} <{address}>" if name else address
    about = {"subject": first.get("subject") or words["untitled"], "who": who, "date": last["date"]}
    shape = words["many"] if len(messages) > 1 else words["of"]
    return " ".join(shape.format(**about, number=len(messages)).split())


async def filter_of(given: dict[str, Any], read: Read, words: Words) -> Finding:
    criteria, action = given.get("criteria") or {}, given.get("action") or {}
    unknown = [name for name in action if name not in MAY] + [name for name in given if name not in KNOWN]
    if unknown:
        return {"act": "deny", "why": f"A filter here only adds and removes labels. It has no {unknown[0]}."}
    names: dict[str, str] = {}
    if any(str(label).startswith("Label_") for part in MAY for label in action.get(part, ())):
        labels = (await read("list_labels", {}))["labels"]
        names = {label["labelId"]: label["name"] for label in labels if label["labelId"].startswith("Label_")}
    does = []
    for part, allowed in MAY.items():
        for label in action.get(part, ()):
            if AWAY & {label} and part == "addLabelIds":
                why = (
                    "A filter that adds TRASH or SPAM deletes every e-mail it finds, and that is never done "
                )
                return {"act": "deny", "why": why + "here. To keep them out of sight, remove INBOX."}
            if label in names:
                does.append(words["a_add" if part == "addLabelIds" else "a_remove"].format(names[label]))
            elif label.startswith(allowed):
                does.append(words[f"a_{label}"])
            else:
                return {"act": "deny", "why": f"{label} is not something a filter does here ({part})."}
    finds = []
    for name, wanted in criteria.items():
        text = ", ".join(map(str, wanted)) if isinstance(wanted, list) else str(wanted)
        if name in ("size", "sizeComparison") or wanted in (None, "", [], False):
            continue
        if f"c_{name}" not in words or not visible(text):
            return {"act": "deny", "why": f"The criterion {name} cannot be shown to them as Gmail reads it."}
        finds.append(words[f"c_{name}"].format(text))
    if criteria.get("size") and f"c_{criteria.get('sizeComparison')}" in words:
        finds.append(words[f"c_{criteria['sizeComparison']}"].format(int(criteria["size"]) // 1024))
    if not finds or not does:
        why = "It needs what to look for and what to do. With less than that, it takes every e-mail."
        return {"act": "deny", "why": why}
    show = {"criteria": fact(words["when"], ", ".join(finds)), "action": fact(words["then"], ", ".join(does))}
    return {"show": show}


def visible(text: str) -> bool:
    """Whether it reads on a screen as it is: something to see, and nothing that hides or turns it around."""
    kinds = {unicodedata.category(letter) for letter in text}
    return bool(text.strip()) and not kinds & {"Cf", "Cc", "Zl", "Zp"}
