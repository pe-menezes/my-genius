"""What the names of Gmail's tools do not tell: which e-mail an id is, and what a label does.

In Gmail a label is also how an e-mail goes to the trash or to the spam, and a filter acts by itself on every
e-mail from then on, with nobody looking. So a label never puts anything away, and a filter never deletes.
"""

from __future__ import annotations

import json
import unicodedata
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr
from typing import Any

from genius.rules import Read, fact, pages

AWAY = {"TRASH", "SPAM"}
MAY = {
    "addLabelIds": ("STARRED", "IMPORTANT", "CATEGORY_"),
    "removeLabelIds": ("INBOX", "UNREAD"),
}  # what a filter may do, besides the labels of the person
KNOWN = ("criteria", "action")
FEW = 5  # messages of a conversation in what a search finds
Words = dict[str, str]


async def see(tool: str, given: dict[str, Any], read: Read, words: Words) -> dict[str, Any] | None:
    if tool == "create_filter":
        return await filter_of(given, read, words)
    if "label" in tool:
        named = [*given.get("labelIds", ()), *given.get("addLabelIds", ()), *given.get("removeLabelIds", ())]
        if AWAY & {str(name).upper() for name in named}:
            return {"act": "deny", "why": "Use trash_thread or mark_thread_spam: they have to see what goes."}
        return None
    if "threadId" in given:
        thread = await read("get_thread", {"threadId": given["threadId"], "messageFormat": "MINIMAL"})
        return {"show": {"threadId": line(thread["messages"], words)}, "names": names(thread["messages"])}
    if tool in ("reply", "forward") and not (given.get("to") or given.get("cc") or given.get("bcc")):
        return {"act": "deny", "why": "Fill to: they have to see who gets it."}
    if "messageId" in given:
        whole = "PLAIN_TEXT" if tool == "forward" else "MINIMAL"  # only the whole one lists its files
        message = await read("get_message", {"messageId": given["messageId"], "messageFormat": whole})
        text, files = line([message], words), message.get("attachments") or []
        if files:
            text += ", " + words["files"].format(names=", ".join(str(file.get("filename")) for file in files))
        label = {"reply": words["answers"], "forward": words["sends"]}.get(tool, "")
        return {"show": {"messageId": fact(label, text)}, "names": names([message])}
    return None


def names(messages: list[dict[str, Any]]) -> str:
    """Who is in them. Gmail's own question names these, and the card does not have to."""
    found = [message.get(name) for message in messages for name in ("sender", "toRecipients", "ccRecipients")]
    return " ".join(str(one) for one in found if one)


async def news(read: Read, mark: str, words: Words) -> tuple[list[str], str]:
    """The mail that came to the inbox in the last two days, but for what only sells or tells of a network.
    The mark has the ones already seen in them, also when they left the inbox, and where they begin: an old
    conversation comes back whole when somebody answers it."""
    query = "in:inbox newer_than:2d -category:promotions -category:social"
    came: list[dict[str, Any]] = []
    for thread in await pages(read, "search_threads", {"query": query, "pageSize": 50}, "threads"):
        said = thread.get("messages") or []
        if FEW <= len(said) < thread.get("messageCount", 0):
            whole = await read("get_thread", {"threadId": thread["id"], "messageFormat": "MINIMAL"})
            said = whole["messages"]
        came += [one for one in said if "SENT" not in (one.get("labelIds") or ())]
    begins = (datetime.now(UTC) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    seen = json.loads(mark) if mark else {"ids": {}, "from": begins}
    fresh = [one for one in came if one["id"] not in seen["ids"] and one["date"] >= seen["from"]] * bool(mark)
    ids = {name: at for name, at in seen["ids"].items() if at >= begins}
    lines = [
        f"From {one['sender']}, {one['date']}: {one.get('subject') or '-'}. {one.get('snippet') or ''} "
        f"[messageId {one['id']}]"
        for one in sorted(fresh, key=lambda one: str(one["date"]))
    ]
    return lines, json.dumps({"ids": ids | {one["id"]: one["date"] for one in came}, "from": begins})


def line(messages: list[dict[str, Any]], words: Words) -> str:
    """One e-mail, or a conversation of many, in one line: what it is about, from whom and when."""
    first, last = messages[0], messages[-1]
    name, address = parseaddr(str(last["sender"]))
    who = f"{name} <{address}>" if name else address
    about = {"subject": first.get("subject") or words["untitled"], "who": who, "date": last["date"]}
    shape = words["many"] if len(messages) > 1 else words["of"]
    return " ".join(shape.format(**about, number=len(messages)).split())


async def filter_of(given: dict[str, Any], read: Read, words: Words) -> dict[str, Any]:
    criteria, action = given.get("criteria") or {}, given.get("action") or {}
    unknown = [name for name in action if name not in MAY] + [name for name in given if name not in KNOWN]
    if unknown:
        return {"act": "deny", "why": f"A filter here only adds and removes labels. It has no {unknown[0]}."}
    names: dict[str, str] = {}
    if any(str(label).startswith("Label_") for part in MAY for label in action.get(part, ())):
        labels = (await read("list_labels", {}))["labels"]
        names = {one["labelId"]: one["name"] for one in labels if one["labelId"].startswith("Label_")}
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
