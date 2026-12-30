"""What the names of the calendar's tools do not tell: whether an event reaches somebody else, how it is now,
and what is at the same time."""

from __future__ import annotations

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
    changes, mine = tool in ("create_event", "update_event"), {"id": "primary", "timeZone": "", "all": []}
    if guests or calendar != "primary" or not changes:
        mine = await own(read)
    zone = str(given.get("timeZone") or (event.get("start") or {}).get("timeZone") or mine["timeZone"])
    clash = ""
    if given.get("startTime") and not given.get("allDay"):
        clash = await same_time(given, zone, read, words)
    if changes and {name.lower() for name in (*guests, calendar)} <= {mine["id"].lower(), "primary"}:
        return {"act": "pass", "warn": f"At that time there is already: {clash}." if clash else ""}
    show = {}
    if event:
        show["eventId"] = fact(
            words["now"] if tool == "update_event" else words["event"], told(event, zone, words)
        )
    if given.get("startTime"):
        end = given.get("endTime") or given["startTime"]
        text = period(given["startTime"], end, bool(given.get("allDay")), words)
        if zone != mine["timeZone"]:
            text = words["zone"].format(text=text, zone=zone.split("/")[-1].replace("_", " "))
        show["startTime"] = fact(words["when"], text)
        show |= {name: "" for name in ("endTime", "timeZone", "allDay") if name in given}
    if answer := given.get("responseStatus"):
        show["responseStatus"] = fact(words["answer"], words.get(answer, answer))
    if calendar != "primary":
        names = {one["id"]: one.get("summary", "") for one in mine["all"]}
        show["calendarId"] = fact(words["calendar"], names.get(calendar) or calendar)
    if given.get("notificationLevel") == "NONE":
        show["notificationLevel"] = words["silent"]
    return {"show": show, "also": fact(words["clash"], clash) if clash else ""}


async def own(read: Read) -> dict[str, Any]:
    """The calendar of the person, that goes by their own address, and the others they see. Google does not
    say which one it is, so it is the one with the name of the main one, and with two of those, none is."""
    calendars = (await read("list_calendars", {})).get("calendars") or []
    page = await read("list_events", {"pageSize": 1})
    same = [one["id"] for one in calendars if one.get("summary") == page.get("summary")]
    main = same[0] if len(same) == 1 else "primary"
    return {"id": main, "timeZone": page.get("timeZone") or "UTC", "all": calendars}


def mail(guest: Any) -> str:
    return guest.get("email", "") if isinstance(guest, dict) else str(guest)


def told(event: dict[str, Any], zone: str, words: Words) -> str:
    """An event in one line, at the hour that its place has."""
    parts = [" ".join(str(event.get("summary") or "").split()), when(event, zone, words)]
    if event.get("location"):
        parts.append(words["where"].format(place=" ".join(str(event["location"]).split())))
    if guests := [mail(guest) for guest in event.get("attendees") or () if not guest.get("self")]:
        parts.append(words["guests"].format(names=", ".join(guests)))
    return ", ".join(part for part in parts if part)


def when(event: dict[str, Any], zone: str, words: Words) -> str:
    start, end = event.get("start") or {}, event.get("end") or {}
    if first := start.get("date"):
        return period(first, end.get("date") or first, True, words)
    here = ZoneInfo(start.get("timeZone") or zone)  # Google answers in the hour of Greenwich
    first, last = (
        stamp(edge, zone).astimezone(here).replace(tzinfo=None).isoformat() for edge in (start, end)
    )
    return period(first, last, False, words)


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
    page = await read("list_events", window | ({"timeZone": zone} if zone else {}) | {"pageSize": 20})
    zone = zone or page.get("timeZone") or "UTC"
    first, last = (datetime.fromisoformat(window[name]).replace(tzinfo=ZoneInfo(zone)) for name in window)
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
            found.append(told({"summary": event.get("summary"), "start": start, "end": end}, zone, words))
    return "; ".join(found)


def stamp(edge: dict[str, Any], zone: str) -> datetime:
    at = datetime.fromisoformat(edge["dateTime"])
    return at if at.tzinfo else at.replace(tzinfo=ZoneInfo(edge.get("timeZone") or zone))
