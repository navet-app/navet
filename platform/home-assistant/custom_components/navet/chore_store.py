"""Durable Home Assistant authority for the Navet household chores domain.

The browser is a client of this module in native-panel mode.  The add-on has a
separate NJS authority, so this module deliberately stores only Home Assistant
panel data in Home Assistant's private storage area.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import hmac
import html
import json
import re
import secrets
import zlib
from pathlib import Path
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN

CONTRACT_VERSION = 1
SCHEMA_VERSION = 2
STORE_VERSION = 1
WORKSPACE_KEY = "navet.chores"
LAST_GOOD_KEY = "navet.chores.last_good"
HISTORY_KEY = "navet.chores.history"
JOURNAL_KEY = "navet.chores.journal"
SECURITY_KEY = "navet.chores.security"
ALERT_KEY = "navet.chores.alert_key"
MAX_ACTIVITY_ITEMS = 5000
MAX_OUTBOX_ITEMS = 5000
MAX_JOURNAL_ITEMS = 500
MAX_HISTORY_ITEMS = 100_000
MAX_WORKSPACE_BYTES = 2 * 1024 * 1024
MAX_JOURNAL_BYTES = 512 * 1024
MAX_HISTORY_BYTES = 64 * 1024 * 1024
MAX_SECURITY_BYTES = 16 * 1024
RETENTION_DAYS = 90
MATERIALIZATION_DAYS = 45
BACKGROUND_INTERVAL = timedelta(seconds=60)
MANAGEMENT_SESSION_SECONDS = 30 * 60
PIN_PATTERN = set("0123456789")

AUTOMATION_EVENT_TYPES = {
    "occurrence_created",
    "due",
    "overdue",
    "claimed",
    "completed",
    "approved",
    "rejected",
    "skipped",
    "reopened",
    "reassigned",
    "missed",
}

DEFAULT_RETENTION = {"maxAgeDays": 730, "maxEvents": 50_000}


class ChoreAuthorityError(Exception):
    """Expected, user-visible authority error."""

    code = "invalid_request"


class ChoreConflictError(ChoreAuthorityError):
    """The client wrote against an old revision."""

    code = "stale_revision"


class ChoreCommandExpiredError(ChoreAuthorityError):
    """The retained command identities cannot prove that a retry is safe."""

    code = "command_expired"


class ChoreStorageError(ChoreAuthorityError):
    """The durable workspace cannot currently be read or written."""

    code = "storage_unavailable"



def _pack_storage(value: Any) -> Any:
    serialized = json.dumps(value, separators=(",", ":")).encode()
    if len(serialized) > MAX_HISTORY_BYTES:
        raise ChoreStorageError("Chore expanded storage is too large")
    if len(serialized) < 32 * 1024:
        return value
    packed = {"storageEncoding": "deflate-v1", "uncompressedBytes": len(serialized),
        "checksum": hashlib.sha256(serialized).hexdigest(),
        "payload": base64.b64encode(zlib.compress(serialized)).decode("ascii")}
    return packed if len(json.dumps(packed, separators=(",", ":")).encode()) < len(serialized) * 0.9 else value


def _unpack_storage(value: Any, max_bytes: int = MAX_HISTORY_BYTES) -> Any:
    if not isinstance(value, Mapping) or "storageEncoding" not in value:
        return value
    length = value.get("uncompressedBytes")
    checksum = value.get("checksum")
    if (value.get("storageEncoding") != "deflate-v1" or type(length) is not int
        or not 0 <= length <= max_bytes or not isinstance(checksum, str)
        or len(checksum) != 64 or any(char not in "0123456789abcdef" for char in checksum)
        or not isinstance(value.get("payload"), str)):
        raise ChoreStorageError("Chore compressed storage is invalid")
    try:
        inflater = zlib.decompressobj()
        serialized = inflater.decompress(base64.b64decode(value["payload"], validate=True), length + 1)
        if (len(serialized) != length or not inflater.eof or inflater.unused_data or inflater.unconsumed_tail
            or hashlib.sha256(serialized).hexdigest() != checksum):
            raise ValueError("Invalid compressed payload")
        return json.loads(serialized)
    except (ValueError, zlib.error) as err:
        raise ChoreStorageError("Chore compressed storage is corrupt") from err

def _now() -> datetime:
    return dt_util.utcnow().replace(tzinfo=timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_time(value: str) -> tuple[int, int]:
    try:
        hour, minute = value.split(":", 1)
        result = int(hour), int(minute)
    except (AttributeError, ValueError):
        raise ChoreAuthorityError(f"Invalid chore time: {value}") from None
    if not (0 <= result[0] <= 23 and 0 <= result[1] <= 59):
        raise ChoreAuthorityError(f"Invalid chore time: {value}")
    return result


def _parse_iso(value: str) -> datetime:
    if not isinstance(value, str):
        raise ChoreAuthorityError("Invalid chore timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ChoreAuthorityError("Invalid chore timestamp") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _zone(value: str) -> ZoneInfo:
    try:
        return ZoneInfo(value or "UTC")
    except ZoneInfoNotFoundError:
        raise ChoreAuthorityError(f"Unsupported chore time zone: {value}") from None


def _empty_data() -> dict[str, Any]:
    return {
        "schemaVersion": SCHEMA_VERSION,
        "participantsById": {},
        "definitionsById": {},
        "occurrencesById": {},
        "activity": [],
        "outbox": [],
        "historyRetention": dict(DEFAULT_RETENTION),
        "experience": {
            "version": 2,
            "gamificationMode": "off",
            "presentationByDefinitionId": {},
            "missionsById": {},
            "rewardGoalsById": {},
            "earnedPointsByParticipant": {},
            "householdBonusPoints": 0,
            "awardedMissionIds": [],
            "rewardRequestsById": {},
            "pointTransactions": [],
            "badgesById": {},
            "achievementsById": {},
            "progressAwards": [],
        },
    }


def _repair_rotation_cursor(definition: Mapping[str, Any]) -> None:
    assignment = definition.get("assignment")
    if not isinstance(assignment, dict) or "rotationCursor" not in assignment:
        return
    cursor = assignment["rotationCursor"]
    if isinstance(cursor, bool) or not isinstance(cursor, int) or cursor < 0:
        if assignment.get("mode") == "rotation":
            assignment["rotationCursor"] = 0
        else:
            assignment.pop("rotationCursor", None)


def _validate_rotation_fields(definition: Mapping[str, Any]) -> None:
    assignment = definition.get("assignment", {})
    if not isinstance(assignment, Mapping):
        raise ChoreAuthorityError("Chore assignment is invalid")
    schedule = definition.get("schedule") or {}
    if schedule.get("frequency") == "hourly" and (
        type(schedule.get("intervalHours")) is not int or
        not 1 <= schedule["intervalHours"] <= 8760
    ):
        raise ChoreAuthorityError("Chore hourly interval is invalid")
    if assignment.get("rotationStrategy", "ordered") not in ("ordered", "fair"):
        raise ChoreAuthorityError("Chore rotation strategy is invalid")
    claim = definition.get("claimPolicy") or {}
    if not isinstance(claim, Mapping):
        raise ChoreAuthorityError("Chore claim policy is invalid")
    opens_before = claim.get("opensBeforeMinutes")
    if opens_before is not None and (type(opens_before) is not int or opens_before < 0):
        raise ChoreAuthorityError("Chore claim window is invalid")
    if claim.get("pendingApproval", "allow") not in ("allow", "block"):
        raise ChoreAuthorityError("Chore pending claim policy is invalid")
    approval = definition.get("approval") or {}
    if approval.get("resetClaimOnReject") is not None and type(approval["resetClaimOnReject"]) is not bool:
        raise ChoreAuthorityError("Chore approval reset policy is invalid")
    standby = assignment.get("standbyParticipantIds", [])
    if not isinstance(standby, list) or any(not isinstance(item, str) or not item for item in standby):
        raise ChoreAuthorityError("Chore standby is invalid")
    if any(item in assignment.get("participantIds", []) for item in standby):
        raise ChoreAuthorityError("Chore standby must differ from the primary assignment")
    overrides = assignment.get("participantScheduleOverrides") or {}
    if not isinstance(overrides, Mapping) or any(
        not isinstance(item, Mapping) or
        (item.get("dueDateOffsetDays") is not None and
         (type(item["dueDateOffsetDays"]) is not int or not 0 <= item["dueDateOffsetDays"] <= 365))
        for item in overrides.values()
    ):
        raise ChoreAuthorityError("Chore personal due date is invalid")
    if assignment.get("rotationCadence", "scheduled_day") not in ("scheduled_day", "weekly"):
        raise ChoreAuthorityError("Chore rotation cadence is invalid")
    rotation_day = assignment.get("rotationDayOfWeek", 1)
    if type(rotation_day) is not int or not 0 <= rotation_day <= 6:
        raise ChoreAuthorityError("Chore rotation weekday is invalid")


def _normalize_data(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ChoreStorageError("Chore workspace data is invalid")
    if value.get("schemaVersion") == 1:
        data = dict(value)
        data["schemaVersion"] = SCHEMA_VERSION
        data["outbox"] = []
        data["historyRetention"] = dict(DEFAULT_RETENTION)
        data["experience"] = _empty_data()["experience"]
        value = data
    if value.get("schemaVersion") != SCHEMA_VERSION:
        raise ChoreStorageError("Unsupported chore workspace schema")
    if (
        not isinstance(value.get("participantsById"), Mapping)
        or not isinstance(value.get("definitionsById"), Mapping)
        or not isinstance(value.get("occurrencesById"), Mapping)
        or not isinstance(value.get("activity"), list)
        or not isinstance(value.get("outbox"), list)
        or len(value["activity"]) > MAX_ACTIVITY_ITEMS
        or len(value["outbox"]) > MAX_OUTBOX_ITEMS
        or any(not _valid_activity(item) for item in value["activity"])
        or any(not _valid_outbox_item(item) for item in value["outbox"])
    ):
        raise ChoreStorageError("Chore workspace data is invalid")
    data = json.loads(json.dumps(value))
    for occurrence in data["occurrencesById"].values():
        # Completions stored before this repair wrote `missedAt: null`, which clients reject.
        if isinstance(occurrence, dict) and "missedAt" in occurrence and occurrence["missedAt"] is None:
            del occurrence["missedAt"]
        if isinstance(occurrence, Mapping) and "supersededAt" in occurrence:
            try:
                _parse_iso(occurrence["supersededAt"])
            except (TypeError, ValueError, ChoreAuthorityError) as err:
                raise ChoreStorageError("Chore supersession timestamp is invalid") from err
    for participant in data["participantsById"].values():
        if isinstance(participant, Mapping) and participant.get("resumeAt"):
            try:
                if not participant.get("pausedAt") or _parse_iso(participant["resumeAt"]) <= _parse_iso(participant["pausedAt"]):
                    raise ChoreStorageError("Chore resume date is invalid")
            except (TypeError, ValueError) as err:
                raise ChoreStorageError("Chore resume date is invalid") from err
    for definition in data["definitionsById"].values():
        if isinstance(definition, Mapping):
            _repair_rotation_cursor(definition)
            try:
                _validate_rotation_fields(definition)
            except ChoreAuthorityError as err:
                raise ChoreStorageError(str(err)) from err
    data.setdefault("historyRetention", dict(DEFAULT_RETENTION))
    data.setdefault("experience", _empty_data()["experience"])
    experience = data["experience"]
    if not isinstance(experience, Mapping):
        raise ChoreStorageError("Chore experience data is invalid")
    if experience.get("version") == 1:
        previous_balances = experience.get("earnedPointsByParticipant") or {}
        if not isinstance(previous_balances, Mapping):
            raise ChoreStorageError("Chore experience data is invalid")
        balances = dict(previous_balances)
        if experience.get("gamificationMode") != "off" and not balances:
            for occurrence in data["occurrencesById"].values():
                if not isinstance(occurrence, Mapping) or occurrence.get("status") != "done" or not occurrence.get("completedBy"):
                    continue
                metadata = experience.get("presentationByDefinitionId", {}).get(occurrence.get("definitionId"), {})
                points = metadata.get("points", 0) if isinstance(metadata, Mapping) else 0
                if type(points) is int:
                    participant_id = str(occurrence["completedBy"])
                    balances[participant_id] = balances.get(participant_id, 0) + points
        data["experience"] = {**_empty_data()["experience"], **experience, "version": 2,
            "earnedPointsByParticipant": balances,
            "pointTransactions": [{"id": f"opening:{participant_id}", "participantId": participant_id,
                "pointsDelta": points, "kind": "opening_balance",
                "timestamp": "1970-01-01T00:00:00.000Z"} for participant_id, points in balances.items()]}
    elif experience.get("version") != 2:
        raise ChoreStorageError("Chore experience data is invalid")
    if "pointProgress" in data["experience"] and not _valid_point_progress(data["experience"]["pointProgress"]):
        raise ChoreStorageError("Chore experience data is invalid")
    retention = data["historyRetention"]
    if (
        not isinstance(retention, Mapping)
        or not isinstance(retention.get("maxAgeDays"), int)
        or not 30 <= retention["maxAgeDays"] <= 3650
        or not isinstance(retention.get("maxEvents"), int)
        or not 1000 <= retention["maxEvents"] <= 100000
    ):
        raise ChoreStorageError("Chore history retention policy is invalid")
    return data


def _valid_timestamp(value: Any) -> bool:
    try:
        _parse_iso(value)
    except ChoreAuthorityError:
        return False
    return True


def _valid_activity(value: Any) -> bool:
    return (
        isinstance(value, Mapping)
        and isinstance(value.get("commandId"), str)
        and 0 < len(value["commandId"]) <= 200
        and isinstance(value.get("type"), str)
        and _valid_timestamp(value.get("timestamp"))
        and (
            "pointsDelta" not in value
            or (
                isinstance(value["pointsDelta"], int)
                and not isinstance(value["pointsDelta"], bool)
                and abs(value["pointsDelta"]) <= 10_000
            )
        )
        and all(
            key not in value or isinstance(value[key], str)
            for key in (
                "occurrenceId",
                "definitionId",
                "participantId",
                "actorParticipantId",
                "reason",
            )
        )
    )


def _storage_size(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":")).encode())


def _bookkeeping(kind: str) -> bool:
    return kind in ("workspace_materialized", "outbox_delivery_updated")


def _compact_activity(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    retained = []
    for event in events:
        if _bookkeeping(event["type"]) or event["id"] in seen:
            continue
        seen.add(event["id"])
        retained.append(event)
    return retained


def _compact_workspace(data: dict[str, Any]) -> dict[str, Any]:
    activity = _compact_activity(data.get("activity", []))
    by_id: dict[str, dict[str, Any]] = {}
    for item in data.get("outbox", []):
        if _bookkeeping(item.get("eventType", "")):
            continue
        old = by_id.get(item["id"])
        if old is None or (old.get("status") != "delivered" and (
            item.get("status") == "delivered" or item.get("attempts", 0) > old.get("attempts", 0)
        )):
            by_id[item["id"]] = item
    outbox = list(by_id.values())
    return data if activity == data.get("activity", []) and outbox == data.get("outbox", []) else {
        **data, "activity": activity, "outbox": outbox,
    }


def _compact_history(history: dict[str, Any]) -> dict[str, Any]:
    sequenced = "eventCursors" in history and "nextCursor" in history
    if ("eventCursors" in history or "nextCursor" in history) and (
        not sequenced or not isinstance(history["eventCursors"], dict)
        or type(history["nextCursor"]) is not int or history["nextCursor"] < 0
    ):
        raise ChoreStorageError("Chore history cursors are invalid")
    next_cursor = history["nextCursor"] if sequenced else len(history["events"])
    originals: dict[str, int] = {}
    last_saved = 0
    for index, event in enumerate(history["events"]):
        if event["id"] in originals:
            continue
        saved = history["eventCursors"].get(event["id"]) if sequenced else None
        if saved is not None:
            if type(saved) is not int or saved <= last_saved or saved > history["nextCursor"]:
                raise ChoreStorageError("Chore history cursors are invalid")
            last_saved = saved
        if saved is None:
            if sequenced:
                next_cursor += 1
            saved = next_cursor if sequenced else index + 1
        originals[event["id"]] = saved
    events = _compact_activity(history["events"])
    return {"contractVersion": CONTRACT_VERSION, "events": events,
        "eventCursors": {event["id"]: originals[event["id"]] for event in events},
        "nextCursor": next_cursor}


def _history_page(history: dict[str, Any], message: Mapping[str, Any]) -> dict[str, Any]:
    after = max(0, int(message.get("after", 0)))
    limit = min(500, max(1, int(message.get("limit", 200))))
    end = history.get("nextCursor", len(history["events"]))
    cursor = min(after, end)
    requested = message.get("types") or []
    if isinstance(requested, str):
        requested = requested.split(",")
    types = set(requested) & set(AUTOMATION_EVENT_TYPES) or set(AUTOMATION_EVENT_TYPES)
    events = []
    index = 0
    while index < len(history["events"]) and len(events) < limit:
        event = history["events"][index]
        position = history.get("eventCursors", {}).get(event["id"], index + 1)
        index += 1
        if position <= cursor:
            continue
        cursor = position
        if event["type"] not in types:
            continue
        if message.get("occurrenceId") and event.get("occurrenceId") != message["occurrenceId"]:
            continue
        if message.get("definitionId") and event.get("definitionId") != message["definitionId"]:
            continue
        events.append(event)
    if index == len(history["events"]) and len(events) < limit:
        cursor = end
    return {"contractVersion": CONTRACT_VERSION, "events": events,
        "cursor": str(cursor), "hasMore": cursor < end}


def _decode_history_storage(value: Any) -> dict[str, Any]:
    """A corrupt rebuildable sidecar must not prevent workspace recovery."""
    decoded = _unpack_storage(value)
    if (not isinstance(decoded, Mapping) or decoded.get("contractVersion") != CONTRACT_VERSION
        or not isinstance(decoded.get("events"), list) or len(decoded["events"]) > MAX_HISTORY_ITEMS
        or any(not _valid_activity(event) or not isinstance(event.get("id"), str)
            or not event["id"] for event in decoded["events"])):
        raise ChoreStorageError("Chore history is invalid")
    return dict(decoded)


def _valid_outbox_item(value: Any) -> bool:
    return (
        isinstance(value, Mapping)
        and isinstance(value.get("id"), str)
        and bool(value["id"])
        and isinstance(value.get("activityId"), str)
        and bool(value["activityId"])
        and isinstance(value.get("eventType"), str)
        and value.get("status") in {"pending", "delivered", "failed"}
        and isinstance(value.get("attempts"), int)
        and value["attempts"] >= 0
        and _valid_timestamp(value.get("createdAt"))
        and _valid_timestamp(value.get("nextAttemptAt"))
    )


def _activity(command_id: str, timestamp: str, event_type: str, **fields: Any) -> dict[str, Any]:
    result = {
        "id": f"activity:{command_id}",
        "commandId": command_id,
        "type": event_type,
        "timestamp": timestamp,
    }
    result.update({key: value for key, value in fields.items() if value is not None})
    return result


def _outbox(activity: Mapping[str, Any]) -> dict[str, Any]:
    timestamp = str(activity["timestamp"])
    return {
        "id": f"outbox:{activity['id']}",
        "activityId": activity["id"],
        "eventType": activity["type"],
        "status": "pending",
        "attempts": 0,
        "createdAt": timestamp,
        "nextAttemptAt": timestamp,
        **({key: activity[key] for key in ("occurrenceId", "participantId") if key in activity}),
    }


def _next_delivery_at(
    timestamp: datetime,
    participant: Mapping[str, Any],
    fallback_time_zone: str,
) -> str:
    preferences = participant.get("reminderPreferences") or {}
    quiet_hours = preferences.get("quietHours") or {}
    if not quiet_hours or quiet_hours.get("start") == quiet_hours.get("end"):
        return _iso(timestamp)
    time_zone = str(quiet_hours.get("timeZone") or fallback_time_zone or "UTC")
    local = timestamp.astimezone(_zone(time_zone))
    start_hour, start_minute = _parse_time(str(quiet_hours.get("start")))
    end_hour, end_minute = _parse_time(str(quiet_hours.get("end")))
    current_minutes = local.hour * 60 + local.minute
    start_minutes = start_hour * 60 + start_minute
    end_minutes = end_hour * 60 + end_minute
    crosses_midnight = start_minutes > end_minutes
    inside = (
        current_minutes >= start_minutes or current_minutes < end_minutes
        if crosses_midnight
        else start_minutes <= current_minutes < end_minutes
    )
    if not inside:
        return _iso(timestamp)
    end_date = local.date()
    if crosses_midnight and current_minutes >= start_minutes:
        end_date += timedelta(days=1)
    quiet_end = datetime(
        end_date.year,
        end_date.month,
        end_date.day,
        end_hour,
        end_minute,
        tzinfo=_zone(time_zone),
    )
    return _iso(quiet_end)


def _reminder_outbox(
    definition: Mapping[str, Any],
    occurrence: Mapping[str, Any],
    participant: Mapping[str, Any],
    event_type: str,
    event_key: str,
    timestamp: datetime,
) -> dict[str, Any]:
    preferences = participant.get("reminderPreferences") or {}
    destination = preferences.get("destination") or {}
    return {
        "id": f"outbox:reminder:{event_key}:{participant['id']}",
        "activityId": f"scheduler:{event_key}",
        "eventType": event_type,
        "status": "pending",
        "attempts": 0,
        "createdAt": _iso(timestamp),
        "nextAttemptAt": _next_delivery_at(
            timestamp,
            participant,
            str((definition.get("schedule") or {}).get("timeZone") or "UTC"),
        ),
        "occurrenceId": occurrence["id"],
        "occurrenceUpdatedAt": occurrence.get("updatedAt"),
        "participantId": participant["id"],
        "destination": destination.get("type", "in_app"),
        **(
            {"destinationTarget": destination["target"]}
            if destination.get("target")
            else {}
        ),
    }


def _participant_paused(participant: Mapping[str, Any], at: datetime) -> bool:
    paused_at = participant.get("pausedAt")
    if not paused_at:
        return False
    resume_at = participant.get("resumeAt")
    return _parse_iso(paused_at) <= at and (not resume_at or at < _parse_iso(resume_at))


def _active_manager(data: Mapping[str, Any], participant_id: str) -> bool:
    participant = data["participantsById"].get(participant_id)
    return bool(
        isinstance(participant, Mapping)
        and not _participant_paused(participant, _now())
        and "manage" in participant.get("capabilities", [])
    )


def _require_manager(data: Mapping[str, Any], participant_id: str) -> None:
    if not _active_manager(data, participant_id):
        raise ChoreAuthorityError("Only a household manager can change chores and profiles")


def _require_capability(data: Mapping[str, Any], participant_id: str, capability: str, at: datetime | None = None) -> Mapping[str, Any]:
    participant = data["participantsById"].get(participant_id)
    if not isinstance(participant, Mapping) or _participant_paused(participant, at or _now()):
        raise ChoreAuthorityError("Chore participant is not active")
    if capability not in participant.get("capabilities", []):
        raise ChoreAuthorityError(f"Chore participant cannot {capability} chores")
    return participant


def _occurrence_id(definition_id: str, scheduled_at: str, slot: str) -> str:
    return f"{definition_id}:{scheduled_at}:{slot}"


def _scheduled_at(local_date: date, time_value: str, time_zone: str) -> datetime:
    hour, minute = _parse_time(time_value)
    return datetime(
        local_date.year,
        local_date.month,
        local_date.day,
        hour,
        minute,
        tzinfo=_zone(time_zone),
    ).astimezone(timezone.utc)


def _date_keys(definition: Mapping[str, Any], start: datetime, end: datetime) -> list[date]:
    schedule = definition.get("schedule", {})
    if not isinstance(schedule, Mapping):
        return []
    time_zone = str(schedule.get("timeZone") or "UTC")
    local_start = start.astimezone(_zone(time_zone)).date()
    local_end = end.astimezone(_zone(time_zone)).date()
    frequency = schedule.get("frequency")
    if frequency == "once":
        try:
            candidate = date.fromisoformat(str(schedule["date"]))
        except (KeyError, ValueError):
            return []
        return [candidate] if local_start <= candidate <= local_end else []
    try:
        cursor = date.fromisoformat(str(schedule.get("startDate")))
    except ValueError:
        return []
    end_date = date.fromisoformat(str(schedule["endDate"])) if schedule.get("endDate") else None
    excluded = set(str(item) for item in schedule.get("excludedDates", []))
    result: list[date] = []
    while cursor <= local_end:
        if cursor >= local_start and (end_date is None or cursor <= end_date) and cursor.isoformat() not in excluded:
            days = (cursor - date.fromisoformat(str(schedule.get("startDate")))).days
            weekday = (cursor.weekday() + 1) % 7
            include = False
            if frequency == "daily":
                include = days % max(1, int(schedule.get("intervalDays", 1))) == 0
                days_of_week = schedule.get("daysOfWeek")
                include = include and (not days_of_week or weekday in days_of_week)
            elif frequency == "weekly":
                include = (days // 7) % max(1, int(schedule.get("intervalWeeks", 1))) == 0 and weekday in schedule.get("daysOfWeek", [])
            elif frequency == "monthly":
                nth = schedule.get("nthWeekday")
                if isinstance(nth, Mapping):
                    ordinal = int(nth.get("ordinal", 0))
                    if weekday == int(nth.get("weekday", -1)):
                        if ordinal == -1:
                            include = (cursor + timedelta(days=7)).month != cursor.month
                        else:
                            include = ((cursor.day - 1) // 7) + 1 == ordinal
                else:
                    import calendar

                    include = cursor.day == min(int(schedule.get("dayOfMonth", 1)), calendar.monthrange(cursor.year, cursor.month)[1])
            if include:
                result.append(cursor)
        cursor += timedelta(days=1)
    return result


def _assignment_slots(definition: Mapping[str, Any], data: Mapping[str, Any], index: int, at: datetime | None = None) -> list[tuple[str, list[str]]]:
    assignment = definition.get("assignment", {})
    def active(candidate_ids: list[str]) -> list[str]:
        return [
            item for item in candidate_ids
            if item in data["participantsById"]
            and not (
                data["participantsById"][item].get("pausedAt") and (
                    at is None or (
                        _parse_iso(data["participantsById"][item]["pausedAt"]) <= at and
                        (not data["participantsById"][item].get("resumeAt") or
                         at < _parse_iso(data["participantsById"][item]["resumeAt"]))
                    )
                )
            )
            and "complete" in data["participantsById"][item].get("capabilities", [])
        ]
    ids = active(assignment.get("participantIds", []))
    if not ids:
        if assignment.get("mode") == "person":
            standby = active(assignment.get("standbyParticipantIds", []))
            if standby:
                return [("standby", [standby[0]])]
        return []
    mode = assignment.get("mode")
    if mode == "everyone":
        return [(item, [item]) for item in ids]
    if mode == "rotation":
        stored_cursor = assignment.get("rotationCursor", 0)
        cursor = (
            stored_cursor
            if isinstance(stored_cursor, int) and not isinstance(stored_cursor, bool)
            else 0
        )
        cursor = max(0, cursor)
        if assignment.get("rotationStrategy") == "fair":
            counts: dict[str, int] = {item: 0 for item in ids}
            for occurrence in data["occurrencesById"].values():
                if occurrence.get("definitionId") == definition.get("id") and occurrence.get("status") not in {"skipped", "missed"}:
                    assignees = [occurrence["completedBy"]] if occurrence.get("status") == "done" and occurrence.get("completedBy") else occurrence.get("assigneeIds", [])
                    for participant_id in assignees:
                        if participant_id in counts:
                            counts[participant_id] += 1
            ordered = ids[cursor:] + ids[:cursor]
            item = min(ordered, key=lambda participant_id: counts[participant_id])
        else:
            item = ids[(cursor + index) % len(ids)]
        return [(item, [item])]
    if mode == "person":
        return [(ids[0], [ids[0]])]
    return [("shared", ids)]


def _rotation_index_for_date(
    dates: list[date], index: int, reset: str | None,
    cadence: str | None = None, start_date: str | None = None,
    day_of_week: int = 1,
) -> int:
    """Match the core/NJS calendar rotation and reset semantics."""
    if cadence == "weekly":
        anchor = date.fromisoformat(start_date) if start_date else dates[0]
        anchor -= timedelta(days=(anchor.weekday() + 1 - day_of_week) % 7)
        current = dates[index] - timedelta(days=(dates[index].weekday() + 1 - day_of_week) % 7)
        return max(0, (current - anchor).days // 7)
    if reset not in {"weekly", "monthly"}:
        return index

    def group(candidate: date) -> str:
        if reset == "monthly":
            return candidate.strftime("%Y-%m")
        return (candidate - timedelta(days=candidate.weekday())).isoformat()

    expected = group(dates[index])
    first = index
    while first > 0 and group(dates[first - 1]) == expected:
        first -= 1
    return index - first


def _next_imported_id(source_id: str, occupied: set[str]) -> str:
    if source_id not in occupied:
        return source_id
    index = 2
    while f"{source_id}~import-{index}" in occupied:
        index += 1
    return f"{source_id}~import-{index}"


def _merge_imported_workspace(
    current: Mapping[str, Any],
    current_events: list[dict[str, Any]],
    imported: Mapping[str, Any],
    imported_events: list[dict[str, Any]],
    timestamp: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Merge an interchange document without replacing colliding identities."""
    data = json.loads(json.dumps(current))
    participant_map: dict[str, str] = {}
    occupied_participants = set(data["participantsById"])
    for source in imported["participantsById"].values():
        source_id = str(source["id"])
        if data["participantsById"].get(source_id) == source:
            participant_map[source_id] = source_id
            continue
        target_id = _next_imported_id(source_id, occupied_participants)
        occupied_participants.add(target_id)
        participant_map[source_id] = target_id
        data["participantsById"][target_id] = {
            **json.loads(json.dumps(source)),
            "id": target_id,
            "updatedAt": timestamp,
        }

    definition_map: dict[str, str] = {}
    occupied_definitions = set(data["definitionsById"])
    for source in imported["definitionsById"].values():
        remapped = json.loads(json.dumps(source))
        assignment = remapped.get("assignment", {})
        assignment["participantIds"] = [
            participant_map.get(item, item)
            for item in assignment.get("participantIds", [])
        ]
        if isinstance(assignment.get("standbyParticipantIds"), list):
            assignment["standbyParticipantIds"] = [
                participant_map.get(item, item)
                for item in assignment["standbyParticipantIds"]
            ]
        overrides = assignment.get("participantScheduleOverrides")
        if isinstance(overrides, Mapping):
            assignment["participantScheduleOverrides"] = {
                participant_map.get(item, item): value
                for item, value in overrides.items()
            }
        approval = remapped.get("approval", {})
        approval["approverIds"] = [
            participant_map.get(item, item)
            for item in approval.get("approverIds", [])
        ]
        remapped["updatedAt"] = timestamp
        source_id = str(source["id"])
        if data["definitionsById"].get(source_id) == remapped:
            definition_map[source_id] = source_id
            continue
        target_id = _next_imported_id(source_id, occupied_definitions)
        occupied_definitions.add(target_id)
        definition_map[source_id] = target_id
        remapped["id"] = target_id
        data["definitionsById"][target_id] = remapped

    # Add configuration with remapped references; retain destination earned progress.
    experience = data.setdefault("experience", _empty_data()["experience"])
    source_experience = imported.get("experience")
    if source_experience:
        if not current["definitionsById"]:
            for key in ("gamificationMode", "setupStartedAt", "setupCompletedAt"):
                if key in source_experience:
                    experience[key] = source_experience[key]
                else:
                    experience.pop(key, None)
        for source_id, metadata in source_experience["presentationByDefinitionId"].items():
            experience["presentationByDefinitionId"][definition_map.get(source_id, source_id)] = json.loads(json.dumps(metadata))
        progress_target_ids = set(experience["badgesById"]) | set(experience["achievementsById"])
        progress_target_ids.update(award["targetId"] for award in experience["progressAwards"])
        mission_map: dict[str, str] = {}
        progress_target_map: dict[str, list[str]] = {}
        for name in ("missionsById", "rewardGoalsById", "badgesById", "achievementsById"):
            occupied = progress_target_ids if name in ("badgesById", "achievementsById") else set(experience[name])
            if name == "missionsById":
                occupied.update(experience.get("awardedMissionIds", []))
            for source in source_experience[name].values():
                item = json.loads(json.dumps(source))
                if isinstance(item.get("definitionIds"), list):
                    item["definitionIds"] = [definition_map.get(key, key) for key in item["definitionIds"]]
                if item.get("participantId"):
                    item["participantId"] = participant_map.get(item["participantId"], item["participantId"])
                if experience[name].get(item["id"]) != item:
                    item["id"] = _next_imported_id(item["id"], occupied)
                    occupied.add(item["id"])
                    experience[name][item["id"]] = item
                if name == "missionsById":
                    mission_map[source["id"]] = item["id"]
                if name in ("badgesById", "achievementsById"):
                    progress_target_map.setdefault(source["id"], []).append(item["id"])
        awarded_mission_ids = experience.setdefault("awardedMissionIds", [])
        for source_id in source_experience.get("awardedMissionIds", []):
            target_id = mission_map.get(source_id)
            if target_id and target_id not in awarded_mission_ids:
                awarded_mission_ids.append(target_id)
        award_ids = {award["id"] for award in experience["progressAwards"]}
        for award in source_experience["progressAwards"]:
            participant_id = participant_map.get(award["participantId"])
            if not participant_id:
                continue
            for target_id in progress_target_map.get(award["targetId"], []):
                award_id = f"progress:{target_id}:{participant_id}:{award['cycleKey']}"
                if award_id in award_ids:
                    continue
                award_ids.add(award_id)
                experience["progressAwards"].append({**award, "id": award_id, "targetId": target_id, "participantId": participant_id})

    occurrence_map: dict[str, str] = {}
    occupied_occurrences = set(data["occurrencesById"])
    imported_occurrences: list[dict[str, Any]] = []
    for source in imported["occurrencesById"].values():
        source_id = str(source["id"])
        target_id = _next_imported_id(source_id, occupied_occurrences)
        occupied_occurrences.add(target_id)
        occurrence_map[source_id] = target_id
        remapped = {
            **json.loads(json.dumps(source)),
            "id": target_id,
            "definitionId": definition_map.get(
                str(source.get("definitionId", "")), source.get("definitionId")
            ),
            "assigneeIds": [
                participant_map.get(item, item)
                for item in source.get("assigneeIds", [])
            ],
            "updatedAt": timestamp,
        }
        for key in ("claimedBy", "completedBy", "approvedBy", "skippedBy"):
            if remapped.get(key):
                remapped[key] = participant_map.get(remapped[key], remapped[key])
        imported_occurrences.append(remapped)
    for occurrence in imported_occurrences:
        for key in ("carriedForwardFrom", "carriedForwardTo"):
            if occurrence.get(key) in occurrence_map:
                occurrence[key] = occurrence_map[occurrence[key]]
        data["occurrencesById"][occurrence["id"]] = occurrence

    events = json.loads(json.dumps(current_events))
    occupied_events = {str(item.get("id", "")) for item in events}
    additions: list[dict[str, Any]] = []
    for source in imported_events:
        remapped = json.loads(json.dumps(source))
        source_id = str(source.get("id", ""))
        remapped["id"] = _next_imported_id(source_id, occupied_events)
        occupied_events.add(remapped["id"])
        remapped["commandId"] = f"import:{source['commandId']}"
        for key, identity_map in (
            ("occurrenceId", occurrence_map),
            ("definitionId", definition_map),
            ("participantId", participant_map),
            ("actorParticipantId", participant_map),
        ):
            if remapped.get(key):
                remapped[key] = identity_map.get(remapped[key], remapped[key])
        for key in ("assigneeIds", "previousAssigneeIds"):
            if isinstance(remapped.get(key), list):
                remapped[key] = [
                    participant_map.get(item, item) for item in remapped[key]
                ]
        additions.append(remapped)
        events.append(remapped)
    data["activity"] = (list(data.get("activity", [])) + additions)[
        -MAX_ACTIVITY_ITEMS:
    ]
    data["outbox"] = list(current.get("outbox", []))
    return data, events


