"""What the names of the calendar's tools do not tell: whether an event reaches somebody else, how it is now,
and what is at the same time."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from genius.rules import Finding, Read, fact, pages

Words = dict[str, str]
PEOPLE = ("attendees", "addedAttendees", "removedAttendeeEmails")
GONE = "could not be found or has been deleted"  # as Google says it


async def see(tool: str, given: dict[str, Any], read: Read, words: Words) -> Finding | None:
    if tool not in ("create_event", "update_event", "delete_event", "respond_to_event"):
        return None
    edges = [given[name] for name in ("startTime", "endTime") if given.get(name)]
    if any(datetime.fromisoformat(edge).tzinfo for edge in edges):
        # With both, Google goes by this one, and the card would show the numbers as if they were of there.
        return {
            "act": "deny",
            "why": "Write the hour of there, with no Z and no offset, and its timeZone apart.",
        }
    calendar = given.get("calendarId") or "primary"
    event: dict[str, Any] = {}
    if "eventId" in given:
        event = await read("get_event", {"eventId": given["eventId"], "calendarId": calendar})
    guests = [mail(guest) for name in PEOPLE for guest in given.get(name) or ()]
    participants = [*(event.get("attendees") or ()), event.get("organizer") or {"self": True}]
    guests += [mail(guest) for guest in participants if not guest.get("self")]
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
        label = words["now"] if tool == "update_event" else words["event"]
        show["eventId"] = fact(label, f"{told(event, here, words)} [{given['eventId']}]")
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
        names = {entry["id"]: entry.get("summary", "") for entry in mine["all"]}
        title = names.get(calendar)
        show["calendarId"] = fact(words["calendar"], f"{title} [{calendar}]" if title else calendar)
    if level := given.get("notificationLevel"):
        show["notificationLevel"] = words["silent" if level == "NONE" else "told"]
    return {"show": show, "also": fact(words["clash"], clash) if clash else ""}


async def news(read: Read, mark: str, words: Words) -> tuple[list[str], str]:
    """What appeared, moved or went away in the next two weeks. The mark has how each one was, and since when
    a change is news: with the days, what was set long ago also comes into those two weeks."""
    zone = words["here"]
    local_time = datetime.now(ZoneInfo(zone))
    start = local_time.replace(tzinfo=None, microsecond=0)
    window = {"startTime": start.isoformat(), "endTime": (start + timedelta(days=14)).isoformat()}
    query = window | {"timeZone": zone, "pageSize": 250}
    events = {
        event["id"]: [event.get("updated") or "", told(event, zone, words), over(event, zone)]
        for event in await pages(read, "list_events", query, "events")
        if event.get("status") != "cancelled"
    }
    since = (local_time - timedelta(hours=1)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    checkpoint = json.dumps({"since": since, "events": events})
    last = json.loads(mark) if mark else {}
    if not mark or {"ids", "from"} <= last.keys():  # replace the old format after a complete read
        return [], checkpoint
    previous = last["events"]
    lines = []
    for event_id, (updated, summary, _) in events.items():
        if event_id in previous:
            if previous[event_id][0] != updated:
                lines.append(f"Changed: {summary} [eventId {event_id}]")
        elif updated >= last["since"]:
            lines.append(f"New: {summary} [eventId {event_id}]")
    for event_id, (_, summary, ended) in previous.items():
        if event_id not in events and datetime.fromisoformat(ended) > local_time:
            lines.append(await left(event_id, summary, read, words))
    return lines, checkpoint


async def left(event_id: str, previous_summary: str, read: Read, words: Words) -> str:
    """An event that is no longer in those two weeks: they took it away, or it went to another day."""
    try:
        event = await read("get_event", {"eventId": event_id})
    except OSError as error:
        if GONE not in str(error):
            raise
        event = {"status": "cancelled"}
    if event.get("status") == "cancelled":
        return f"Gone: {previous_summary}"
    return f"Changed: {told(event, words['here'], words)} [eventId {event_id}]"


async def own(read: Read) -> dict[str, Any]:
    """A matching title is not evidence that a calendar is this person's primary calendar."""
    calendars = (await read("list_calendars", {})).get("calendars") or []
    main = [
        calendar["id"] for calendar in calendars if calendar.get("primary") is True and calendar.get("id")
    ]
    return {"id": main[0] if len(main) == 1 else "primary", "all": calendars}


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
    at = datetime.fromisoformat(edge.get("dateTime") or edge["date"])
    return at if at.tzinfo else at.replace(tzinfo=ZoneInfo(edge.get("timeZone") or zone))


def over(event: dict[str, Any], zone: str) -> str:
    return stamp(event.get("end") or event["start"], zone).isoformat()
