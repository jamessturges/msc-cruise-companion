"""Allowlisted reservation details from already-fetched cruise responses."""

from datetime import datetime
import re


FIELDS = ("assignedCheckInTime", "availableEarlierCheckInSlots", "cabinNumber", "cabinCategory")
UNASSIGNED = {"gty", "guarantee", "guaranteed", "unassigned", "tba", "to be assigned"}
GUARANTEE_CODE_RE = re.compile(r"^[Gg]0+$")
TIME_FORMATS = (
    (r"\d{4}", "%H%M"),
    (r"\d{2}:\d{2}", "%H:%M"),
    (r"\d{2}:\d{2}:\d{2}", "%H:%M:%S"),
    (r"\d{12}", "%Y%m%d%H%M"),
    (r"\d{14}", "%Y%m%d%H%M%S"),
    (r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", "%Y-%m-%dT%H:%M"),
    (r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", "%Y-%m-%dT%H:%M:%S"),
)


def time_value(value):
    """Accept only unambiguous times, preserving the original MSC representation."""
    if isinstance(value, str):
        for pattern, fmt in TIME_FORMATS:
            if re.fullmatch(pattern, value):
                try:
                    return datetime.strptime(value, fmt)
                except ValueError:
                    return None
    return None


def display_time(value):
    """Normalize 4-digit MSC HHMM slot times to HH:MM; preserve other valid formats."""
    if isinstance(value, str) and re.fullmatch(r"\d{4}", value) and time_value(value) is not None:
        return f"{value[:2]}:{value[2:]}"
    return value


def reservation_sources(results):
    """Only inspect explicit fields in the existing cruise/embarkation/cabin/slot payloads."""
    for endpoint in ("embarkationInfo", "cruiseData", "myCruise", "myCabin", "wciSlot"):
        response = results.get(endpoint, {})
        data = response.get("data")
        if not response.get("ok") or not isinstance(data, dict):
            continue
        yield endpoint, data
        for key in ("cruiseInfo", "embarkationInfo", "cabinLocation", "assignedSlot"):
            nested = data.get(key)
            if isinstance(nested, dict):
                yield f"{endpoint}.{key}", nested
                if key == "cruiseInfo" and isinstance(nested.get("embarkationInfo"), dict):
                    yield f"{endpoint}.{key}.embarkationInfo", nested["embarkationInfo"]


def field(status="not_exposed", value=None, source=None):
    return {"status": status, "value": value, "source": source}


def resolve(candidates):
    """Conflicting explicit values cannot establish a reservation fact."""
    if not candidates:
        return field()
    status, value, _ = candidates[0]
    if any((s, v) != (status, value) for s, v, _ in candidates):
        return field()
    return field(status, value, [source for _, _, source in candidates])


def cabin_number(data):
    value = data.get("cabinNumber")
    if value is None:
        value = data.get("cabin")
    status = data.get("cabinStatus")
    if type(value) is int and value > 0:
        value = str(value)
    if isinstance(value, str):
        value = value.strip()
        if value.lower() in UNASSIGNED or GUARANTEE_CODE_RE.fullmatch(value):
            return "guarantee_unassigned", None
        number = re.fullmatch(r"[A-Za-z]?(\d{1,6})[A-Za-z]?", value)
        if number and int(number[1]) > 0:
            if isinstance(status, str) and status.strip().lower() in UNASSIGNED:
                return None
            return "assigned", value
    if isinstance(status, str) and status.strip().lower() in UNASSIGNED:
        return "guarantee_unassigned", None
    return None


def assigned_time(data):
    for key in ("assignedCheckInTime", "timeSlotStart"):
        raw = data.get(key)
        if time_value(raw) is not None:
            return display_time(raw)
    return None


def _extract_slot_times(slots):
    out = []
    for item in slots:
        if isinstance(item, str):
            raw = item
        elif isinstance(item, dict) and isinstance(item.get("timeSlotStart"), str):
            raw = item["timeSlotStart"]
        else:
            return None
        if time_value(raw) is None:
            return None
        out.append(display_time(raw))
    return out


def earlier_slots(data, assigned):
    if "availableEarlierCheckInSlots" in data:
        explicit = True
        slots = data.get("availableEarlierCheckInSlots")
    elif "availableCheckInSlots" in data:
        explicit = False
        slots = data.get("availableCheckInSlots")
    elif "availableSlots" in data:
        explicit = False
        slots = data.get("availableSlots")
    else:
        return None

    if not isinstance(slots, list):
        return None
    if not slots:
        return "no_alternatives", []
    normalized = _extract_slot_times(slots)
    if normalized is None:
        return None
    parsed = [time_value(slot) for slot in normalized]
    assigned_time_val = time_value(assigned)
    if assigned_time_val is None and not explicit:
        return None
    if assigned_time_val is not None:
        # Time-only values and dated values cannot be compared across formats.
        if any((value.year == 1900) != (assigned_time_val.year == 1900) for value in parsed):
            return None
        if explicit and any(value >= assigned_time_val for value in parsed):
            return None
        normalized = [slot for slot, value in zip(normalized, parsed) if value < assigned_time_val]
    normalized = sorted(set(normalized), key=time_value)
    return ("available", normalized) if normalized else ("no_alternatives", [])


def normalize_reservation(results, fetched_at):
    """Read only semantically explicit values, without traversing passenger data."""
    sources = list(reservation_sources(results))
    times, cabins, categories, alternatives = [], [], [], []
    for source, data in sources:
        assigned_val = assigned_time(data)
        if assigned_val is not None:
            times.append(("assigned", assigned_val, source))
        cabin = cabin_number(data)
        if cabin is not None:
            cabins.append((*cabin, source))
        category = data.get("cabinCategory")
        if category is None:
            category = data.get("categoryCode")
        if isinstance(category, str) and category.strip():
            categories.append(("available", category.strip(), source))

    assigned = resolve(times)
    for source, data in sources:
        slots = earlier_slots(data, assigned["value"])
        if slots is not None:
            alternatives.append((*slots, source))
    return {
        "assignedCheckInTime": assigned,
        "availableEarlierCheckInSlots": resolve(alternatives),
        "cabinNumber": resolve(cabins),
        "cabinCategory": resolve(categories),
        "source": "cache",
        "fetchedAt": fetched_at,
    }


def cached_reservation(cache):
    """Legacy caches discarded raw responses; never infer values from milestones."""
    saved = cache.get("reservation") or {}
    details = {}
    for name in FIELDS:
        entry = saved.get(name, {})
        details[name] = field(entry.get("status", "not_exposed"), entry.get("value"), entry.get("source"))
    return {
        **details,
        "source": "cache" if cache else None,
        "fetchedAt": cache.get("syncedAt"),
    }