def _vacation_reschedule(data: dict[str, Any], action: Mapping[str, Any], timestamp: str,
                         command_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    actor = str(action.get("actorParticipantId", ""))
    _require_manager(data, actor)
    participant_id = str(action.get("participantId", ""))
    participant = data["participantsById"].get(participant_id)
    if not isinstance(participant, Mapping) or not participant.get("pausedAt") or not participant.get("resumeAt"):
        raise ChoreAuthorityError("A scheduled return is required")
    occurrence_ids = action.get("occurrenceIds")
    if not isinstance(occurrence_ids, list) or not 0 < len(occurrence_ids) <= 100 or len(set(occurrence_ids)) != len(occurrence_ids):
        raise ChoreAuthorityError("Choose eligible chores to move")
    try:
        start_date = date.fromisoformat(str(action.get("startDate", "")))
    except ValueError as err:
        raise ChoreAuthorityError("Chore return date is invalid") from err
    occurrences = dict(data["occurrencesById"])
    selected = []
    for occurrence_id in occurrence_ids:
        occurrence = occurrences.get(occurrence_id)
        if (not isinstance(occurrence, Mapping) or occurrence.get("status") != "available"
            or occurrence.get("claimedAt") or occurrence.get("carriedForwardTo")
            or participant_id not in occurrence.get("assigneeIds", [])
            or _parse_iso(occurrence["scheduledAt"]) < _parse_iso(participant["pausedAt"])
            or _parse_iso(occurrence["scheduledAt"]) >= _parse_iso(participant["resumeAt"])):
            raise ChoreAuthorityError("A selected chore can no longer be moved")
        selected.append(occurrence)
    selected.sort(key=lambda item: item["scheduledAt"])
    activities: list[dict[str, Any]] = []
    for index, occurrence in enumerate(selected):
        definition = data["definitionsById"].get(occurrence["definitionId"])
        if not isinstance(definition, Mapping):
            raise ChoreAuthorityError("Chore definition is no longer available")
        time_zone = str(definition["schedule"]["timeZone"])
        local_time = _parse_iso(occurrence["scheduledAt"]).astimezone(_zone(time_zone))
        scheduled = datetime.combine(start_date + timedelta(days=index), local_time.time(),
                                     tzinfo=_zone(time_zone)).astimezone(timezone.utc)
        if scheduled <= _parse_iso(timestamp) or scheduled < _parse_iso(participant["resumeAt"]):
            raise ChoreAuthorityError("Moved chores must begin after the return")
        scheduled_iso = _iso(scheduled)
        moved_id = _occurrence_id(str(definition["id"]), scheduled_iso,
                                  f"vacation:{occurrence['id']}")
        if moved_id in occurrences:
            raise ChoreAuthorityError("Moved chore already exists")
        occurrences[occurrence["id"]] = {**occurrence, "status": "skipped",
            "skippedBy": actor, "skippedAt": timestamp,
            "carriedForwardTo": moved_id, "updatedAt": timestamp}
        moved = {**occurrence, "id": moved_id, "scheduledAt": scheduled_iso,
            "dueAt": _iso(scheduled + (_parse_iso(occurrence["dueAt"]) - _parse_iso(occurrence["scheduledAt"]))),
            "status": "available", "carriedForwardFrom": occurrence["id"], "updatedAt": timestamp}
        for field in ("carriedForwardTo", "skippedBy", "skippedAt"):
            moved.pop(field, None)
        occurrences[moved_id] = moved
        activities.append(_activity(f"{command_id}:created:{moved_id}", timestamp,
            "occurrence_created", occurrenceId=moved_id, definitionId=definition["id"],
            assigneeIds=occurrence.get("assigneeIds", []), reason="Moved after vacation"))
    data["occurrencesById"] = occurrences
    data["outbox"] = [item for item in data["outbox"] if item.get("status") == "delivered"
                      or item.get("occurrenceId") not in occurrence_ids]
    activities.append(_activity(command_id, timestamp, "vacation_rescheduled",
        actorParticipantId=actor, participantId=participant_id))
    return data, activities


def _recurrence_participant_ids(item, participant_ids):
    prefix = f"{item['definitionId']}:"
    occurrence_id = item["id"]
    has_lineage = False
    while occurrence_id.startswith(prefix):
        instant = occurrence_id[len(prefix):len(prefix) + 24]
        if occurrence_id[len(prefix) + 24:len(prefix) + 25] != ":":
            break
        try:
            if _iso(_parse_iso(instant)) != instant:
                break
        except ChoreAuthorityError:
            break
        slot = occurrence_id[len(prefix) + 25:]
        source = item.get("carriedForwardFrom")
        if occurrence_id == item["id"] and source and slot in {f"vacation:{source}", f"carry:{source}"}:
            occurrence_id = source
            has_lineage = True
        elif slot in participant_ids:
            return [slot]
        elif has_lineage and slot.startswith(f"vacation:{prefix}"):
            occurrence_id = slot[9:]
        elif has_lineage and slot.startswith(f"carry:{prefix}"):
            occurrence_id = slot[6:]
        else:
            return item.get("assigneeIds", [])
    # Preserve imported noncanonical IDs without guessing their original assignment.
    return item.get("assigneeIds", [])


def _should_prune_occurrence(item, definitions, occurrences, boundary, participant_ids):
    if item.get("status") not in {"done", "skipped"}:
        return False
    resolved = item.get("completedAt") or item.get("skippedAt") or item["updatedAt"]
    if _parse_iso(resolved) >= boundary:
        return False
    definition = definitions.get(item["definitionId"], {})
    if definition.get("schedule", {}).get("frequency") == "after_completion" and item.get("completedAt"):
        newer = any(next_item.get("definitionId") == item["definitionId"]
            and next_item.get("completedAt")
            and _parse_iso(next_item["completedAt"]) > _parse_iso(item["completedAt"])
            and next_item.get("status") == "done"
            and (definition.get("assignment", {}).get("mode") != "everyone"
                or _recurrence_participant_ids(item, participant_ids)[0] in _recurrence_participant_ids(next_item, participant_ids))
            for next_item in occurrences.values())
        if not newer:
            return False
    return True


def _retain_supersession(occurrences, definitions, timestamp, activities=(), participant_ids=None):
    result = dict(occurrences)
    for occurrence_id, item in occurrences.items():
        if item.get("status") != "missed" or item.get("supersededAt"):
            continue
        definition = definitions.get(item.get("definitionId"))
        successor = _superseding_occurrence(item, definition, occurrences, timestamp, participant_ids) if definition else None
        event = next((activity for activity in activities
            if activity.get("occurrenceId") == item.get("id") and activity.get("type") == "missed"
            and activity.get("reason") == "Next scheduled occurrence started"), None)
        superseded_at = successor["scheduledAt"] if successor else event.get("timestamp") if event else None
        if superseded_at:
            result[occurrence_id] = {**item, "supersededAt": superseded_at}
    return result


def _superseding_occurrence(item, definition, occurrences, timestamp, participant_ids=None):
    if definition.get("schedule", {}).get("frequency") in {"once", "after_completion"}:
        return None
    known_ids = participant_ids if participant_ids is not None else definition.get("assignment", {}).get("participantIds", [])
    candidates = [next_item for next_item in occurrences.values()
        if next_item.get("definitionId") == item["definitionId"]
        and not next_item.get("carriedForwardTo")
        # Vacation moves keep their calendar slot; automatic carry-forward is the same work.
        and (not next_item.get("carriedForwardFrom")
            or not next_item.get("assignmentSlot", "").startswith("carry:"))
        and _parse_iso(item["scheduledAt"]) < _parse_iso(next_item["scheduledAt"]) <= _parse_iso(timestamp)
        and (definition.get("assignment", {}).get("mode") != "everyone"
            or any(participant_id in _recurrence_participant_ids(item, known_ids)
                for participant_id in _recurrence_participant_ids(next_item, known_ids)))]
    return min(candidates, key=lambda value: _parse_iso(value["scheduledAt"]), default=None)


def _materialize(data: dict[str, Any], range_start: str, range_end: str, timestamp: str, command_id: str, recurrence_definition_id: str | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    start = _parse_iso(range_start)
    end = _parse_iso(range_end)
    if end < start or end - start > timedelta(days=180):
        raise ChoreAuthorityError("Chore materialization range is invalid")
    occurrences = _retain_supersession(data["occurrencesById"], data["definitionsById"], timestamp, data.get("activity", []), data["participantsById"])
    past_occurrences = list(occurrences.values())
    additions: list[dict[str, Any]] = []
    recurrence_ids: set[str] = set()
    personal_removed_ids: set[str] = set()
    for definition in data["definitionsById"].values():
        if not definition.get("enabled") or definition.get("archivedAt"):
            continue
        definition_additions_start = len(additions)
        schedule = definition.get("schedule", {})
        if schedule.get("frequency") == "after_completion" and definition.get("assignment", {}).get("mode") == "everyone":
            for participant_id in definition["assignment"]["participantIds"]:
                personal = {key: item for key, item in occurrences.items()
                    if item.get("definitionId") == definition["id"] and participant_id in _recurrence_participant_ids(item, data["participantsById"])}
                personal_definition = {**definition, "assignment": {**definition["assignment"], "mode": "person", "participantIds": [participant_id]}}
                personal_data = {**data, "definitionsById": {definition["id"]: personal_definition}, "occurrencesById": personal}
                materialized, events = _materialize(personal_data, range_start, range_end, timestamp, command_id, recurrence_definition_id)
                personal_removed_ids.update(set(personal) - set(materialized["occurrencesById"]))
                for key in personal:
                    occurrences.pop(key, None)
                occurrences.update(materialized["occurrencesById"])
                recurrence_ids.update(materialized["occurrencesById"])
                additions.extend(events)
            continue
        if schedule.get("frequency") == "after_completion":
            outstanding = [item for item in occurrences.values()
                if item.get("definitionId") == definition["id"] and not item.get("completedAt")
                and not item.get("carriedForwardTo") and not item.get("supersededAt") and item.get("status") in {"available", "claimed", "missed"}]
            if outstanding:
                recurrence_ids.add(min(outstanding, key=lambda item: _parse_iso(item["scheduledAt"]))["id"])
                continue
        hourly_instants: list[datetime] = []
        hourly_indices: list[int] = []
        if schedule.get("frequency") == "hourly":
            time_zone = str(schedule.get("timeZone") or "UTC")
            anchor = _scheduled_at(date.fromisoformat(str(schedule["startDate"])),
                str(schedule["time"]), time_zone)
            interval = timedelta(hours=int(schedule["intervalHours"]))
            index = max(0, -((anchor - start) // interval))
            while anchor + index * interval <= end:
                instant = anchor + index * interval
                local_date = instant.astimezone(_zone(time_zone)).date()
                if (not schedule.get("endDate") or local_date.isoformat() <= schedule["endDate"]) and local_date.isoformat() not in schedule.get("excludedDates", []):
                    hourly_instants.append(instant)
                    hourly_indices.append(index)
                index += 1
            dates = [instant.astimezone(_zone(time_zone)).date() for instant in hourly_instants]
        elif schedule.get("frequency") == "after_completion":
            completed = sorted(
                (occurrence["completedAt"]
                 for occurrence in occurrences.values()
                 if occurrence.get("definitionId") == definition.get("id")
                 and isinstance(occurrence.get("completedAt"), str)),
                key=_parse_iso,
            )
            time_zone = str(schedule.get("timeZone") or "UTC")
            if completed:
                anchor = _parse_iso(completed[-1]).astimezone(_zone(time_zone)).date()
                candidate = anchor + timedelta(days=max(1, int(schedule.get("intervalDays", 1))))
            else:
                try:
                    candidate = date.fromisoformat(str(schedule.get("startDate")))
                except ValueError:
                    candidate = end.date() + timedelta(days=1)
            local_start = start.astimezone(_zone(time_zone)).date()
            local_end = end.astimezone(_zone(time_zone)).date()
            end_date = date.fromisoformat(str(schedule["endDate"])) if schedule.get("endDate") else None
            dates = [candidate] if (
                (definition["id"] == recurrence_definition_id or candidate < local_start or local_start <= candidate <= local_end)
                and (end_date is None or candidate <= end_date)
                and candidate.isoformat() not in schedule.get("excludedDates", [])
            ) else []
        else:
            dates = _date_keys(definition, start, end)
        times = schedule.get("times") or [schedule.get("time", "00:00")]
        for index, local_date in enumerate(dates):
            rotation_index = hourly_indices[index] if hourly_instants else _rotation_index_for_date(
                dates,
                index,
                definition.get("assignment", {}).get("rotationReset"),
                definition.get("assignment", {}).get("rotationCadence"),
                schedule.get("startDate") or schedule.get("date"),
                definition.get("assignment", {}).get("rotationDayOfWeek", 1),
            )
            assignment_at = hourly_instants[index] if hourly_instants else _scheduled_at(local_date,
                str(schedule.get("time") or "00:00"), str(schedule.get("timeZone") or "UTC"))
            saved_by_slot = {}
            if definition.get("assignment", {}).get("rotationStrategy") == "fair":
                for item in occurrences.values():
                    if item.get("definitionId") != definition["id"]:
                        continue
                    override = definition.get("assignment", {}).get("participantScheduleOverrides", {}).get((item.get("assigneeIds") or [""])[0], {})
                    base_date = _parse_iso(item["scheduledAt"]).astimezone(_zone(str(schedule.get("timeZone") or "UTC"))).date() - timedelta(days=override.get("dueDateOffsetDays", 0))
                    if (hourly_instants and item.get("scheduledAt") == _iso(assignment_at)) or (not hourly_instants and base_date == local_date):
                        saved_by_slot[item["assignmentSlot"]] = item
            saved = list(saved_by_slot.values())
            slots = [(item["assignmentSlot"], item["assigneeIds"]) for item in saved] if saved and definition.get("assignment", {}).get("rotationStrategy") == "fair" else _assignment_slots(
                definition, {**data, "occurrencesById": occurrences}, rotation_index, assignment_at)
            for slot, assignees in slots:
                override = definition.get("assignment", {}).get("participantScheduleOverrides", {}).get(assignees[0]) if len(assignees) == 1 else None
                if isinstance(override, Mapping):
                    if override.get("daysOfWeek") and ((local_date.weekday() + 1) % 7) not in override["daysOfWeek"]:
                        continue
                    times_for_slot = override.get("times") or times
                else:
                    times_for_slot = times
                scheduled_values = [hourly_instants[index]] if hourly_instants else [
                    _scheduled_at(
                        local_date + timedelta(days=override.get("dueDateOffsetDays", 0)) if isinstance(override, Mapping) else local_date,
                        str(time_value), str(schedule.get("timeZone") or "UTC")
                    ) for time_value in times_for_slot
                ]
                for scheduled in scheduled_values:
                    if definition["id"] != recurrence_definition_id and not (schedule.get("frequency") == "after_completion" and scheduled < start) and not (start <= scheduled <= end):
                        continue
                    scheduled_iso = _iso(scheduled)
                    occurrence_id = _occurrence_id(str(definition["id"]), scheduled_iso, slot)
                    if definition["id"] == recurrence_definition_id:
                        recurrence_ids.add(occurrence_id)
                    if occurrence_id in occurrences:
                        continue
                    if scheduled <= _parse_iso(timestamp) and any(
                        item.get("definitionId") == definition["id"]
                        and item.get("scheduledAt") == scheduled_iso
                        and (
                            definition.get("assignment", {}).get("mode") != "everyone"
                            or item.get("assignmentSlot") == slot
                        )
                        for item in past_occurrences
                    ):
                        continue
                    if len(additions) - definition_additions_start >= 5000:
                        raise ChoreAuthorityError("Too many chore occurrences")
                    due = scheduled + timedelta(minutes=max(0, int(definition.get("dueWindowMinutes", 0))))
                    occurrences[occurrence_id] = {
                        "id": occurrence_id,
                        "definitionId": definition["id"],
                        "scheduledAt": scheduled_iso,
                        "dueAt": _iso(due),
                        "assigneeIds": assignees,
                        "assignmentSlot": slot,
                        "status": "available",
                        "updatedAt": scheduled_iso,
                    }
                    additions.append(_activity(f"{command_id}:created:{occurrence_id}", timestamp, "occurrence_created", occurrenceId=occurrence_id, definitionId=definition["id"], assigneeIds=assignees))
    removed_ids = {
        key for key, item in occurrences.items()
        if item.get("definitionId") == recurrence_definition_id and key not in recurrence_ids
        and item.get("status") == "available" and not item.get("carriedForwardFrom")
        and _parse_iso(item["scheduledAt"]) > _parse_iso(timestamp)
        and not any(_participant_paused(data["participantsById"][participant_id], _parse_iso(item["scheduledAt"]))
                    for participant_id in item.get("assigneeIds", []) if participant_id in data["participantsById"])
    }
    removed_ids.update(personal_removed_ids)
    occurrences = {key: item for key, item in occurrences.items() if key not in removed_ids}
    outbox = [item for item in data["outbox"] if item.get("status") == "delivered" or item.get("occurrenceId") not in removed_ids]
    retention = _parse_iso(timestamp) - timedelta(days=RETENTION_DAYS)
    occurrences = {
        key: value
        for key, value in occurrences.items()
        if not _should_prune_occurrence(value, data["definitionsById"], occurrences, retention, data["participantsById"])
    }
    return {**data, "occurrencesById": occurrences, "outbox": outbox}, additions



def _repair_legacy_repeats(data: dict[str, Any], timestamp: str) -> dict[str, Any]:
    now = _parse_iso(timestamp)
    start, end = _iso(now - timedelta(days=RETENTION_DAYS)), _iso(now + timedelta(days=MATERIALIZATION_DAYS))
    def needs_recomputation(item: Mapping[str, Any]) -> bool:
        definition = data["definitionsById"].get(item["definitionId"], {})
        return (definition.get("schedule", {}).get("frequency") == "after_completion"
            and item["status"] == "available" and _parse_iso(item["scheduledAt"]) > now
            and not item.get("carriedForwardFrom")
            and not any(_participant_paused(data["participantsById"][participant_id], _parse_iso(item["scheduledAt"]))
                for participant_id in item["assigneeIds"] if participant_id in data["participantsById"]))
    trusted = {**data, "occurrencesById": {key: item for key, item in data["occurrencesById"].items()
        if not needs_recomputation(item)}}
    removed: set[str] = set()
    for definition in data["definitionsById"].values():
        if definition.get("schedule", {}).get("frequency") != "after_completion":
            continue
        candidate, _events = _materialize(trusted, start, end, timestamp, "upgrade:chore-storage-v1", definition["id"])
        removed.update(key for key, item in data["occurrencesById"].items()
            if item["definitionId"] == definition["id"] and needs_recomputation(item)
            and key not in candidate["occurrencesById"])
    if not removed:
        return data
    return {**data, "occurrencesById": {key: item for key, item in data["occurrencesById"].items() if key not in removed},
        "outbox": [item for item in data["outbox"] if item.get("status") == "delivered" or item.get("occurrenceId") not in removed]}

def _experience_point_balances(data: Mapping[str, Any], experience: Mapping[str, Any]) -> dict[str, int]:
    persisted = experience.get("earnedPointsByParticipant")
    if isinstance(persisted, Mapping):
        return {
            str(key): int(value)
            for key, value in persisted.items()
            if isinstance(value, int) and not isinstance(value, bool)
        }
    balances: dict[str, int] = {}
    presentation = experience.get("presentationByDefinitionId", {})
    for occurrence in data.get("occurrencesById", {}).values():
        if occurrence.get("status") != "done" or not occurrence.get("completedBy"):
            continue
        metadata = presentation.get(occurrence.get("definitionId"), {})
        points = metadata.get("points", 0) if isinstance(metadata, Mapping) else 0
        if isinstance(points, int) and not isinstance(points, bool):
            participant_id = str(occurrence["completedBy"])
            balances[participant_id] = balances.get(participant_id, 0) + points
    return balances


def _update_experience_points(
    data: Mapping[str, Any],
    previous: Mapping[str, Any],
    current: Mapping[str, Any],
    command_id: str,
    timestamp: str,
) -> tuple[dict[str, Any], str | None, int]:
    experience = dict(data.get("experience") or _empty_data()["experience"])
    if experience.get("gamificationMode") == "off":
        return experience, None, 0
    metadata = experience.get("presentationByDefinitionId", {}).get(previous.get("definitionId"), {})
    points = metadata.get("points", 0) if isinstance(metadata, Mapping) else 0
    became_final = previous.get("status") != "done" and current.get("status") == "done"
    stopped_being_final = previous.get("status") == "done" and current.get("status") != "done"
    participant_id = current.get("completedBy") if became_final else previous.get("completedBy") if stopped_being_final else None
    if (
        not isinstance(points, int)
        or isinstance(points, bool)
        or not points
        or not isinstance(participant_id, str)
    ):
        return experience, None, 0
    points_delta = points if became_final else -points
    balances = _experience_point_balances(data, experience)
    balances[participant_id] = balances.get(participant_id, 0) + points_delta
    experience["earnedPointsByParticipant"] = balances
    experience["pointTransactions"] = [*experience.get("pointTransactions", []), {
        "id": f"points:{command_id}", "participantId": participant_id,
        "pointsDelta": points_delta, "kind": "completion" if became_final else "reopen",
        "timestamp": timestamp, "commandId": command_id, "occurrenceId": previous.get("id"), "definitionId": previous.get("definitionId"),
    }]
    return experience, participant_id, points_delta


def _progress_cycle_key(cycle: str | None, at: str) -> str:
    if cycle == "monthly":
        return at[:7]
    if cycle == "weekly":
        day = date.fromisoformat(at[:10])
        return (day - timedelta(days=day.weekday())).isoformat()
    return "once"


def _split_recent_points(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    start, size = len(records), 2
    while start > 0 and len(records) - start < 128:
        item_size = _storage_size(records[start - 1]) + 1
        if size + item_size > 32 * 1024:
            break
        size += item_size
        start -= 1
    return records[:start], records[start:]


def _valid_point_progress(value: Any) -> bool:
    def groups_valid(groups: Any) -> bool:
        return isinstance(groups, Mapping) and all(isinstance(group, Mapping)
            and all(type(number) is int and abs(number) <= 9007199254740991 for number in group.values()) for group in groups.values())
    return (isinstance(value, Mapping) and value.get("version") == 1 and groups_valid(value.get("totals"))
        and isinstance(value.get("occurrences"), Mapping) and all(groups_valid(groups) for groups in value["occurrences"].values())
        and ("definitions" not in value or (isinstance(value["definitions"], Mapping)
            and all(groups_valid(groups) for groups in value["definitions"].values()))))


def _point_definition_id(item: Mapping[str, Any], occurrences: Mapping[str, Any]) -> str | None:
    if item.get("definitionId"):
        return item["definitionId"]
    occurrence_id = item.get("occurrenceId") or ""
    if not isinstance(occurrence_id, str):
        return None
    if occurrence_id in occurrences:
        return occurrences[occurrence_id]["definitionId"]
    match = re.match(r"^(.+?):\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z:", occurrence_id)
    return match[1] if match else None


def _has_command_coverage(base_revision: int, revision: int, commands: list[dict[str, Any]]) -> bool:
    if base_revision < 0 or base_revision >= revision:
        return False
    revisions = sorted({item["revision"] for item in commands
        if isinstance(item.get("commandId"), str) and item["commandId"]
        and type(item.get("revision")) is int and item["revision"] <= revision}, reverse=True)
    covered = revision
    for value in revisions:
        if value != covered:
            break
        covered -= 1
        if base_revision >= covered:
            return True
    return False


def _archive_point_progress(previous: Mapping[str, Any] | None, records: list[dict[str, Any]], occurrence_ids: set[str], occurrences: Mapping[str, Any] | None = None) -> dict[str, Any]:
    summary = copy.deepcopy(previous or {"version": 1, "totals": {}, "occurrences": {}})
    summary.setdefault("definitions", {})
    summary["occurrences"] = {}
    for item in records:
        if item.get("kind") not in {"completion", "reopen"}:
            continue
        groups = [summary["totals"]]
        definition_id = _point_definition_id(item, occurrences or {})
        if definition_id:
            groups.append(summary["definitions"].setdefault(definition_id, {}))
        for group in groups:
            for period in ("once", "weekly:" + _progress_cycle_key("weekly", item["timestamp"]), "monthly:" + _progress_cycle_key("monthly", item["timestamp"])):
                values = group.setdefault(period, {})
                person = item["participantId"]
                values[person] = values.get(person, 0) + item["pointsDelta"]
    return summary


def _archived_point_progress(summary: Mapping[str, Any] | None, target: Mapping[str, Any], participant_id: str, occurrence_ids: set[str], at: str) -> int:
    if not summary:
        return 0
    cycle = target.get("cycle")
    period = f"{cycle}:{_progress_cycle_key(cycle, at)}" if cycle in {"weekly", "monthly"} else "once"
    if not target.get("definitionIds"):
        return summary["totals"].get(period, {}).get(participant_id, 0)
    if "definitions" in summary:
        return sum(summary["definitions"].get(key, {}).get(period, {}).get(participant_id, 0) for key in set(target["definitionIds"]))
    return sum(summary["occurrences"].get(key, {}).get(period, {}).get(participant_id, 0) for key in occurrence_ids)


def _progress_value(target: Mapping[str, Any], participant_id: str, data: Mapping[str, Any], at: str) -> int:
    cycle = target.get("cycle")
    cycle_key = _progress_cycle_key(cycle, at)
    selected = set(target.get("definitionIds") or [])
    relevant = [item for item in data["occurrencesById"].values()
        if (not selected or item.get("definitionId") in selected)
        and _progress_cycle_key(cycle, str(item.get("completedAt") or item.get("scheduledAt"))) == cycle_key]
    completed = [item for item in relevant if item.get("status") == "done" and item.get("completedBy") == participant_id]
    metric = target.get("metric")
    if metric in {"selected_chore", "count"}:
        return len(completed)
    if metric == "points":
        relevant_ids = {item.get("id") for item in relevant}
        return max(0, _archived_point_progress(data["experience"].get("pointProgress"), target, participant_id, relevant_ids, at) + sum(item.get("pointsDelta", 0) for item in data["experience"].get("pointTransactions", [])
            if item.get("participantId") == participant_id and item.get("kind") in {"completion", "reopen"}
            and _progress_cycle_key(cycle, item["timestamp"]) == cycle_key
            and (not selected or _point_definition_id(item, data["occurrencesById"]) in selected)))
    if metric == "days":
        return len({item["completedAt"][:10] for item in completed if item.get("completedAt")})
    days: dict[str, str] = {}
    for item in relevant:
        day = item["scheduledAt"][:10]
        if item.get("status") == "missed" and participant_id in item.get("assigneeIds", []):
            days[day] = "missed"
        elif item.get("status") == "done" and item.get("completedBy") == participant_id and days.get(day) != "missed":
            days[day] = "done"
    streak = 0
    for day in sorted(days):
        streak = streak + 1 if days[day] == "done" else 0
    return streak


def _without_stale_alerts(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [item for item in data.get("outbox", []) if item.get("status") == "delivered"
        or not item.get("occurrenceUpdatedAt")
        or item["occurrenceUpdatedAt"] == data.get("occurrencesById", {}).get(item.get("occurrenceId"), {}).get("updatedAt")]


def _valid_progress_target(value: Any, expected_id: str) -> bool:
    return (
        isinstance(value, Mapping) and isinstance(value.get("id"), str) and value["id"] == expected_id
        and isinstance(value.get("title"), str) and bool(value["title"].strip())
        and isinstance(value.get("metric"), str) and value["metric"] in {"selected_chore", "count", "points", "days", "streak"}
        and type(value.get("target")) is int and 0 < value["target"] <= 9007199254740991
        and ("participantId" not in value or isinstance(value["participantId"], str))
        and ("definitionIds" not in value or (isinstance(value["definitionIds"], list)
            and all(isinstance(item, str) for item in value["definitionIds"])))
        and ("cycle" not in value or (isinstance(value["cycle"], str) and value["cycle"] in {"once", "weekly", "monthly"}))
        and ("awardPoints" not in value or (type(value["awardPoints"]) is int and 0 <= value["awardPoints"] <= 100000))
    )


def _validate_progress_targets(experience: Mapping[str, Any]) -> None:
    for key in ("badgesById", "achievementsById"):
        targets = experience.get(key)
        if not isinstance(targets, Mapping) or any(not _valid_progress_target(value, key) for key, value in targets.items()):
            raise ChoreAuthorityError("Chore progress target is invalid")


def _validate_participant_pause(participant: Mapping[str, Any]) -> None:
    if "pausedAt" in participant and not _valid_timestamp(participant["pausedAt"]):
        raise ChoreAuthorityError("Chore pause date is invalid")
    if "resumeAt" in participant and (not _valid_timestamp(participant["resumeAt"])
        or not participant.get("pausedAt") or _parse_iso(participant["resumeAt"]) <= _parse_iso(participant["pausedAt"])):
        raise ChoreAuthorityError("Chore resume date is invalid")


def _award_progress(data: dict[str, Any], timestamp: str) -> dict[str, Any]:
    experience = dict(data["experience"])
    awards = list(experience.get("progressAwards", []))
    transactions = list(experience.get("pointTransactions", []))
    balances = _experience_point_balances(data, experience)
    targets = []
    for key in ("badgesById", "achievementsById"):
        collection = experience.get(key)
        if isinstance(collection, Mapping):
            targets.extend(collection.values())
    for target in targets:
        if not isinstance(target, Mapping) or not _valid_progress_target(target, target.get("id")):
            continue
        cycle_key = _progress_cycle_key(target.get("cycle"), timestamp)
        for participant_id in data["participantsById"]:
            if target.get("participantId") and target["participantId"] != participant_id:
                continue
            award_id = f"progress:{target['id']}:{participant_id}:{cycle_key}"
            if any(item.get("id") == award_id for item in awards):
                continue
            if _progress_value(target, participant_id, data, timestamp) < target["target"]:
                continue
            awards.append({"id": award_id, "targetId": target["id"], "participantId": participant_id,
                "cycleKey": cycle_key, "awardedAt": timestamp})
            if target.get("awardPoints"):
                points = target["awardPoints"]
                transactions.append({"id": f"points:{award_id}", "participantId": participant_id,
                    "pointsDelta": points, "kind": "progress_award", "timestamp": timestamp})
                balances[participant_id] = balances.get(participant_id, 0) + points
    if len(awards) != len(experience.get("progressAwards", [])):
        experience["progressAwards"] = awards
        experience["pointTransactions"] = transactions
        experience["earnedPointsByParticipant"] = balances
        data["experience"] = experience
    return data


def _apply_occurrence(data: dict[str, Any], occurrence_id: str, command: Mapping[str, Any], timestamp: str, command_id: str) -> dict[str, Any]:
    occurrence = data["occurrencesById"].get(occurrence_id)
    if not occurrence:
        raise ChoreAuthorityError("Chore occurrence is no longer available")
    definition = data["definitionsById"].get(occurrence.get("definitionId"))
    if not definition or definition.get("archivedAt"):
        raise ChoreAuthorityError("Chore definition is no longer available")
    participant_id = str(command.get("participantId", ""))
    action_type = str(command.get("type", ""))
    capability = "approve" if action_type in {"approve", "reject"} and not command.get("managerOverride") else "manage" if action_type in {"approve", "reject", "skip", "reopen", "reassign"} else "complete"
    _require_capability(data, participant_id, capability, _parse_iso(timestamp))
    next_occurrence = dict(occurrence)
    if action_type == "claim":
        if participant_id not in occurrence.get("assigneeIds", []):
            raise ChoreAuthorityError("Participant is not assigned to this chore occurrence")
        claim = definition.get("claimPolicy") or {}
        if claim.get("opensBeforeMinutes") is not None and _parse_iso(timestamp) < _parse_iso(occurrence["scheduledAt"]) - timedelta(minutes=claim["opensBeforeMinutes"]):
            raise ChoreAuthorityError("This chore cannot be claimed yet")
        if claim.get("pendingApproval") == "block" and any(
            item.get("id") != occurrence_id and item.get("definitionId") == definition.get("id")
            and item.get("status") == "awaiting_approval" and participant_id in item.get("assigneeIds", [])
            for item in data["occurrencesById"].values()
        ):
            raise ChoreAuthorityError("Review the previous claim before starting this chore")
        expired = bool(occurrence.get("status") == "claimed" and occurrence.get("claimedAt") and claim.get("allowSteal") and claim.get("expiresAfterMinutes") is not None and _parse_iso(timestamp) >= _parse_iso(occurrence["claimedAt"]) + timedelta(minutes=int(claim["expiresAfterMinutes"])))
        if occurrence.get("status") != "available" and not expired:
            raise ChoreAuthorityError("Only available chores can be claimed")
        next_occurrence.update(status="claimed", claimedBy=participant_id, claimedAt=timestamp)
        event_type = "claimed"
    elif action_type == "complete":
        if participant_id not in occurrence.get("assigneeIds", []):
            raise ChoreAuthorityError("Participant is not assigned to this chore occurrence")
        if occurrence.get("status") not in {"available", "claimed", "missed"}:
            raise ChoreAuthorityError("Only available, claimed, or missed chores can be completed")
        if occurrence.get("claimedBy") and occurrence.get("claimedBy") != participant_id:
            raise ChoreAuthorityError("A claimed chore can only be completed by its claimant")
        if occurrence.get("status") == "available" and (definition.get("claimPolicy") or {}).get("required"):
            raise ChoreAuthorityError("This chore must be claimed before it can be completed")
        next_occurrence.update(status="awaiting_approval" if (definition.get("approval") or {}).get("required") else "done", claimedBy=occurrence.get("claimedBy") or participant_id, claimedAt=occurrence.get("claimedAt") or timestamp, completedBy=participant_id, completedAt=timestamp)
        next_occurrence.pop("missedAt", None)
        event_type = "completed"
    elif action_type in {"approve", "reject"}:
        approval = definition.get("approval") or {}
        if not approval.get("required") or (participant_id not in approval.get("approverIds", []) and not command.get("managerOverride")):
            raise ChoreAuthorityError(f"Participant cannot {action_type} this chore")
        if command.get("managerOverride") and not str(command.get("reason", "")).strip():
            raise ChoreAuthorityError(f"A manager {'approval' if action_type == 'approve' else 'rejection'} override requires a reason")
        if occurrence.get("status") != "awaiting_approval":
            raise ChoreAuthorityError(f"Only completed chores awaiting approval can be {'approved' if action_type == 'approve' else 'rejected'}")
        if action_type == "approve":
            next_occurrence.update(status="done", approvedBy=participant_id, approvedAt=timestamp)
            event_type = "approved"
        else:
            keep_claim = approval.get("resetClaimOnReject") is False and bool(occurrence.get("claimedBy"))
            next_occurrence.update(status="claimed" if keep_claim else "available",
                claimedBy=occurrence.get("claimedBy") if keep_claim else None,
                claimedAt=occurrence.get("claimedAt") if keep_claim else None,
                completedBy=None, completedAt=None, approvedBy=None, approvedAt=None)
            event_type = "rejected"
    elif action_type in {"skip", "reopen", "reassign"}:
        reason = str(command.get("reason", "")).strip()
        if not reason:
            verb = {"skip": "Skipping", "reopen": "Reopening", "reassign": "Reassigning"}[action_type]
            raise ChoreAuthorityError(f"{verb} a chore requires a reason")
        if action_type == "skip":
            if occurrence.get("status") in {"done", "skipped"}:
                raise ChoreAuthorityError("Completed or skipped chores cannot be skipped")
            next_occurrence.update(status="skipped", skippedBy=participant_id, skippedAt=timestamp)
            event_type = "skipped"
        elif action_type == "reopen":
            if occurrence.get("status") not in {"done", "skipped", "missed"}:
                raise ChoreAuthorityError("Only completed, skipped, or missed chores can be reopened")
            for key in ("claimedBy", "claimedAt", "completedBy", "completedAt", "approvedBy", "approvedAt", "skippedBy", "skippedAt", "missedAt", "supersededAt", "carriedForwardTo"):
                next_occurrence.pop(key, None)
            next_occurrence.update(status="available")
            event_type = "reopened"
        else:
            assignee_ids = list(dict.fromkeys(str(item) for item in command.get("assigneeIds", [])))
            if not assignee_ids or any(item not in data["participantsById"] or data["participantsById"][item].get("pausedAt") or "complete" not in data["participantsById"][item].get("capabilities", []) for item in assignee_ids):
                raise ChoreAuthorityError("Chore reassignment includes an ineligible participant")
            if occurrence.get("status") not in {"available", "claimed"}:
                raise ChoreAuthorityError("Only available or claimed chores can be reassigned")
            next_occurrence.update(assigneeIds=assignee_ids, assignmentSlot=f"manager:{','.join(sorted(assignee_ids))}", status="available", claimedBy=None, claimedAt=None)
            event_type = "reassigned"
    else:
        raise ChoreAuthorityError("Unsupported chore action")
    next_occurrence["updatedAt"] = timestamp
    experience, point_participant_id, points_delta = _update_experience_points(
        data, occurrence, next_occurrence, command_id, timestamp
    )
    data = {
        **data,
        "occurrencesById": {**data["occurrencesById"], occurrence_id: next_occurrence},
        "experience": experience,
    }
    if occurrence.get("status") != "done" and next_occurrence.get("status") == "done" and experience.get("gamificationMode") != "off":
        data = _award_progress(data, timestamp)
    activity = _activity(
        command_id,
        timestamp,
        event_type,
        occurrenceId=occurrence_id,
        definitionId=definition["id"],
        participantId=point_participant_id or participant_id,
        actorParticipantId=participant_id,
        pointsDelta=points_delta or None,
        reason=str(command.get("reason", "")).strip() or None,
        assigneeIds=next_occurrence.get("assigneeIds") if action_type == "reassign" else None,
        previousAssigneeIds=occurrence.get("assigneeIds") if action_type == "reassign" else None,
    )
    outbox = [item for item in data.get("outbox", []) if item.get("occurrenceId") != occurrence_id
        or item.get("status") == "delivered" or not item.get("destination")]
    policy = definition.get("reminderPolicy") or {}
    if policy.get("enabled") and event_type in policy.get("notifyOn", []):
        approvers = (definition.get("approval") or {}).get("approverIds", [])
        recipients = approvers if event_type in {"claimed", "completed"} and approvers else next_occurrence.get("assigneeIds", [])
        for recipient_id in dict.fromkeys(recipients):
            recipient = data["participantsById"].get(recipient_id)
            if not isinstance(recipient, Mapping) or _participant_paused(recipient, _parse_iso(timestamp)) or (recipient.get("reminderPreferences") or {}).get("enabled") is False:
                continue
            item = _reminder_outbox(definition, next_occurrence, recipient, event_type,
                f"event:{activity['id']}", _parse_iso(timestamp))
            item["activityId"] = activity["id"]
            outbox.append(item)
    data["outbox"] = outbox
    return data, activity


def _scheduler_deadline(data: Mapping[str, Any], now: datetime) -> datetime:
    """Next boundary after a settled pass; timer state is disposable, never persisted."""
    deadline = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)

    def consider(value: datetime) -> None:
        nonlocal deadline
        if now < value < deadline:
            deadline = value

    for person in data["participantsById"].values():
        for field in ("pausedAt", "resumeAt"):
            if person.get(field):
                consider(_parse_iso(person[field]))
    for occurrence in data["occurrencesById"].values():
        definition = data["definitionsById"].get(occurrence["definitionId"], {})
        due = _parse_iso(occurrence["dueAt"])
        consider(_parse_iso(occurrence["scheduledAt"]))
        consider(due)
        consider(due + timedelta(milliseconds=1))
        active = occurrence["status"] in {"available", "claimed"}
        if active and definition.get("missedPolicy"):
            consider(due + timedelta(minutes=definition["missedPolicy"]["graceMinutes"]))
        policy = definition.get("reminderPolicy") or {}
        if not policy.get("enabled") or definition.get("archivedAt"):
            continue
        if active:
            for offset in policy.get("beforeDueMinutes", []):
                consider(due - timedelta(minutes=offset))
            interval = policy.get("overdueEveryMinutes")
            if interval:
                slot = max(1, int((now - due).total_seconds() // (interval * 60)) + 1)
                if slot <= policy.get("maxOverdueReminders", slot):
                    consider(due + timedelta(minutes=slot * interval))
        if occurrence["status"] == "awaiting_approval" and occurrence.get("completedAt") and policy.get("approvalAfterMinutes") is not None:
            consider(_parse_iso(occurrence["completedAt"]) + timedelta(minutes=policy["approvalAfterMinutes"]))
    for item in data.get("outbox", []):
        if item.get("status") not in {"pending", "failed"} or item.get("destination") not in {"provider", "home_assistant"}:
            continue
        occurrence = data["occurrencesById"].get(item.get("occurrenceId"))
        if occurrence and (not item.get("occurrenceUpdatedAt") or item["occurrenceUpdatedAt"] == occurrence["updatedAt"]):
            attempt = _parse_iso(item["nextAttemptAt"])
            if attempt <= now:
                return now
            consider(attempt)
    return deadline


class ChoreAuthority:
    """Serialized, durable Navet chores authority for a Home Assistant entry."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._lock = asyncio.Lock()
        self._loaded = False
        self._document: dict[str, Any] | None = None
        self._history: list[dict[str, Any]] = []
        self._history_metadata: dict[str, Any] = {}
        self._journal: list[dict[str, Any]] = []
        self._security: dict[str, Any] | None = None
        self._alert_key: str = ""
        self._sessions: dict[str, dict[str, Any]] = {}
        self._subscribers: set[Callable[[dict[str, Any]], None]] = set()
        self._unsub_interval: Callable[[], None] | None = None
        self._unsub_alert_actions: Callable[[], None] | None = None
        self._last_scheduler_run_at: str | None = None
        self._materialization_key: str | None = None
        self._scheduler_checkpoint: tuple[int, datetime, datetime] | None = None
        self._last_delivery_error: str | None = None
        self._recovery: dict[str, Any] | None = None
        self._stores = {
            "primary": Store(hass, STORE_VERSION, WORKSPACE_KEY, private=True, atomic_writes=True),
            "last_good": Store(hass, STORE_VERSION, LAST_GOOD_KEY, private=True, atomic_writes=True),
            "history": Store(hass, STORE_VERSION, HISTORY_KEY, private=True, atomic_writes=True),
            "journal": Store(hass, STORE_VERSION, JOURNAL_KEY, private=True, atomic_writes=True),
            "security": Store(hass, STORE_VERSION, SECURITY_KEY, private=True, atomic_writes=True),
            "alert_key": Store(hass, STORE_VERSION, ALERT_KEY, private=True, atomic_writes=True),
        }

    def _chunk_store(self, key: str) -> Store:
        return Store(self.hass, STORE_VERSION, f"{WORKSPACE_KEY}.chunk.{key}", private=True, atomic_writes=True)

    @staticmethod
    def _chunk_hash(chunk: Mapping[str, Any]) -> str:
        return hashlib.sha256(json.dumps(chunk, separators=(",", ":"), sort_keys=True).encode()).hexdigest()

    def _prepare_storage(self, document: dict[str, Any]) -> tuple[dict[str, Any], list[tuple[str, Any]]]:
        """Write immutable records before publishing the revision's manifest."""
        if len(json.dumps(document, separators=(",", ":")).encode()) <= MAX_WORKSPACE_BYTES:
            return _pack_storage(document), []
        prepared_chunks: list[tuple[str, Any]] = []
        references: dict[str, Any] = {"version": 2}
        for name in ("occurrencesById", "pointTransactions", "progressAwards", "activity", "outbox", "rewardRequestsById", "pointProgress"):
            if name == "pointProgress":
                summary = document["data"]["experience"].get(name)
                serialized = json.dumps(summary, separators=(",", ":"), ensure_ascii=False) if summary is not None else ""
                records = [serialized[offset:offset + 16384] for offset in range(0, len(serialized), 16384)]
            elif name == "occurrencesById":
                records = list(document["data"][name].values())
            elif name == "rewardRequestsById":
                records = list(document["data"]["experience"][name].values())
            elif name in {"activity", "outbox"}:
                records = document["data"][name]
            else:
                records = document["data"]["experience"][name]
            chunks = []
            items: list[Any] = []
            size = 128
            def flush() -> None:
                nonlocal items, size
                if not items:
                    return
                chunk = {"version": 1, "collection": name, "items": items}
                key = self._chunk_hash(chunk)
                prepared_chunks.append((key, _pack_storage(chunk)))
                chunks.append(key)
                items = []
                size = 128
            for item in records:
                item_size = len(json.dumps(item, separators=(",", ":")).encode()) + 1
                if item_size > MAX_WORKSPACE_BYTES - 128:
                    raise ChoreStorageError("Chore durable record is too large")
                if size + item_size > 256 * 1024:
                    flush()
                items.append(item)
                size += item_size
            flush()
            references[name] = chunks
        manifest = {**document, "durableCollections": references, "data": {
            **document["data"], "occurrencesById": {}, "activity": [], "outbox": [], "experience": {
                **document["data"]["experience"], "pointTransactions": [], "progressAwards": [], "rewardRequestsById": {}}}}
        manifest["data"]["experience"].pop("pointProgress", None)
        if _storage_size(manifest) > MAX_WORKSPACE_BYTES:
            raise ChoreStorageError("Chore workspace manifest is too large")
        return _pack_storage(manifest), prepared_chunks

    async def _point_rows(self, page: Mapping[str, Any]) -> list[dict[str, Any]]:
        try:
            chunk = await self.hass.async_add_executor_job(_unpack_storage, await self._chunk_store(page["key"]).async_load(), MAX_WORKSPACE_BYTES)
            if (not isinstance(chunk, Mapping) or chunk.get("version") != 1 or chunk.get("collection") != "pointHistory"
                or not isinstance(chunk.get("items"), list) or len(chunk["items"]) != page["count"]
                or await self.hass.async_add_executor_job(self._chunk_hash, chunk) != page["key"]):
                raise ChoreStorageError("Chore point history is missing or corrupt")
            return chunk["items"]
        except Exception as err:  # noqa: BLE001
            raise ChoreStorageError("Chore point history is missing or corrupt") from err

    async def _point_page(self, document: Mapping[str, Any], after: int, limit: int) -> list[dict[str, Any]]:
        records = []
        skipped = 0
        history = document.get("pointHistory") or {"pages": [], "count": 0}
        for page in history["pages"]:
            if len(records) >= limit:
                break
            if skipped + page["count"] > after:
                rows = await self._point_rows(page)
                start = max(0, after - skipped)
                records.extend(rows[start:start + limit - len(records)])
            skipped += page["count"]
        start = max(0, after - history["count"])
        records.extend(document["data"]["experience"]["pointTransactions"][start:start + limit - len(records)])
        return records

    async def _full_point_data(self) -> dict[str, Any]:
        """Hydrate an explicit export/import while the caller holds the authority lock."""
        data = copy.deepcopy(self.data)
        if self._document and self._document.get("pointHistory"):
            total = self._document["pointHistory"]["count"] + len(data["experience"]["pointTransactions"])
            data["experience"]["pointTransactions"] = await self._point_page(self._document, 0, total)
            data["experience"].pop("pointProgress", None)
        return data

    def _prepare_point_pages(self, records: list[dict[str, Any]]) -> list[tuple[str, Any, int]]:
        pages: list[tuple[str, Any, int]] = []
        rows: list[dict[str, Any]] = []
        size = 128
        def flush() -> None:
            nonlocal rows, size
            if rows:
                chunk = {"version": 1, "collection": "pointHistory", "items": rows}
                pages.append((self._chunk_hash(chunk), _pack_storage(chunk), len(rows)))
                rows, size = [], 128
        for item in records:
            item_size = _storage_size(item) + 1
            if item_size > MAX_WORKSPACE_BYTES - 128:
                raise ChoreStorageError("Chore durable record is too large")
            if size + item_size > 256 * 1024:
                flush()
            rows.append(item)
            size += item_size
        flush()
        return pages

    async def _archive_points(self, document: dict[str, Any]) -> None:
        experience = document["data"]["experience"]
        if document.get("pointHistory") and "definitions" not in (experience.get("pointProgress") or {}):
            records = await self._point_page(document, 0, document["pointHistory"]["count"])
            summary = await self.hass.async_add_executor_job(_archive_point_progress, None, records,
                set(document["data"]["occurrencesById"]), document["data"]["occurrencesById"])
            experience = {**experience, "pointProgress": summary}
            document["data"] = {**document["data"], "experience": experience}
        if (experience.get("pointProgress") or {}).get("definitions") is not None and experience["pointProgress"].get("occurrences"):
            experience = {**experience, "pointProgress": {**experience["pointProgress"], "occurrences": {}}}
            document["data"] = {**document["data"], "experience": experience}
        archived, recent = await self.hass.async_add_executor_job(_split_recent_points, experience["pointTransactions"])
        if not archived:
            return
        history = document.get("pointHistory") or {"version": 1, "count": 0, "pages": []}
        pages = list(history["pages"])
        tail = pages.pop() if pages else None
        rows = (await self._point_rows(tail) if tail else []) + archived
        prepared = await self.hass.async_add_executor_job(self._prepare_point_pages, rows)
        for key, stored, count in prepared:
            await self._chunk_store(key).async_save(stored)
            pages.append({"key": key, "count": count, "identity": None})
        summary = await self.hass.async_add_executor_job(_archive_point_progress, experience.get("pointProgress"), archived, set(document["data"]["occurrencesById"]), document["data"]["occurrencesById"])
        document["pointHistory"] = {"version": 1, "count": history["count"] + len(archived), "pages": pages}
        document["data"] = {**document["data"], "experience": {**experience, "pointTransactions": recent, "pointProgress": summary}}

    async def _encode_storage(self, document: dict[str, Any]) -> dict[str, Any]:
        """Compute storage framing off-loop; keep HA Store calls on the event loop."""
        stored, chunks = await self.hass.async_add_executor_job(self._prepare_storage, document)
        for key, chunk in chunks:
            await self._chunk_store(key).async_save(chunk)
        return stored

    async def _decode_storage(self, document: Any) -> Any:
        """Hydrate and verify all referenced records before accepting a revision."""
        document = await self.hass.async_add_executor_job(_unpack_storage, document, MAX_WORKSPACE_BYTES)
        if isinstance(document, Mapping) and "pointHistory" in document:
            history = document["pointHistory"]
            if (not isinstance(history, Mapping) or history.get("version") != 1 or not isinstance(history.get("pages"), list)
                or type(history.get("count")) is not int or history["count"] < 0
                or any(not isinstance(page, Mapping) or not isinstance(page.get("key"), str)
                    or len(page["key"]) != 64 or any(char not in "0123456789abcdef" for char in page["key"])
                    or type(page.get("count")) is not int or page["count"] < 1 for page in history["pages"])
                or sum(page["count"] for page in history["pages"]) != history["count"]):
                raise ChoreStorageError("Chore point history manifest is invalid")
            for page in history["pages"]:
                await self._point_rows(page)
        if not isinstance(document, Mapping) or "durableCollections" not in document:
            return document
        if not isinstance(document.get("data"), Mapping) or not isinstance(document["data"].get("experience"), Mapping):
            raise ChoreStorageError("Chore durable workspace is invalid")
        references = document["durableCollections"]
        if not isinstance(references, Mapping) or references.get("version") not in (1, 2):
            raise ChoreStorageError("Chore durable manifest is invalid")
        restored = {}
        for name in ("occurrencesById", "pointTransactions", "progressAwards", "activity", "outbox", "rewardRequestsById", "pointProgress"):
            if name == "pointProgress" and references["version"] == 1:
                continue
            if not isinstance(references.get(name), list):
                raise ChoreStorageError("Chore durable manifest is invalid")
            items = []
            for key in references[name]:
                if not isinstance(key, str) or len(key) != 64 or any(char not in "0123456789abcdef" for char in key):
                    raise ChoreStorageError("Chore durable reference is invalid")
                try:
                    chunk = await self.hass.async_add_executor_job(_unpack_storage, await self._chunk_store(key).async_load(), MAX_WORKSPACE_BYTES)
                except Exception as err:  # noqa: BLE001
                    raise ChoreStorageError("Chore durable chunk could not be read") from err
                if not isinstance(chunk, Mapping) or chunk.get("version") != 1 or chunk.get("collection") != name or not isinstance(chunk.get("items"), list) or await self.hass.async_add_executor_job(self._chunk_hash, chunk) != key:
                    raise ChoreStorageError("Chore durable chunk is missing or corrupt")
                items.extend(chunk["items"])
            restored[name] = items
        occurrences = {}
        for item in restored["occurrencesById"]:
            if not isinstance(item, Mapping) or not isinstance(item.get("id"), str) or item["id"] in occurrences:
                raise ChoreStorageError("Chore durable occurrence is invalid")
            occurrences[item["id"]] = item
        requests = {}
        for item in restored["rewardRequestsById"]:
            if not isinstance(item, Mapping) or not isinstance(item.get("id"), str) or item["id"] in requests:
                raise ChoreStorageError("Chore durable request is invalid")
            requests[item["id"]] = item
        hydrated = {**document, "data": {**document["data"], "occurrencesById": occurrences, "activity": restored["activity"], "outbox": restored["outbox"],
            "experience": {**document["data"]["experience"], "pointTransactions": restored["pointTransactions"], "progressAwards": restored["progressAwards"], "rewardRequestsById": requests}}}
        if references["version"] == 2:
            if any(not isinstance(item, str) for item in restored["pointProgress"]):
                raise ChoreStorageError("Chore durable point progress is invalid")
            if restored["pointProgress"]:
                try:
                    hydrated["data"]["experience"]["pointProgress"] = json.loads("".join(restored["pointProgress"]))
                except ValueError as err:
                    raise ChoreStorageError("Chore durable point progress is invalid") from err
            else:
                hydrated["data"]["experience"].pop("pointProgress", None)
        hydrated.pop("durableCollections", None)
        return hydrated

    async def async_initialize(self) -> None:
        run_initial_tick = True
        async with self._lock:
            if self._loaded:
                return
            self._materialization_key = None
            primary = await self._stores["primary"].async_load()
            history = await self._stores["history"].async_load()
            journal = await self._stores["journal"].async_load()
            security = await self._stores["security"].async_load()
            alert_key = await self._stores["alert_key"].async_load()
            if not isinstance(alert_key, str) or len(alert_key) != 64:
                alert_key = secrets.token_hex(32)
                await self._stores["alert_key"].async_save(alert_key)
            if primary is None:
                last_good = await self._stores["last_good"].async_load()
                if isinstance(last_good, Mapping):
                    primary = last_good
                else:
                    primary = {"contractVersion": CONTRACT_VERSION, "revision": 0, "updatedAt": _iso(_now()), "data": _empty_data()}
            repaired_primary = False
            try:
                primary = await self._decode_storage(primary)
                data = _normalize_data(primary.get("data")) if isinstance(primary, Mapping) else _empty_data()
                if isinstance(primary, Mapping) and data != primary.get("data"):
                    primary = {
                        **primary,
                        "revision": int(primary.get("revision", 0)) + 1,
                        "updatedAt": _iso(_now()),
                        "data": data,
                    }
                    repaired_primary = True
            except ChoreAuthorityError:
                backup = await self._stores["last_good"].async_load()
                try:
                    if not isinstance(backup, Mapping):
                        raise ChoreStorageError("No healthy chore backup is available")
                    backup = await self._decode_storage(backup)
                    data = _normalize_data(backup.get("data"))
                except ChoreAuthorityError:
                    data = _empty_data()
                    primary_revision = (
                        int(primary.get("revision", 0))
                        if isinstance(primary, Mapping)
                        else 0
                    )
                    primary = {
                        "contractVersion": CONTRACT_VERSION,
                        "revision": primary_revision,
                        "updatedAt": _iso(_now()),
                        "data": data,
                    }
                    self._recovery = {
                        "backupAvailable": False,
                        "pinConfigured": isinstance(security, Mapping),
                        "reason": "workspace_invalid",
                    }
                    run_initial_tick = False
                else:
                    primary = {
                        **backup,
                        "revision": int(backup.get("revision", 0)) + 1,
                        "updatedAt": _iso(_now()),
                        "data": data,
                    }
                    repaired_primary = True
            self._document = {
                "contractVersion": CONTRACT_VERSION,
                "revision": int(primary.get("revision", 0)),
                "updatedAt": str(primary.get("updatedAt", _iso(_now()))),
                "data": data,
                "storageMaintenanceVersion": primary.get("storageMaintenanceVersion") if isinstance(primary, Mapping) else None,
                **({"pointHistory": primary["pointHistory"]} if isinstance(primary, Mapping) and "pointHistory" in primary else {}),
            }
            history_needs_repair = False
            decoded_history = None
            try:
                decoded_history = await self.hass.async_add_executor_job(_decode_history_storage, history)
                self._history = list(decoded_history["events"])
            except ChoreStorageError:
                history_needs_repair = True
                self._history = list(data.get("activity", []))
            self._history_metadata = decoded_history or {}
            self._journal = list(journal.get("commands", [])) if isinstance(journal, Mapping) else []
            self._security = dict(security) if isinstance(security, Mapping) else None
            self._alert_key = alert_key
            self._loaded = True
            history_needs_compaction = isinstance(decoded_history, Mapping) and "eventCursors" not in decoded_history
            progress_needs_rebuild = bool(self._document.get("pointHistory")) and ("definitions" not in (data["experience"].get("pointProgress") or {}) or bool((data["experience"].get("pointProgress") or {}).get("occurrences")))
            if run_initial_tick and (self._document.get("storageMaintenanceVersion") != 2
                or history_needs_repair or history_needs_compaction or progress_needs_rebuild or _split_recent_points(data["experience"]["pointTransactions"])[0]):
                previous = copy.deepcopy(self._document)
                timestamp = _iso(_now())
                repaired = await self.hass.async_add_executor_job(_compact_workspace,
                    _repair_legacy_repeats(data, timestamp)
                    if self._document.get("storageMaintenanceVersion") not in (1, 2) else data)
                changed = repaired != data or progress_needs_rebuild or bool(_split_recent_points(repaired["experience"]["pointTransactions"])[0])
                next_document = {**self._document, "storageMaintenanceVersion": 2,
                    "revision": self.revision + (1 if changed else 0),
                    "updatedAt": timestamp if changed else self._document["updatedAt"], "data": repaired}
                existing = {event.get("id") for event in self._history}
                self._history.extend(event for event in data.get("activity", []) if event["id"] not in existing)
                try:
                    await self._save(next_document, previous, storage_maintenance=True, notify=changed)
                except ChoreStorageError:
                    self._loaded = False
                    raise
            elif repaired_primary:
                await self._stores["primary"].async_save(await self._encode_storage(primary))
        if run_initial_tick:
            await self.async_tick(_now())

    async def async_start(self) -> None:
        await self.async_initialize()
        if self._unsub_interval is None:
            self._unsub_interval = async_track_time_interval(self.hass, self.async_tick, BACKGROUND_INTERVAL)
        if self._unsub_alert_actions is None:
            self._unsub_alert_actions = self.hass.bus.async_listen("mobile_app_notification_action", self.async_handle_alert_action)

    async def async_stop(self) -> None:
        if self._unsub_interval:
            self._unsub_interval()
            self._unsub_interval = None
        if self._unsub_alert_actions:
            self._unsub_alert_actions()
            self._unsub_alert_actions = None

    def alert_actions(self, item: Mapping[str, Any]) -> list[dict[str, str]]:
        """Return only commands the addressed profile can apply to this exact revision."""
        occurrence = self.data.get("occurrencesById", {}).get(item.get("occurrenceId"))
        participant = self.data.get("participantsById", {}).get(item.get("participantId"))
        definition = self.data.get("definitionsById", {}).get(occurrence.get("definitionId")) if occurrence else None
        if not occurrence or not participant or not definition or not item.get("occurrenceUpdatedAt") or item.get("occurrenceUpdatedAt") != occurrence.get("updatedAt"):
            return []
        actions: list[tuple[str, str]] = []
        if occurrence.get("status") == "available" and participant["id"] in occurrence.get("assigneeIds", []) and "complete" in participant.get("capabilities", []):
            actions.append(("claim", "Claim"))
        if occurrence.get("status") == "awaiting_approval" and participant["id"] in (definition.get("approval") or {}).get("approverIds", []) and "approve" in participant.get("capabilities", []):
            actions.extend((("approve", "Approve"), ("reject", "Send back")))
        if occurrence.get("status") in {"available", "claimed"} and "manage" in participant.get("capabilities", []):
            actions.append(("skip", "Skip"))
        return [{"action": f"navet_chore|{item['id']}|{name}|{self._alert_signature(item, name)}", "title": label} for name, label in actions[:3]]

    def _alert_signature(self, item: Mapping[str, Any], operation: str) -> str:
        payload = f"{item['id']}|{item.get('occurrenceUpdatedAt')}|{operation}"
        return hmac.new(bytes.fromhex(self._alert_key), payload.encode(), hashlib.sha256).hexdigest()

    async def async_handle_alert_action(self, event: Any) -> None:
        """Apply mobile notification buttons through the same chore command path."""
        action_id = getattr(event, "data", {}).get("action")
        if not isinstance(action_id, str) or not action_id.startswith("navet_chore|"):
            return
        parts = action_id.split("|")
        if len(parts) != 4:
            return
        _, outbox_id, operation, signature = parts
        item = next((candidate for candidate in self.data.get("outbox", []) if candidate.get("id") == outbox_id), None)
        if (not item or item.get("status") != "delivered"
            or not hmac.compare_digest(signature, self._alert_signature(item, operation))
            or action_id not in {choice["action"] for choice in self.alert_actions(item)}):
            return
        command = {"type": operation, "participantId": item["participantId"]}
        if operation == "skip":
            command["reason"] = "Skipped from chore alert"
        try:
            await self.async_command({"commandId": f"alert:{outbox_id}:{operation}",
                "baseRevision": self.revision,
                "action": {"type": "occurrence_action", "occurrenceId": item["occurrenceId"],
                    "expectedOccurrenceUpdatedAt": item["occurrenceUpdatedAt"], "action": command}}, trusted_service=True)
        except ChoreAuthorityError:
            return

    @property
    def revision(self) -> int:
        return int((self._document or {}).get("revision", 0))

    @property
    def data(self) -> dict[str, Any]:
        return (self._document or {"data": _empty_data()})["data"]

    def _public_document(self) -> dict[str, Any]:
        return {
            "contractVersion": CONTRACT_VERSION,
            "revision": self.revision,
            "updatedAt": self._document["updatedAt"] if self._document else _iso(_now()),
            "data": json.loads(json.dumps(self.data)),
            "management": {"pinConfigured": self._security is not None},
        }

    def _raise_if_recovery_required(self) -> None:
        if self._recovery:
            error = ChoreStorageError(
                "Chore data could not be read. Repair it from the last healthy copy or start over."
            )
            error.code = "workspace_invalid"
            raise error

    def projection(self) -> dict[str, Any]:
        now = _now()
        counts = {"dueNow": 0, "overdue": 0, "awaitingApproval": 0, "completedToday": 0}
        next_items: list[dict[str, Any]] = []
        for occurrence in self.data.get("occurrencesById", {}).values():
            status = occurrence.get("status")
            if status == "awaiting_approval":
                counts["awaitingApproval"] += 1
            if status == "done" and occurrence.get("completedAt", "")[:10] == _iso(now)[:10]:
                counts["completedToday"] += 1
            if status in {"available", "claimed", "awaiting_approval"}:
                due = _parse_iso(occurrence.get("dueAt", _iso(now)))
                if now > due:
                    counts["overdue"] += 1
                elif now >= _parse_iso(occurrence.get("scheduledAt", _iso(now))):
                    counts["dueNow"] += 1
                next_items.append({"occurrenceId": occurrence.get("id"), "definitionId": occurrence.get("definitionId"), "scheduledAt": occurrence.get("scheduledAt"), "status": status})
        next_items.sort(key=lambda item: str(item.get("scheduledAt", "")))
        state = "overdue" if counts["overdue"] else "awaiting_approval" if counts["awaitingApproval"] else "due" if counts["dueNow"] else "idle"
        return {"contractVersion": 1, "generatedAt": _iso(now), "revision": self.revision, "state": state, "counts": counts, "next": next_items[:10]}

    def subscribe(self, callback_fn: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        self._subscribers.add(callback_fn)

        def unsubscribe() -> None:
            self._subscribers.discard(callback_fn)

        return unsubscribe

    async def _collect_unreferenced_chunks(self, payloads: Mapping[str, Any]) -> None:
        """Collect only after both manifests are committed under the authority lock."""
        try:
            directory = Path(self.hass.config.path(".storage"))
            prefix = f"{WORKSPACE_KEY}.chunk."
            def candidates() -> list[str]:
                if not directory.exists():
                    return []
                return [entry.name[len(prefix):] for entry in directory.iterdir() if entry.name.startswith(prefix)]
            keys = await self.hass.async_add_executor_job(candidates)
            if not keys:
                return
            retained: set[str] = set()
            for name in ("primary", "last_good"):
                if name not in payloads:
                    continue
                stored = await self.hass.async_add_executor_job(_unpack_storage, payloads[name], MAX_WORKSPACE_BYTES)
                history = stored.get("pointHistory", {})
                retained.update(page["key"] for page in history.get("pages", []))
                references = stored.get("durableCollections", {})
                for collection, chunk_keys in references.items():
                    if collection != "version":
                        retained.update(chunk_keys)
            for key in keys:
                if len(key) == 64 and all(char in "0123456789abcdef" for char in key) and key not in retained:
                    await self._chunk_store(key).async_remove()
        except Exception:  # noqa: BLE001
            # Cleanup must not invalidate a committed write; retry after the next save.
            return

    async def _save(self, next_document: dict[str, Any], previous: dict[str, Any], *, storage_maintenance: bool = False, notify: bool = True, replace_point_history: bool = False) -> None:
        if not replace_point_history and previous.get("pointHistory") and "pointHistory" not in next_document:
            next_document["pointHistory"] = previous["pointHistory"]
        try:
            await self._archive_points(next_document)
        except Exception as err:  # noqa: BLE001
            self._loaded = False
            raise ChoreStorageError("Chore storage could not finish the request") from err
        next_document["storageMaintenanceVersion"] = 2
        next_document["data"] = await self.hass.async_add_executor_job(_compact_workspace, next_document["data"])
        previous = {**previous, "data": await self.hass.async_add_executor_job(_compact_workspace, previous["data"])}
        if not storage_maintenance:
            next_document["data"]["outbox"] = _without_stale_alerts(next_document["data"])
            retention = next_document["data"].get("historyRetention") or DEFAULT_RETENTION
            boundary = _now() - timedelta(days=int(retention["maxAgeDays"]))
            self._history = [
                event
                for event in self._history
                if _valid_timestamp(event.get("timestamp"))
                and _parse_iso(event["timestamp"]) >= boundary
            ][-min(MAX_HISTORY_ITEMS, int(retention["maxEvents"])):]
        self._history_metadata = await self.hass.async_add_executor_job(_compact_history, {**self._history_metadata,
            "contractVersion": CONTRACT_VERSION, "events": self._history})
        self._history = self._history_metadata["events"]
        try:
            payloads = {
                "primary": await self._encode_storage(next_document),
                "last_good": await self._encode_storage(previous),
                "history": await self.hass.async_add_executor_job(_pack_storage, self._history_metadata),
                "journal": {"contractVersion": CONTRACT_VERSION, "commands": self._journal[-MAX_JOURNAL_ITEMS:]},
            }
        except Exception as err:  # noqa: BLE001
            self._loaded = False
            raise ChoreStorageError("Chore storage could not finish the request") from err
        limits = {
            "primary": MAX_WORKSPACE_BYTES,
            "last_good": MAX_WORKSPACE_BYTES,
            "history": MAX_HISTORY_BYTES,
            "journal": MAX_JOURNAL_BYTES,
        }
        for key, payload in payloads.items():
            if await self.hass.async_add_executor_job(_storage_size, payload) > limits[key]:
                self._loaded = False
                raise ChoreStorageError("Chore workspace is too large")
        try:
            await self._stores["last_good"].async_save(payloads["last_good"])
            if storage_maintenance:
                # Commit the upgrade marker last, so interruption retries the complete repair.
                await self._stores["history"].async_save(payloads["history"])
                await self._stores["journal"].async_save(payloads["journal"])
                await self._stores["primary"].async_save(payloads["primary"])
            else:
                await self._stores["primary"].async_save(payloads["primary"])
                await self._stores["history"].async_save(payloads["history"])
                await self._stores["journal"].async_save(payloads["journal"])
        except Exception as err:  # noqa: BLE001
            self._loaded = False
            raise ChoreStorageError("Chore storage could not finish the request") from err
        await self._collect_unreferenced_chunks(payloads)
        self._document = next_document
        self._recovery = None
        if not notify:
            return
        projection = self.projection()
        for subscriber in tuple(self._subscribers):
            try:
                subscriber(self._public_document())
            except Exception:  # noqa: BLE001
                continue
        self.hass.bus.async_fire("navet_chore_projection", projection)

    async def _commit_locked(self, data: dict[str, Any], activities: list[dict[str, Any]], command_id: str, timestamp: str, *, point_history: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if any(activity["type"] == "workspace_imported" for activity in activities):
            self._materialization_key = None
        previous = dict(self._document or {})
        previous["data"] = json.loads(json.dumps(self.data))
        stale_delivered = [item for item in previous["data"].get("outbox", [])
            if item.get("status") == "delivered" and item.get("occurrenceUpdatedAt")
            and (old := previous["data"].get("occurrencesById", {}).get(item.get("occurrenceId")))
            and old.get("updatedAt") == item.get("occurrenceUpdatedAt")
            and data.get("occurrencesById", {}).get(item.get("occurrenceId"), {}).get("updatedAt") != old.get("updatedAt")]
        existing_history_ids = {item.get("id") for item in self._history}
        for activity in activities:
            if not _bookkeeping(activity["type"]) and activity["id"] not in existing_history_ids:
                self._history.append(activity)
                existing_history_ids.add(activity["id"])
        data["activity"] = (list(data.get("activity", [])) + activities)[-MAX_ACTIVITY_ITEMS:]
        existing_outbox = {item.get("id") for item in data.get("outbox", [])}
        additions = [
            _outbox(activity)
            for activity in activities
            if activity["type"] != "points_adjusted"
            and _outbox(activity)["id"] not in existing_outbox
        ]
        data["outbox"] = (list(data.get("outbox", [])) + additions)[-MAX_OUTBOX_ITEMS:]
        next_document = {"contractVersion": CONTRACT_VERSION, "revision": self.revision + 1, "updatedAt": timestamp, "data": data}
        if point_history is not None:
            next_document["pointHistory"] = copy.deepcopy(point_history)
        if command_id:
            self._journal.append({"commandId": command_id, "revision": next_document["revision"], "timestamp": timestamp})
        await self._save(next_document, previous, replace_point_history=any(item["type"] == "workspace_imported" for item in activities))
        for item in stale_delivered:
            target = str(item.get("destinationTarget", "")).removeprefix("notify.")
            if not target.startswith("mobile_app_"):
                continue
            try:
                await self.hass.services.async_call("notify", target,
                    {"message": "clear_notification", "data": {"tag": f"navet_chore_{item['id']}"}}, blocking=False)
            except Exception:  # noqa: BLE001
                continue
        return self._public_document()

    async def _reset_locked(self, timestamp: str) -> dict[str, Any]:
        previous = dict(self._document or {})
        previous["data"] = json.loads(json.dumps(self.data))
        self._history = []
        self._materialization_key = None
        self._history_metadata = {}
        self._journal = []
        self._security = None
        self._sessions.clear()
        next_document = {
            "contractVersion": CONTRACT_VERSION,
            "revision": self.revision + 1,
            "updatedAt": timestamp,
            "data": _empty_data(),
        }
        await self._save(next_document, previous, replace_point_history=True)
        for store_name in ("last_good", "history", "journal"):
            await self._stores[store_name].async_remove()
        await self._stores["security"].async_remove()
        # Reset discards recovery too; its chunks are now safe to collect.
        await self._collect_unreferenced_chunks({"primary": await self._stores["primary"].async_load()})
        result = self._public_document()
        result["management"] = {"pinConfigured": False}
        return result

    async def async_command(self, request: Mapping[str, Any], user_id: str | None = None, *, trusted_service: bool = False) -> dict[str, Any]:
        await self.async_initialize()
        self._raise_if_recovery_required()
        command_id = str(request.get("commandId", ""))
        if not command_id or len(command_id) > 200:
            raise ChoreAuthorityError("Chore command is invalid")
        async with self._lock:
            if any(item.get("commandId") == command_id for item in self._journal) or any(item.get("commandId") == command_id for item in self.data.get("activity", [])):
                return self._public_document()
            base_revision = request.get("baseRevision")
            action = request.get("action")
            rebasable = isinstance(action, Mapping) and action.get("type") in {
                "occurrence_action", "experience_points_adjust", "reward_request", "reward_decision", "reminder_acknowledge"}
            if (type(base_revision) is int and 0 <= base_revision < self.revision and rebasable
                and not _has_command_coverage(base_revision, self.revision, self._journal[-MAX_JOURNAL_ITEMS:])):
                raise ChoreCommandExpiredError("Chore action could not be applied")
            if (type(base_revision) is not int or base_revision != self.revision
                and not (0 <= base_revision < self.revision and rebasable)):
                raise ChoreConflictError("Chore workspace changed on another client")
            if not isinstance(action, Mapping):
                raise ChoreAuthorityError("Chore command is invalid")
            if self._security and self._requires_management(action) and not trusted_service and not self._session_valid(str(request.get("managementSessionToken", "")), user_id):
                raise ChoreAuthorityError("Unlock chore management to continue")
            timestamp = _iso(_now())
            data = json.loads(json.dumps(self.data))
            activities: list[dict[str, Any]] = []
            if action.get("type") == "occurrence_action":
                expected = action.get("expectedOccurrenceUpdatedAt")
                if expected and data["occurrencesById"].get(str(action.get("occurrenceId", "")), {}).get("updatedAt") != expected:
                    raise ChoreAuthorityError("This chore alert is out of date")
                occurrence_id = str(action.get("occurrenceId", ""))
                previous_completed_at = data["occurrencesById"].get(occurrence_id, {}).get("completedAt")
                data, activity = _apply_occurrence(data, occurrence_id, action.get("action", {}), timestamp, command_id)
                activities.append(activity)
                occurrence = data["occurrencesById"][occurrence_id]
                definition = data["definitionsById"][occurrence["definitionId"]]
                if definition["schedule"]["frequency"] == "after_completion" and previous_completed_at != occurrence.get("completedAt"):
                    now = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
                    data, additional = _materialize(data, _iso(now - timedelta(days=RETENTION_DAYS)),
                        _iso(now + timedelta(days=MATERIALIZATION_DAYS)), timestamp, f"{command_id}:recurrence", occurrence["definitionId"])
                    activities.extend(additional)
            elif action.get("type") == "materialize_occurrences":
                data, additional = _materialize(data, str(action.get("rangeStart")), str(action.get("rangeEnd")), timestamp, command_id)
                if (data["occurrencesById"] == self.data["occurrencesById"]
                    and data.get("outbox", []) == self.data.get("outbox", [])):
                    return self._public_document()
                activities.extend(additional)
            elif action.get("type") == "vacation_reschedule":
                data, additional = _vacation_reschedule(data, action, timestamp, command_id)
                activities.extend(additional)
            else:
                data, activity = self._apply_workspace_action(data, action, timestamp, command_id)
                activities.append(activity)
            return await self._commit_locked(data, activities, command_id, timestamp)

    @staticmethod
    def _requires_management(action: Mapping[str, Any]) -> bool:
        return str(action.get("type")) in {"participant_create", "participant_update", "definition_create", "definition_update", "definition_archive", "definition_restore", "definition_delete", "retention_update", "experience_update", "experience_points_adjust", "reward_decision", "vacation_reschedule"}

    def _apply_workspace_action(self, data: dict[str, Any], action: Mapping[str, Any], timestamp: str, command_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        data = {**data, "occurrencesById": _retain_supersession(data["occurrencesById"], data["definitionsById"], timestamp, data.get("activity", []), data["participantsById"])}
        action_type = str(action.get("type"))
        actor = str(action.get("actorParticipantId", ""))
        if action_type == "participant_create":
            participant = dict(action.get("participant", {}))
            _validate_participant_pause(participant)
            participant_id = str(participant.get("id", ""))
            if not participant_id or participant_id in data["participantsById"]:
                raise ChoreAuthorityError("Household profile already exists")
            if data["participantsById"] and not _active_manager(data, actor):
                raise ChoreAuthorityError("Only a household manager can change chores and profiles")
            if not data["participantsById"] and "manage" not in participant.get("capabilities", []):
                raise ChoreAuthorityError("The first household profile must be a manager")
            data["participantsById"] = {**data["participantsById"], participant_id: participant}
            return data, _activity(command_id, timestamp, "participant_created", participantId=participant_id, actorParticipantId=actor or None)
        if action_type == "participant_update":
            _require_manager(data, actor)
            participant = dict(action.get("participant", {}))
            _validate_participant_pause(participant)
            current = data["participantsById"].get(participant.get("id"))
            if not current or participant.get("createdAt") != current.get("createdAt"):
                raise ChoreAuthorityError("Household profile update is invalid")
            participants = {**data["participantsById"], participant["id"]: participant}
            if not any(not _participant_paused(item, _parse_iso(timestamp)) and "manage" in item.get("capabilities", []) for item in participants.values()):
                raise ChoreAuthorityError("The household needs an active manager")
            data["participantsById"] = participants
            if current.get("pausedAt") != participant.get("pausedAt") or current.get("resumeAt") != participant.get("resumeAt"):
                removed_ids = {
                    key for key, occurrence in data["occurrencesById"].items()
                    if occurrence.get("status") == "available"
                    and "carriedForwardFrom" not in occurrence
                    and not (participant["id"] in occurrence.get("assigneeIds", []) and _participant_paused(participant, _parse_iso(occurrence["scheduledAt"])))
                    and _parse_iso(occurrence["scheduledAt"]) > _parse_iso(timestamp)
                    and (
                        participant["id"] in data["definitionsById"].get(occurrence.get("definitionId"), {}).get("assignment", {}).get("participantIds", [])
                        or participant["id"] in data["definitionsById"].get(occurrence.get("definitionId"), {}).get("assignment", {}).get("standbyParticipantIds", [])
                    )
                }
                data["occurrencesById"] = {key: value for key, value in data["occurrencesById"].items() if key not in removed_ids}
                data["outbox"] = [item for item in data["outbox"] if item.get("status") == "delivered" or item.get("occurrenceId") not in removed_ids]
            return data, _activity(command_id, timestamp, "participant_updated", participantId=participant["id"], actorParticipantId=actor)
        if action_type in {"definition_create", "definition_update"}:
            _require_manager(data, actor)
            definition = dict(action.get("definition", {}))
            notify_on = (definition.get("reminderPolicy") or {}).get("notifyOn", [])
            if not isinstance(notify_on, list) or any(item not in {"claimed", "completed", "approved", "rejected", "skipped"} for item in notify_on):
                raise ChoreAuthorityError("Chore notification events are invalid")
            _repair_rotation_cursor(definition)
            _validate_rotation_fields(definition)
            definition_id = str(definition.get("id", ""))
            if not definition_id or (action_type == "definition_create" and definition_id in data["definitionsById"]) or (action_type == "definition_update" and definition_id not in data["definitionsById"]):
                raise ChoreAuthorityError("Chore is no longer available")
            for participant_id in definition.get("assignment", {}).get("participantIds", []):
                _require_capability(data, str(participant_id), "complete")
            for participant_id in definition.get("assignment", {}).get("standbyParticipantIds", []):
                participant = data["participantsById"].get(str(participant_id))
                if not isinstance(participant, Mapping) or "complete" not in participant.get("capabilities", []):
                    raise ChoreAuthorityError("Chore standby includes an ineligible participant")
            for participant_id in definition.get("approval", {}).get("approverIds", []):
                _require_capability(data, str(participant_id), "approve")
            current = data["definitionsById"].get(definition_id)
            if current and any(current.get(key) != definition.get(key) for key in ("schedule", "assignment", "dueWindowMinutes")):
                removed_ids = {
                    key for key, occurrence in data["occurrencesById"].items()
                    if occurrence.get("definitionId") == definition_id
                    and _parse_iso(occurrence["scheduledAt"]) > _parse_iso(timestamp)
                    and occurrence.get("status") == "available"
                    and "carriedForwardFrom" not in occurrence
                }
                data["occurrencesById"] = {key: value for key, value in data["occurrencesById"].items() if key not in removed_ids}
                data["outbox"] = [item for item in data["outbox"] if item.get("status") == "delivered" or item.get("occurrenceId") not in removed_ids]
            data["definitionsById"] = {**data["definitionsById"], definition_id: definition}
            return data, _activity(command_id, timestamp, "definition_created" if action_type == "definition_create" else "definition_updated", definitionId=definition_id, actorParticipantId=actor)
        if action_type in {"definition_archive", "definition_restore"}:
            _require_manager(data, actor)
            definition_id = str(action.get("definitionId", ""))
            definition = data["definitionsById"].get(definition_id)
            if not definition:
                raise ChoreAuthorityError("Chore is no longer available")
            next_definition = {**definition, "enabled": action_type == "definition_restore", "updatedAt": timestamp}
            if action_type == "definition_archive":
                next_definition["archivedAt"] = timestamp
                data["occurrencesById"] = {key: item for key, item in data["occurrencesById"].items() if item.get("definitionId") != definition_id or item.get("status") in {"done", "skipped"} or (item.get("status") == "missed" and (item.get("supersededAt") or item.get("carriedForwardTo")))}
            else:
                next_definition.pop("archivedAt", None)
            data["definitionsById"] = {**data["definitionsById"], definition_id: next_definition}
            return data, _activity(command_id, timestamp, "definition_archived" if action_type == "definition_archive" else "definition_updated", definitionId=definition_id, actorParticipantId=actor)
        if action_type == "definition_delete":
            _require_manager(data, actor)
            definition_id = str(action.get("definitionId", ""))
            if definition_id not in data["definitionsById"]:
                raise ChoreAuthorityError("Chore is no longer available")
            data["definitionsById"].pop(definition_id)
            removed_occurrence_ids = {
                occurrence_id
                for occurrence_id, occurrence in data["occurrencesById"].items()
                if occurrence.get("definitionId") == definition_id
            }
            removed_activity_ids = {
                activity.get("id")
                for activity in data.get("activity", [])
                if activity.get("occurrenceId") in removed_occurrence_ids
            }
            data["occurrencesById"] = {
                occurrence_id: occurrence
                for occurrence_id, occurrence in data["occurrencesById"].items()
                if occurrence_id not in removed_occurrence_ids
            }
            data["outbox"] = [
                item
                for item in data.get("outbox", [])
                if (not item.get("occurrenceId") or item.get("occurrenceId") not in removed_occurrence_ids)
                and item.get("activityId") not in removed_activity_ids
            ]
            experience = data.get("experience", {})
            experience.get("presentationByDefinitionId", {}).pop(definition_id, None)
            missions = {}
            for mission_id, mission in experience.get("missionsById", {}).items():
                definition_ids = [item for item in mission.get("definitionIds", []) if item != definition_id]
                if definition_ids:
                    missions[mission_id] = {**mission, "definitionIds": definition_ids}
            experience["missionsById"] = missions
            if "awardedMissionIds" in experience:
                experience["awardedMissionIds"] = [
                    mission_id for mission_id in experience["awardedMissionIds"] if mission_id in missions
                ]
            return data, _activity(command_id, timestamp, "definition_deleted", definitionId=definition_id, actorParticipantId=actor)
        if action_type == "retention_update":
            _require_manager(data, actor)
            policy = dict(action.get("policy", {}))
            if not (30 <= int(policy.get("maxAgeDays", 0)) <= 3650 and 1000 <= int(policy.get("maxEvents", 0)) <= 100000):
                raise ChoreAuthorityError("Chore history retention policy is invalid")
            data["historyRetention"] = policy
            return data, _activity(command_id, timestamp, "retention_updated", actorParticipantId=actor)
        if action_type == "experience_update":
            _require_manager(data, actor)
            updated = action.get("experience")
            current = data.get("experience") or _empty_data()["experience"]
            if not isinstance(updated, Mapping) or updated.get("version") != 2:
                raise ChoreAuthorityError("Chore experience data is invalid")
            _validate_progress_targets(updated)
            for key in ("rewardRequestsById", "pointTransactions", "pointProgress", "progressAwards", "earnedPointsByParticipant"):
                if updated.get(key) != current.get(key):
                    raise ChoreAuthorityError("Reward and point history can only change through household actions")
            data["experience"] = dict(updated)
            return data, _activity(command_id, timestamp, "experience_updated", actorParticipantId=actor)
        if action_type == "experience_points_adjust":
            _require_manager(data, actor)
            participant_id = str(action.get("participantId", ""))
            if participant_id not in data["participantsById"]:
                raise ChoreAuthorityError("Chore participant is no longer available")
            points_delta = action.get("pointsDelta")
            if (
                not isinstance(points_delta, int)
                or isinstance(points_delta, bool)
                or points_delta == 0
                or abs(points_delta) > 10_000
            ):
                raise ChoreAuthorityError("Point adjustment must be a non-zero whole number up to 10000")
            reason_value = action.get("reason")
            if reason_value is not None and not isinstance(reason_value, str):
                raise ChoreAuthorityError("Point adjustment reason must be text")
            reason = reason_value.strip() if isinstance(reason_value, str) else None
            experience = dict(data.get("experience") or _empty_data()["experience"])
            balances = _experience_point_balances(data, experience)
            next_balance = balances.get(participant_id, 0) + points_delta
            if abs(next_balance) > 1_000_000_000:
                raise ChoreAuthorityError("Point balance must stay between -1000000000 and 1000000000")
            balances[participant_id] = next_balance
            experience["earnedPointsByParticipant"] = balances
            experience["pointTransactions"] = [*experience.get("pointTransactions", []), {
                "id": f"points:{command_id}", "participantId": participant_id,
                "pointsDelta": points_delta, "kind": "adjustment",
                "timestamp": timestamp, "commandId": command_id,
            }]
            data["experience"] = experience
            return data, _activity(
                command_id,
                timestamp,
                "points_adjusted",
                actorParticipantId=actor,
                participantId=participant_id,
                pointsDelta=points_delta,
                reason=reason or None,
            )
        if action_type == "reward_request":
            participant_id = str(action.get("participantId", ""))
            participant = data["participantsById"].get(participant_id)
            if not isinstance(participant, Mapping) or _participant_paused(participant, _parse_iso(timestamp)) or "complete" not in participant.get("capabilities", []):
                raise ChoreAuthorityError("Chore participant is not active")
            experience = dict(data.get("experience") or _empty_data()["experience"])
            if experience.get("gamificationMode") == "off":
                raise ChoreAuthorityError("Rewards are unavailable")
            request_id = str(action.get("requestId", ""))
            requests = dict(experience.get("rewardRequestsById", {}))
            if not request_id or request_id in requests:
                raise ChoreAuthorityError("Reward request already exists")
            reward = experience.get("rewardGoalsById", {}).get(action.get("rewardId"))
            if not isinstance(reward, Mapping) or not reward.get("enabled") or reward.get("participantId") not in (None, participant_id):
                raise ChoreAuthorityError("Reward is unavailable")
            cost = reward.get("targetPoints")
            if type(cost) is not int or cost < 1 or _experience_point_balances(data, experience).get(participant_id, 0) < cost:
                raise ChoreAuthorityError("Not enough points for this reward")
            requests[request_id] = {"id": request_id, "rewardId": reward["id"], "rewardTitle": reward["title"],
                "cost": cost, "participantId": participant_id, "status": "requested",
                "requestedAt": timestamp, "updatedAt": timestamp}
            experience["rewardRequestsById"] = requests
            data["experience"] = experience
            return data, _activity(command_id, timestamp, "reward_requested", actorParticipantId=participant_id, participantId=participant_id)
        if action_type == "reward_decision":
            _require_manager(data, actor)
            experience = dict(data.get("experience") or _empty_data()["experience"])
            requests = dict(experience.get("rewardRequestsById", {}))
            request = requests.get(action.get("requestId"))
            if not isinstance(request, Mapping):
                raise ChoreAuthorityError("Reward request is no longer available")
            decision = action.get("decision")
            if decision not in ("approve", "decline", "fulfill", "refund"):
                raise ChoreAuthorityError("Reward decision is invalid")
            if ((decision in ("approve", "decline") and request["status"] != "requested")
                or (decision == "fulfill" and request["status"] != "approved")
                or (decision == "refund" and request["status"] not in ("approved", "fulfilled"))):
                raise ChoreAuthorityError("Reward request has already changed")
            status = {"approve": "approved", "decline": "declined", "fulfill": "fulfilled", "refund": "refunded"}[decision]
            points_delta = -request["cost"] if decision == "approve" else request["cost"] if decision == "refund" else 0
            balances = _experience_point_balances(data, experience)
            participant_id = request["participantId"]
            if points_delta < 0 and balances.get(participant_id, 0) < request["cost"]:
                raise ChoreAuthorityError("Not enough points for this reward")
            if points_delta:
                balances[participant_id] = balances.get(participant_id, 0) + points_delta
            experience["pointTransactions"] = [*experience.get("pointTransactions", []), {
                "id": f"points:reward:{request['id']}:{decision}", "participantId": participant_id,
                "pointsDelta": points_delta, "kind": "reward" if decision == "approve" else "refund" if decision == "refund" else "reward_decision",
                "timestamp": timestamp, "commandId": command_id, "rewardRequestId": request["id"],
            }]
            requests[request["id"]] = {**request, "status": status, "updatedAt": timestamp,
                "managerParticipantId": actor, "reason": str(action.get("reason") or "").strip()}
            experience["rewardRequestsById"] = requests
            experience["earnedPointsByParticipant"] = balances
            data["experience"] = experience
            return data, _activity(command_id, timestamp, f"reward_{status}", actorParticipantId=actor,
                participantId=participant_id, reason=str(action.get("reason") or "").strip() or None,
                pointsDelta=points_delta if points_delta and abs(points_delta) <= 10000 else None)
        if action_type == "reminder_acknowledge":
            actor_record = _require_capability(data, actor, "complete")
            outbox_id = str(action.get("outboxId", ""))
            target = next((item for item in data["outbox"] if item.get("id") == outbox_id and str(item.get("eventType", "")).startswith("reminder_")), None)
            if not target or (target.get("participantId") != actor and "manage" not in actor_record.get("capabilities", [])):
                raise ChoreAuthorityError("Participant cannot acknowledge this chore reminder")
            data["outbox"] = [{**item, "status": "delivered", "deliveredAt": timestamp, "lastAttemptAt": timestamp} if item.get("id") == outbox_id else item for item in data["outbox"]]
            return data, _activity(command_id, timestamp, "reminder_acknowledged", outboxId=outbox_id, participantId=target.get("participantId"), actorParticipantId=actor)
        if action_type == "outbox_delivery_update":
            outbox_id = str(action.get("outboxId", ""))
            if not any(item.get("id") == outbox_id for item in data["outbox"]):
                raise ChoreAuthorityError("Chore outbox item is no longer available")
            status = str(action.get("status"))
            if status not in {"delivered", "failed"}:
                raise ChoreAuthorityError("Chore delivery status is invalid")
            data["outbox"] = [{**item, "status": status, "attempts": int(item.get("attempts", 0)) + 1, "lastAttemptAt": timestamp, "deliveredAt": timestamp if status == "delivered" else None, "lastError": str(action.get("error", "")) if status == "failed" else None, "nextAttemptAt": _iso(_parse_iso(timestamp) + timedelta(milliseconds=min(3_600_000, (2 ** min(int(item.get("attempts", 0)) + 1, 10)) * 30_000))) if status == "failed" else item.get("nextAttemptAt")} if item.get("id") == outbox_id else item for item in data["outbox"]]
            return data, _activity(command_id, timestamp, "outbox_delivery_updated", outboxId=outbox_id, reason=str(action.get("error", "")) if status == "failed" else None)
        raise ChoreAuthorityError("Unsupported chore workspace action")

    def _session_valid(self, token: str, user_id: str | None) -> bool:
        session = self._sessions.get(token)
        if not session or session["expiresAt"] <= _now().timestamp() or session.get("userId") != user_id:
            self._sessions.pop(token, None)
            return False
        return True

    async def async_verify_pin(self, pin: str, user_id: str | None) -> dict[str, Any]:
        await self.async_initialize()
        if not self._security:
            raise ChoreAuthorityError("A management PIN has not been configured")
        if not isinstance(pin, str) or len(pin) < 4 or len(pin) > 8 or any(item not in PIN_PATTERN for item in pin):
            raise ChoreAuthorityError("The management PIN is incorrect")
        candidate = hashlib.sha256(f"{self._security['salt']}:{pin}".encode()).hexdigest()
        if not hmac.compare_digest(candidate, str(self._security.get("pinHash", ""))):
            raise ChoreAuthorityError("The management PIN is incorrect")
        token = secrets.token_urlsafe(32)
        expires = _now().timestamp() + MANAGEMENT_SESSION_SECONDS
        self._sessions[token] = {"userId": user_id, "expiresAt": expires}
        return {"pinConfigured": True, "sessionToken": token, "expiresAt": datetime.fromtimestamp(expires, timezone.utc).isoformat().replace("+00:00", "Z")}

    async def async_configure_pin(self, actor_id: str, pin: str, token: str | None, user_id: str | None) -> dict[str, Any]:
        await self.async_initialize()
        _require_manager(self.data, actor_id)
        if not isinstance(pin, str) or len(pin) < 4 or len(pin) > 8 or any(item not in PIN_PATTERN for item in pin):
            raise ChoreAuthorityError("Use a 4 to 8 digit PIN for an active manager")
        if self._security and not self._session_valid(token or "", user_id):
            raise ChoreAuthorityError("Unlock chore management before changing its PIN")
        salt = secrets.token_hex(24)
        self._security = {"contractVersion": CONTRACT_VERSION, "salt": salt, "pinHash": hashlib.sha256(f"{salt}:{pin}".encode()).hexdigest(), "updatedAt": _iso(_now())}
        if len(json.dumps(self._security, separators=(",", ":")).encode()) > MAX_SECURITY_BYTES:
            raise ChoreStorageError("Chore management security is too large")
        await self._stores["security"].async_save(self._security)
        return await self.async_verify_pin(pin, user_id)

    async def async_remove_pin(
        self,
        actor_id: str,
        token: str | None,
        user_id: str | None,
    ) -> dict[str, Any]:
        await self.async_initialize()
        _require_manager(self.data, actor_id)
        if not self._security:
            raise ChoreAuthorityError("A management PIN has not been configured")
        if not self._session_valid(token or "", user_id):
            raise ChoreAuthorityError("Unlock chore management before removing its PIN")
        self._security = None
        self._sessions.clear()
        await self._stores["security"].async_remove()
        return {"pinConfigured": False}

    async def async_recover(self, request: Mapping[str, Any], user_id: str | None) -> dict[str, Any]:
        await self.async_initialize()
        if str(request.get("action")) not in {"restore_backup", "reset"}:
            raise ChoreAuthorityError("Choose repair or start over to recover chores")
        expected_confirmation = "REPAIR CHORES" if request.get("action") == "restore_backup" else "RESET CHORES"
        if request.get("confirmation") != expected_confirmation:
            raise ChoreAuthorityError("Choose repair or start over to recover chores")
        if self._security and not self._session_valid(str(request.get("managementSessionToken", "")), user_id):
            raise ChoreAuthorityError("Unlock chore management to continue")
        async with self._lock:
            timestamp = _iso(_now())
            if request.get("action") == "restore_backup":
                backup = await self._stores["last_good"].async_load()
                if not isinstance(backup, Mapping):
                    raise ChoreAuthorityError("No healthy chore backup is available")
                backup = await self._decode_storage(backup)
                data = _normalize_data(backup.get("data"))
            else:
                return await self._reset_locked(timestamp)
            return await self._commit_locked(
                data,
                [_activity(f"recovery:{timestamp}", timestamp, "workspace_imported")],
                "",
                timestamp,
                point_history=backup.get("pointHistory"),
            )

    async def async_restore(self, request: Mapping[str, Any], user_id: str | None) -> dict[str, Any]:
        await self.async_initialize()
        document = request.get("document")
        if (
            not isinstance(document, Mapping)
            or document.get("contract") != "navet.chores"
            or document.get("version") != 1
            or not _valid_timestamp(document.get("exportedAt"))
            or not isinstance(document.get("workspace"), Mapping)
            or not isinstance(document.get("events", []), list)
            or any(
                not _valid_activity(item) for item in document.get("events", [])
            )
        ):
            raise ChoreAuthorityError("Chore backup is invalid")
        if self._security and not self._session_valid(str(request.get("managementSessionToken", "")), user_id):
            raise ChoreAuthorityError("Unlock chore management to continue")
        async with self._lock:
            command_id = str(request.get("commandId", ""))
            if not command_id or not isinstance(request.get("baseRevision"), int):
                raise ChoreAuthorityError("Chore administration request is invalid")
            if any(item.get("commandId") == command_id for item in self._journal):
                return self._public_document()
            if request["baseRevision"] != self.revision:
                raise ChoreConflictError("Chore workspace changed on another client")
            imported = _normalize_data(document["workspace"])
            if "pointProgress" in imported.get("experience", {}):
                raise ChoreAuthorityError("Chore backup is invalid")
            actor_id = str(request.get("actorParticipantId", ""))
            if self.data["participantsById"]:
                _require_manager(self.data, actor_id)
            else:
                _require_manager(imported, actor_id)
            mode = str(request.get("mode", "replace"))
            if mode not in {"merge", "replace"}:
                raise ChoreAuthorityError("Chore restore mode is invalid")
            self._materialization_key = None
            if mode == "replace":
                data = {**imported, "outbox": []}
                self._history = list(document.get("events", []))[-MAX_HISTORY_ITEMS:]
                self._history_metadata = {}
            else:
                data, merged_events = _merge_imported_workspace(
                    await self._full_point_data(),
                    self._history,
                    imported,
                    list(document.get("events", [])),
                    _iso(_now()),
                )
                self._history = merged_events[-MAX_HISTORY_ITEMS:]
            timestamp = _iso(_now())
            return await self._commit_locked(data, [_activity(command_id, timestamp, "workspace_imported")], command_id, timestamp)

    async def async_reset(self, request: Mapping[str, Any], user_id: str | None) -> dict[str, Any]:
        await self.async_initialize()
        if request.get("confirmation") != "DELETE ALL CHORES":
            raise ChoreAuthorityError("Chore reset confirmation is invalid")
        if self._security and not self._session_valid(str(request.get("managementSessionToken", "")), user_id):
            raise ChoreAuthorityError("Unlock chore management to continue")
        async with self._lock:
            command_id = str(request.get("commandId", ""))
            if any(item.get("commandId") == command_id for item in self._journal):
                return self._public_document()
            if not command_id or request.get("baseRevision") != self.revision:
                raise ChoreConflictError("Chore workspace changed on another client")
            _require_manager(self.data, str(request.get("actorParticipantId", "")))
            timestamp = _iso(_now())
            return await self._reset_locked(timestamp)

    async def async_tick(self, _when: datetime | None = None) -> None:
        await self.async_initialize()
        if self._recovery:
            return
        async with self._lock:
            now = _now()
            checkpoint = self._scheduler_checkpoint
            if checkpoint and checkpoint[0] == self.revision and checkpoint[1] <= now < checkpoint[2]:
                return
            timestamp = _iso(now)
            range_start = _iso(now - timedelta(days=RETENTION_DAYS))
            range_end = _iso(now + timedelta(days=MATERIALIZATION_DAYS))
            key = hashlib.sha256(json.dumps([timestamp[:10], self.data["definitionsById"],
                self.data["participantsById"]], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            if self._materialization_key != key:
                data, materialized = _materialize(json.loads(json.dumps(self.data)), range_start, range_end,
                    timestamp, f"scheduler:materialize:{timestamp[:10]}")
            else:
                data, materialized = dict(self.data), []
            activities = list(materialized)
            existing = {item.get("id") for item in data.get("activity", [])} | {item.get("id") for item in self._history}
            occurrences = dict(data["occurrencesById"])
            for occurrence_id, occurrence_value in list(occurrences.items()):
                occurrence = dict(occurrence_value)
                due = _parse_iso(occurrence.get("dueAt", timestamp))
                if not any(
                    isinstance(data["participantsById"].get(item), Mapping) and
                    not _participant_paused(data["participantsById"][item], now)
                    and not _participant_paused(data["participantsById"][item], _parse_iso(occurrence["scheduledAt"]))
                    for item in occurrence.get("assigneeIds", [])
                ):
                    continue
                if now >= due and f"activity:scheduler:due:{occurrence['id']}" not in existing:
                    activities.append({"id": f"activity:scheduler:due:{occurrence['id']}", "commandId": f"scheduler:due:{occurrence['id']}", "occurrenceId": occurrence["id"], "definitionId": occurrence["definitionId"], "assigneeIds": occurrence.get("assigneeIds", []), "type": "due", "timestamp": occurrence["dueAt"]})
                if now > due and occurrence.get("status") in {"available", "claimed", "awaiting_approval"} and f"activity:scheduler:overdue:{occurrence['id']}" not in existing:
                    activities.append({"id": f"activity:scheduler:overdue:{occurrence['id']}", "commandId": f"scheduler:overdue:{occurrence['id']}", "occurrenceId": occurrence["id"], "definitionId": occurrence["definitionId"], "assigneeIds": occurrence.get("assigneeIds", []), "type": "overdue", "timestamp": occurrence["dueAt"]})
                if occurrence.get("status") not in {"available", "claimed"}:
                    continue
                definition = data["definitionsById"].get(occurrence.get("definitionId"), {})
                if definition.get("schedule", {}).get("frequency") == "after_completion":
                    continue
                superseding = _superseding_occurrence(occurrence, definition, occurrences, timestamp, data["participantsById"])
                missed = {"graceMinutes": 0, "action": "none"} if superseding else definition.get("missedPolicy") or {}
                grace = missed.get("graceMinutes")
                boundary = _parse_iso(superseding["scheduledAt"]) if superseding else due + timedelta(minutes=grace or 0)
                if not isinstance(grace, int) or now < boundary:
                    continue
                policy_action = missed.get("action")
                if not superseding and (
                    policy_action not in {"none", "skip", "carry_forward"}
                    or (policy_action == "none" and definition.get("schedule", {}).get("frequency") != "once")
                ):
                    continue
                occurrence["status"] = "skipped" if policy_action == "skip" else "missed"
                occurrence["updatedAt"] = timestamp
                if policy_action == "skip":
                    occurrence["skippedAt"] = timestamp
                else:
                    occurrence["missedAt"] = timestamp
                if superseding:
                    occurrence["supersededAt"] = superseding["scheduledAt"]
                activities.append(
                    _activity(
                        f"scheduler:missed:{occurrence_id}:{timestamp}",
                        timestamp,
                        "skipped" if policy_action == "skip" else "missed",
                        occurrenceId=occurrence_id,
                        definitionId=occurrence.get("definitionId"),
                        reason="Next scheduled occurrence started" if superseding else "Missed-work policy",
                    )
                )
                if policy_action == "carry_forward":
                    carry_days = max(1, int(missed.get("carryForwardDays", 1)))
                    carried_scheduled = _parse_iso(occurrence["scheduledAt"]) + timedelta(days=carry_days)
                    carried_due = due + timedelta(days=carry_days)
                    slot = f"carry:{occurrence_id}"
                    carried_id = _occurrence_id(
                        str(occurrence["definitionId"]),
                        _iso(carried_scheduled),
                        slot,
                    )
                    occurrence["carriedForwardTo"] = carried_id
                    if carried_id not in occurrences:
                        occurrences[carried_id] = {
                            "id": carried_id,
                            "definitionId": occurrence["definitionId"],
                            "scheduledAt": _iso(carried_scheduled),
                            "dueAt": _iso(carried_due),
                            "assigneeIds": occurrence.get("assigneeIds", []),
                            "assignmentSlot": slot,
                            "status": "available",
                            "carriedForwardFrom": occurrence_id,
                            "updatedAt": timestamp,
                        }
                        activities.append(
                            _activity(
                                f"scheduler:created:{carried_id}",
                                timestamp,
                                "occurrence_created",
                                occurrenceId=carried_id,
                                definitionId=occurrence["definitionId"],
                                assigneeIds=occurrence.get("assigneeIds", []),
                                reason="Carried forward from missed chore",
                            )
                        )
                occurrences[occurrence_id] = occurrence
            data["occurrencesById"] = occurrences

            existing_outbox = {item.get("id") for item in data.get("outbox", [])}
            reminders: list[dict[str, Any]] = []

            def add_reminder(
                definition: Mapping[str, Any],
                occurrence: Mapping[str, Any],
                participant_id: str,
                event_type: str,
                event_key: str,
            ) -> None:
                participant = data["participantsById"].get(participant_id)
                preferences = participant.get("reminderPreferences") if isinstance(participant, Mapping) else None
                if not isinstance(participant, Mapping) or _participant_paused(participant, now) or _participant_paused(participant, _parse_iso(occurrence["scheduledAt"])) or (preferences or {}).get("enabled") is False:
                    return
                item = _reminder_outbox(definition, occurrence, participant, event_type, event_key, now)
                if item["id"] in existing_outbox:
                    return
                existing_outbox.add(item["id"])
                reminders.append(item)

            for occurrence in occurrences.values():
                definition = data["definitionsById"].get(occurrence.get("definitionId"), {})
                policy = definition.get("reminderPolicy") or {}
                if not policy.get("enabled") or definition.get("archivedAt"):
                    continue
                due = _parse_iso(occurrence.get("dueAt", timestamp))
                if occurrence.get("status") in {"available", "claimed"}:
                    for offset in dict.fromkeys(policy.get("beforeDueMinutes", [])):
                        if due - timedelta(minutes=int(offset)) <= now < due:
                            for participant_id in occurrence.get("assigneeIds", []):
                                add_reminder(definition, occurrence, participant_id, "reminder_before_due", f"before:{occurrence['id']}:{offset}")
                    if policy.get("atDue") and now >= due:
                        for participant_id in occurrence.get("assigneeIds", []):
                            add_reminder(definition, occurrence, participant_id, "reminder_due", f"due:{occurrence['id']}")
                    interval = policy.get("overdueEveryMinutes")
                    if isinstance(interval, int) and interval > 0 and now >= due + timedelta(minutes=interval):
                        elapsed = int((now - due).total_seconds() // (interval * 60))
                        slots = min(elapsed, int(policy.get("maxOverdueReminders", elapsed)))
                        for slot in range(1, slots + 1):
                            for participant_id in occurrence.get("assigneeIds", []):
                                add_reminder(definition, occurrence, participant_id, "reminder_overdue", f"overdue:{occurrence['id']}:{slot}")
                approval_delay = policy.get("approvalAfterMinutes")
                if occurrence.get("status") == "awaiting_approval" and isinstance(approval_delay, int) and occurrence.get("completedAt") and now >= _parse_iso(occurrence["completedAt"]) + timedelta(minutes=approval_delay):
                    for participant_id in (definition.get("approval") or {}).get("approverIds", []):
                        add_reminder(definition, occurrence, participant_id, "reminder_approval", f"approval:{occurrence['id']}")

            settled = not (data != self.data or activities or reminders)
            if not settled:
                if activities:
                    data["activity"] = (data.get("activity", []) + activities)[-MAX_ACTIVITY_ITEMS:]
                    data["outbox"] = (
                        data.get("outbox", [])
                        + [
                            _outbox(item)
                            for item in activities
                            if item["type"] != "points_adjusted"
                            and _outbox(item)["id"] not in existing_outbox
                        ]
                    )[-MAX_OUTBOX_ITEMS:]
                if reminders:
                    data["outbox"] = (data.get("outbox", []) + reminders)[-MAX_OUTBOX_ITEMS:]
                previous = dict(self._document or {})
                previous["data"] = json.loads(json.dumps(self.data))
                self._history.extend(item for item in activities if item["id"] not in {event.get("id") for event in self._history})
                next_document = {"contractVersion": CONTRACT_VERSION, "revision": self.revision + 1, "updatedAt": timestamp, "data": data}
                await self._save(next_document, previous)
            self._materialization_key = key
            self._last_scheduler_run_at = timestamp
            if settled:
                self._scheduler_checkpoint = (self.revision, now, _scheduler_deadline(self.data, now))
        await self._deliver_pending()

    async def _deliver_pending(self) -> None:
        async with self._lock:
            outbox = _without_stale_alerts(self.data)
            if len(outbox) != len(self.data.get("outbox", [])):
                previous = copy.deepcopy(self._document)
                next_document = copy.deepcopy(self._document)
                next_document["data"]["outbox"] = outbox
                next_document["revision"] += 1
                next_document["updatedAt"] = _iso(_now())
                await self._save(next_document, previous)
        pending = [item for item in self.data.get("outbox", []) if item.get("destination") in {"provider", "home_assistant"} and item.get("status") in {"pending", "failed"} and _parse_iso(item.get("nextAttemptAt", _iso(_now()))) <= _now()][:10]
        for item in pending:
            occurrence = self.data.get("occurrencesById", {}).get(item.get("occurrenceId"), {})
            definition = self.data.get("definitionsById", {}).get(occurrence.get("definitionId"), {})
            title = str(definition.get("title", "Navet chore"))
            if item.get("occurrenceUpdatedAt") and item.get("occurrenceUpdatedAt") != occurrence.get("updatedAt"):
                continue
            try:
                target = str(item.get("destinationTarget", "")).strip()
                if target.startswith("notify."):
                    target = target.removeprefix("notify.")
                if target and (
                    len(target) > 128
                    or any(character not in "abcdefghijklmnopqrstuvwxyz0123456789_" for character in target)
                ):
                    raise ChoreAuthorityError("Invalid Home Assistant notification target")
                if target:
                    payload = {"choreOccurrenceId": item.get("occurrenceId"), "choreDefinitionId": occurrence.get("definitionId"),
                        "choreOccurrenceUpdatedAt": item.get("occurrenceUpdatedAt"), "tag": f"navet_chore_{item['id']}"}
                    if target.startswith("mobile_app_"):
                        payload["actions"] = self.alert_actions(item)
                    await self.hass.services.async_call("notify", target, {"title": title, "message": title, "data": payload}, blocking=True)
                else:
                    await self.hass.services.async_call("persistent_notification", "create", {"title": title, "message": title, "notification_id": f"navet_chore_{item.get('id')}"}, blocking=True)
                await self.async_command({"commandId": f"delivery:{item['id']}:{item.get('attempts', 0) + 1}", "baseRevision": self.revision, "action": {"type": "outbox_delivery_update", "outboxId": item["id"], "status": "delivered"}})
            except Exception as err:  # noqa: BLE001
                self._last_delivery_error = str(err)
                try:
                    await self.async_command({"commandId": f"delivery:{item['id']}:{item.get('attempts', 0) + 1}", "baseRevision": self.revision, "action": {"type": "outbox_delivery_update", "outboxId": item["id"], "status": "failed", "error": str(err)}})
                except Exception:  # noqa: BLE001
                    continue

    async def async_info(self) -> dict[str, Any]:
        await self.async_initialize()
        return {
            "contractVersion": CONTRACT_VERSION,
            "schemaVersion": SCHEMA_VERSION,
            "authority": "home_assistant_panel",
            "backgroundScheduling": True,
            "backgroundNotifications": True,
            "projectionOwnedByAuthority": True,
            "actionServices": True,
            "lastSchedulerRunAt": self._last_scheduler_run_at,
            "pendingDeliveryCount": sum(
                1
                for item in self.data.get("outbox", [])
                if str(item.get("eventType", "")).startswith("reminder_")
                and item.get("destination") in {"provider", "home_assistant"}
                and item.get("status") in {"pending", "failed"}
            ),
            "lastDeliveryError": self._last_delivery_error,
        }

    async def async_handle_ws(self, message: Mapping[str, Any], user_id: str | None) -> Any:
        message_type = str(message.get("type"))
        if message_type == "navet/chores/info":
            return await self.async_info()
        if message_type == "navet/chores/workspace/get":
            await self.async_initialize()
            self._raise_if_recovery_required()
            if isinstance(message.get("revision"), int) and message["revision"] == self.revision:
                return {"notModified": True, "revision": self.revision}
            return self._public_document()
        if message_type == "navet/chores/workspace/subscribe":
            return self._public_document()
        if message_type == "navet/chores/command":
            return await self.async_command(message, user_id)
        if message_type == "navet/chores/definitions/get":
            await self.async_initialize()
            definitions = sorted(self.data["definitionsById"].values(), key=lambda item: str(item.get("title", "")).lower())
            return {"contractVersion": CONTRACT_VERSION, "revision": self.revision, "definitions": definitions}
        if message_type == "navet/chores/occurrences/get":
            await self.async_initialize()
            occurrences = list(self.data["occurrencesById"].values())
            if participant_id := message.get("participantId"):
                occurrences = [
                    item
                    for item in occurrences
                    if participant_id in item.get("assigneeIds", [])
                ]
            if definition_id := message.get("definitionId"):
                occurrences = [
                    item
                    for item in occurrences
                    if item.get("definitionId") == definition_id
                ]
            if message.get("from"):
                occurrences = [item for item in occurrences if _parse_iso(item["scheduledAt"]) >= _parse_iso(str(message["from"]))]
            if message.get("to"):
                occurrences = [item for item in occurrences if _parse_iso(item["scheduledAt"]) <= _parse_iso(str(message["to"]))]
            return {"contractVersion": CONTRACT_VERSION, "revision": self.revision, "occurrences": sorted(occurrences, key=lambda item: item.get("scheduledAt", ""))[:5000]}
        if message_type == "navet/chores/points/get":
            await self.async_initialize()
            self._raise_if_recovery_required()
            after, limit = message.get("after", 0), message.get("limit", 100)
            if isinstance(after, str) and after.isdecimal():
                after = int(after)
            if isinstance(limit, str) and limit.isdecimal():
                limit = int(limit)
            if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 500:
                raise ChoreAuthorityError("Chore event cursor is invalid")
            async with self._lock:
                document = self._document or {"data": _empty_data()}
                points = await self._point_page(document, after, limit)
                total = document.get("pointHistory", {}).get("count", 0) + len(self.data["experience"]["pointTransactions"])
                return {"contractVersion": 1, "revision": self.revision, "cursor": str(after + len(points)), "hasMore": after + len(points) < total, "points": points}
        if message_type == "navet/chores/history/get":
            return {"contractVersion": CONTRACT_VERSION, "events": list(self._history)}
        if message_type == "navet/chores/events/get":
            return _history_page({**self._history_metadata, "events": self._history}, message)
        if message_type == "navet/chores/backup/get":
            await self.async_initialize()
            self._raise_if_recovery_required()
            async with self._lock:
                return {"contract": "navet.chores", "version": 1, "exportedAt": _iso(_now()), "workspace": await self._full_point_data(), "events": copy.deepcopy(self._history)}
        if message_type == "navet/chores/restore":
            return await self.async_restore(message, user_id)
        if message_type == "navet/chores/reset":
            return await self.async_reset(message, user_id)
        if message_type == "navet/chores/recovery":
            return await self.async_recover(message, user_id)
        if message_type == "navet/chores/management/verify":
            return await self.async_verify_pin(str(message.get("pin", "")), user_id)
        if message_type == "navet/chores/management/pin":
            return await self.async_configure_pin(str(message.get("actorParticipantId", "")), str(message.get("pin", "")), str(message.get("managementSessionToken", "")) or None, user_id)
        if message_type == "navet/chores/management/pin/remove":
            return await self.async_remove_pin(str(message.get("actorParticipantId", "")), str(message.get("managementSessionToken", "")) or None, user_id)
        raise ChoreAuthorityError("Unsupported Navet chores command")

    async def async_service_action(
        self,
        service: str,
        service_data: Mapping[str, Any],
        context_id: str,
    ) -> dict[str, Any]:
        """Execute a registered ``navet.*`` action without a browser client."""
        await self.async_initialize()
        if service == "weekly_report":
            return self.weekly_report(str(service_data.get("format", "markdown")))
        if service == "reward_decision":
            action = {"type": "reward_decision", "requestId": str(service_data.get("request_id", "")),
                "actorParticipantId": str(service_data.get("manager_participant_id", "")),
                "decision": str(service_data.get("decision", "")),
                "reason": str(service_data.get("reason", "")) or None}
            identity = f"{service_data.get('request_id', '')}:{service_data.get('decision', '')}"
        elif service == "adjust_points":
            action = {"type": "experience_points_adjust",
                "actorParticipantId": str(service_data.get("manager_participant_id", "")),
                "participantId": str(service_data.get("participant_id", "")),
                "pointsDelta": int(service_data.get("points_delta", 0)),
                "reason": str(service_data.get("reason", "")) or None}
            identity = str(service_data.get("command_id", ""))
            if not identity:
                raise ChoreAuthorityError("Point adjustment needs a stable command ID")
        else:
            action = None
            identity = str(service_data.get("occurrence_id", ""))
        if action is not None:
            command_key = f"ha:adjust_points:{identity}" if service == "adjust_points" else f"ha:{context_id}:{service}:{identity}"
            return await self.async_command({
                "commandId": command_key,
                "baseRevision": self.revision,
                "action": action,
            }, trusted_service=True)
        occurrence_action: dict[str, Any] = {
            "type": service,
            "participantId": str(service_data.get("participant_id", "")),
        }
        if reason := service_data.get("reason"):
            occurrence_action["reason"] = reason
        if assignee_ids := service_data.get("assignee_ids"):
            occurrence_action["assigneeIds"] = list(assignee_ids)
        return await self.async_command(
            {
                "commandId": (
                    f"ha:{context_id}:{service}:"
                    f"{identity}"
                ),
                "baseRevision": self.revision,
                "action": {
                    "type": "occurrence_action",
                    "occurrenceId": str(service_data.get("occurrence_id", "")),
                    "expectedOccurrenceUpdatedAt": service_data.get("expected_occurrence_updated_at"),
                    "action": occurrence_action,
                },
            }
        )

    def weekly_report(self, format: str = "markdown") -> dict[str, Any]:
        """Render a bounded shareable report from durable events and current work."""
        if format not in {"markdown", "html"}:
            raise ChoreAuthorityError("Weekly report format must be markdown or html")
        today = _now().date()
        monday = today - timedelta(days=today.weekday())
        starts = datetime.combine(monday, datetime.min.time(), tzinfo=timezone.utc)
        ends = starts + timedelta(days=7)
        next_ends = ends + timedelta(days=7)
        events = [item for item in self._history
            if starts <= _parse_iso(item["timestamp"]) < ends]
        occurrences = list(self.data.get("occurrencesById", {}).values())
        counts = {
            "completed": sum(item.get("type") == "completed" for item in events),
            "missed": sum(item.get("type") == "missed" for item in events),
            "carried_forward": sum(bool(item.get("carriedForwardFrom")) and starts <= _parse_iso(item["scheduledAt"]) < ends for item in occurrences),
            "awaiting_approval": sum(item.get("status") == "awaiting_approval" for item in occurrences),
            "next_week": sum(ends <= _parse_iso(item["scheduledAt"]) < next_ends for item in occurrences),
        }
        title = f"Chores: {monday.isoformat()} to {(ends - timedelta(days=1)).date().isoformat()}"
        labels = {"completed": "Completed", "missed": "Missed", "carried_forward": "Carried forward",
            "awaiting_approval": "Awaiting approval", "next_week": "Next week"}
        if format == "markdown":
            content = "\n".join([f"# {title}", "", *(f"- {label}: {counts[key]}" for key, label in labels.items())])
        else:
            content = "\n".join([f"<h1>{html.escape(title)}</h1>", "<ul>",
                *(f"<li>{html.escape(label)}: {counts[key]}</li>" for key, label in labels.items()), "</ul>"])
        return {"format": format, "content": content, "week_start": monday.isoformat(), "counts": counts}


@callback
def register_chore_websocket_commands(hass: HomeAssistant) -> None:
    """Register the authenticated panel transport commands."""
    for command in (
        "navet/chores/info",
        "navet/chores/workspace/get",
        "navet/chores/workspace/subscribe",
        "navet/chores/command",
        "navet/chores/definitions/get",
        "navet/chores/occurrences/get",
        "navet/chores/events/get",
        "navet/chores/history/get",
        "navet/chores/points/get",
        "navet/chores/backup/get",
        "navet/chores/restore",
        "navet/chores/reset",
        "navet/chores/recovery",
        "navet/chores/management/pin",
        "navet/chores/management/pin/remove",
        "navet/chores/management/verify",
    ):
        schema = websocket_api.BASE_COMMAND_MESSAGE_SCHEMA.extend(
            {vol.Required("type"): command},
            extra=vol.ALLOW_EXTRA,
        )
        websocket_api.async_register_command(
            hass,
            command,
            websocket_chore_command,
            schema,
        )


@websocket_api.async_response
async def websocket_chore_command(hass: HomeAssistant, connection: websocket_api.ActiveConnection, message: dict[str, Any]) -> None:
    """Handle Navet chores commands from an authenticated native panel."""
    authority: ChoreAuthority | None = hass.data.get(DOMAIN, {}).get("chore_authority")
    if authority is None:
        connection.send_error(message["id"], "not_ready", "Navet chores are not ready")
        return
    try:
        if message.get("type") == "navet/chores/workspace/subscribe":
            def send_update(document: dict[str, Any]) -> None:
                connection.send_event(message["id"], document)

            connection.subscriptions[message["id"]] = authority.subscribe(send_update)
            connection.send_result(message["id"])
            send_update(authority._public_document())
            return
        result = await authority.async_handle_ws(message, connection.user.id if connection.user else None)
        connection.send_result(message["id"], result)
    except ChoreConflictError as err:
        connection.send_message(
            {
                "id": message["id"],
                "type": "result",
                "success": False,
                "error": {
                    "code": err.code,
                    "message": str(err),
                    "data": {"revision": authority.revision},
                },
            }
        )
    except ChoreStorageError as err:
        connection.send_message(
            {
                "id": message["id"],
                "type": "result",
                "success": False,
                "error": {
                    "code": err.code,
                    "message": str(err),
                    "data": {
                        "recovery": authority._recovery
                        or {
                            "backupAvailable": True,
                            "pinConfigured": authority._security is not None,
                            "reason": "storage_unavailable",
                        }
                    },
                },
            }
        )
    except ChoreAuthorityError as err:
        connection.send_error(message["id"], err.code, str(err))
    except Exception as err:  # noqa: BLE001
        connection.send_error(message["id"], "unknown_error", str(err))
