"""What the names of the calendar's tools do not tell: whether an event reaches somebody else, how it is now,
and what is at the same time."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from genius.rules import Read, fact

Words = dict[str, str]
PEOPLE = ("attendees", "addedAttendees", "removedAttendeeEmails")


async def see(tool: str, given: dict[str, Any], read: Read, words: Words) -> dict[str, Any] | None:
    if tool not in ("create_event", "update_event", "delete_event", "respond_to_event"):
        return None
    calendar = given.get("calendarId") or "primary"
    event: dict[str, Any] = {}
    if "eventId" in given:
        event = await read("get_event", {"eventId": given["eventId"], "calendarId": calendar})
    guests = [mail(guest) for name in PEOPLE for guest in given.get(name) or ()]
    there = [*(event.get("attendees") or ()), event.get("organizer") or {"self": True}]
    guests += [mail(guest) for guest in there if not guest.get("self")]
    changes, here = tool in ("create_event", "update_event"), words["here"]
    mine: dict[str, Any] = {"id": "primary", "all": []}
    if guests or calendar != "primary" or not changes:
        mine = await own(read)
    clash, zone = "", str(given.get("timeZone") or here)
    if given.get("startTime") and not given.get("allDay"):
        clash = await same_time(given, zone, read, words)
        if not given.get("timeZone"):  # it would be set at the hour of the calendar, and they said theirs
            there = (await read("list_events", {"calendarId": calendar, "pageSize": 1})).get(
                "timeZone"
            ) or here
            if there != here:
                why = f"Say timeZone. They are in {here}, and this calendar is set to {there}."
                return {"act": "deny", "why": why}
    if changes and {name.lower() for name in (*guests, calendar)} <= {mine["id"].lower(), "primary"}:
        return {"act": "pass", "warn": f"At that time there is already: {clash}." if clash else ""}
    show = {}
    if event:
        show["eventId"] = fact(
            words["now"] if tool == "update_event" else words["event"], told(event, here, words)
        )
    if given.get("startTime"):
        end = given.get("endTime") or given["startTime"]
        text = period(given["startTime"], end, bool(given.get("allDay")), words)
        if zone != here:
            text = words["zone"].format(text=text, zone=zone.split("/")[-1].replace("_", " "))
        show["startTime"] = fact(words["when"], text)
        show |= {name: "" for name in ("endTime", "timeZone", "allDay") if name in given}
    if answer := given.get("responseStatus"):
        show["responseStatus"] = fact(words["answer"], words.get(answer, answer))
    if calendar != "primary":
        names = {one["id"]: one.get("summary", "") for one in mine["all"]}
        show["calendarId"] = fact(words["calendar"], names.get(calendar) or calendar)
    if level := given.get("notificationLevel"):
        show["notificationLevel"] = words["silent" if level == "NONE" else "told"]
    return {"show": show, "also": fact(words["clash"], clash) if clash else ""}


async def news(read: Read, mark: str, words: Words) -> tuple[list[str], str]:
    """What appeared, moved or went away in the next two weeks."""
    now = datetime.now(ZoneInfo(words["here"])).replace(tzinfo=None, microsecond=0)
    window = {"startTime": now.isoformat(), "endTime": (now + timedelta(days=14)).isoformat()}
    page = await read("list_events", window | {"timeZone": words["here"], "pageSize": 100})
    found = {
        one["id"]: [
            one.get("updated") or "",
            told(one, words["here"], words),
            (one.get("end") or {}).get("dateTime"),
        ]
        for one in page.get("events") or ()
        if one.get("status") != "cancelled"
    }
    if not mark:
        return [], json.dumps(found)
    before = json.loads(mark)
    lines = [
        f"{'Changed' if one in before else 'New'}: {found[one][1]} [eventId {one}]"
        for one in found
        if one not in before or before[one][0] != found[one][0]
    ]
    limit = now.replace(tzinfo=ZoneInfo(words["here"]))
    for one in before.keys() - found.keys():  # and not because its time went by
        if before[one][2] and datetime.fromisoformat(before[one][2].replace("Z", "+00:00")) > limit:
            lines.append(f"Gone: {before[one][1]}")
    return lines, json.dumps(found)


async def own(read: Read) -> dict[str, Any]:
    """The calendar of the person, that goes by their own address, and the others they see. Google does not
    say which one it is, so it is the one with the name of the main one, and with two of those, none is."""
    calendars = (await read("list_calendars", {})).get("calendars") or []
    page = await read("list_events", {"pageSize": 1})
    same = [one["id"] for one in calendars if one.get("summary") == page.get("summary")]
    main = same[0] if len(same) == 1 else "primary"
    return {"id": main, "all": calendars}


def mail(guest: Any) -> str:
    return guest.get("email", "") if isinstance(guest, dict) else str(guest)


def told(event: dict[str, Any], here: str, words: Words) -> str:
    """An event in one line, at the hour it has where they are."""
    parts = [" ".join(str(event.get("summary") or "").split()), when(event, here, words)]
    if event.get("location"):
        parts.append(words["where"].format(place=" ".join(str(event["location"]).split())))
    if guests := [mail(guest) for guest in event.get("attendees") or () if not guest.get("self")]:
        parts.append(words["guests"].format(names=", ".join(guests)))
    return ", ".join(part for part in parts if part)


def when(event: dict[str, Any], here: str, words: Words) -> str:
    start, end = event.get("start") or {}, event.get("end") or {}
    if first := start.get("date"):
        return period(first, end.get("date") or first, True, words)
    edges = [stamp(edge, here).astimezone(ZoneInfo(here)).replace(tzinfo=None) for edge in (start, end)]
    return period(edges[0].isoformat(), edges[1].isoformat(), False, words)


def period(start: str, end: str, all_day: bool, words: Words) -> str:
    first, last, days = datetime.fromisoformat(start), datetime.fromisoformat(end), words["days"].split()

    def shape(at: date) -> dict[str, str]:
        return {"day": days[at.weekday()], "date": at.strftime(words["date"])}

    if all_day:
        last -= timedelta(days=1)  # Google counts to the morning after
        text = words["all_day"].format(**shape(first))
        return text if last <= first else words["until"].format(start=text, end=last.strftime(words["date"]))
    hour = (first.strftime(words["hour"]), last.strftime(words["hour"]))
    if first.date() == last.date():
        return words["hours"].format(**shape(first), start=hour[0], end=hour[1])
    return words["until"].format(
        start=f"{first.strftime(words['date'])} {hour[0]}", end=f"{last.strftime(words['date'])} {hour[1]}"
    )


async def same_time(given: dict[str, Any], zone: str, read: Read, words: Words) -> str:
    """What is on the main calendar at that time, but for what is free, declined, or the event itself."""
    window = {"startTime": given["startTime"], "endTime": given.get("endTime") or given["startTime"]}
    page = await read("list_events", window | {"timeZone": zone, "pageSize": 20})
    edges = [datetime.fromisoformat(window[name]) for name in window]
    first, last = (at if at.tzinfo else at.replace(tzinfo=ZoneInfo(zone)) for at in edges)
    found = []
    for event in page.get("events") or ():
        start, end = (event.get(name) or {} for name in ("start", "end"))
        if event.get("id") == given.get("eventId") or not start.get("dateTime") or not end.get("dateTime"):
            continue
        free = event.get("transparency") == "transparent" or event.get("availability") == "AVAILABILITY_FREE"
        me = [guest for guest in event.get("attendees") or () if guest.get("self")]
        no = any(guest.get("responseStatus") == "declined" for guest in me)
        if free or no or event.get("status") == "cancelled":
            continue
        if stamp(start, zone) < last and first < stamp(end, zone):
            short = {name: event.get(name) for name in ("summary", "start", "end")}
            found.append(told(short, words["here"], words))
    return "; ".join(found)


def stamp(edge: dict[str, Any], zone: str) -> datetime:
    at = datetime.fromisoformat(edge["dateTime"])
    return at if at.tzinfo else at.replace(tzinfo=ZoneInfo(edge.get("timeZone") or zone))
