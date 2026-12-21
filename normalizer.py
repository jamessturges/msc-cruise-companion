"""Pure data normalizers converting raw MSC JSONWS responses into clean offline schemas."""

from __future__ import annotations

from datetime import datetime, timezone
import html
import re

from reservation import normalize_reservation

POI_CATEGORIES = [
    ("BRLN", "Bars & Lounges"),
    ("AUSW", "Spa & Wellness"),
    ("RECV", "Recreation & Activities"),
    ("POLS", "Pools & Sun Decks"),
    ("THEA", "Theatres & Shows"),
    ("SHPP", "Shopping"),
    ("PHOT", "Photography"),
    ("USES", "Useful Services"),
]

RESTAURANT_TYPES = [
    ("CL", "Complimentary Dining"),
    ("TH", "Specialty Dining"),
    ("FL", "MSC Yacht Club"),
    ("BTH", "Thematic Buffet"),
]

MILESTONE_LABELS = {
    "embarkation": "Embarkation",
    "all-on-board": "All On Board",
    "departure-port": "Ship Departure",
    "arrival-port": "Port Arrival",
    "disembarkation": "Disembarkation",
}

MSC_SHIP_CODES = {
    "armonia": "AR",
    "bellissima": "BL",
    "divina": "DI",
    "euribia": "ER",
    "fantasia": "FA",
    "grandiosa": "GR",
    "lirica": "LI",
    "magnifica": "MA",
    "meraviglia": "MR",
    "musica": "MU",
    "opera": "OP",
    "orchestra": "OR",
    "poesia": "PO",
    "preziosa": "PR",
    "seascape": "SC",
    "seashore": "SH",
    "seaside": "SE",
    "seaview": "SV",
    "sinfonia": "SI",
    "splendida": "SP",
    "virtuosa": "VI",
    "world america": "WA",
    "world asia": "WS",
    "world europa": "WE",
}

EMOTIONAL_COLORS = {
    "1": "#0e7490",  # Family & Kids
    "2": "#b45309",  # Gourmet
    "3": "#0f766e",  # Wellbeing
    "4": "#4338ca",  # Discovery
    "5": "#15803d",  # Active
    "6": "#c2410c",  # Entertainment
    "7": "#9f1239",  # Music
    "8": "#7c3aed",  # Promotions
}


def resolve_ship_code(ship_name: str = "", explicit_code: str = "", cruise_id: str = "") -> str:
    code = str(explicit_code or "").strip().upper()
    if re.fullmatch(r"[A-Z]{2}", code):
        return code
    cid = str(cruise_id or "").strip().upper()
    m = re.match(r"^([A-Z]{2})\d{8}", cid)
    if m:
        return m.group(1)
    low = str(ship_name or "").lower()
    for name, scode in MSC_SHIP_CODES.items():
        if name in low:
            return scode
    return ""


def decode_html(text: str | None) -> str:
    if not text:
        return ""
    s = str(text)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.IGNORECASE)
    s = re.sub(r"</p>", "\n", s, flags=re.IGNORECASE)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    s = s.replace("\xa0", " ")
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def resolve_img(url: str | None, image_base: str) -> str | None:
    if not url:
        return None
    if re.match(r"^https?://", url, flags=re.IGNORECASE):
        return url
    if url.startswith("/"):
        return f"{image_base}{url}"
    return f"{image_base}/{url}"


def first_image(media_list, image_base: str) -> str | None:
    if not isinstance(media_list, list) or not media_list:
        return None
    for item in media_list:
        if isinstance(item, dict) and item.get("resourceURL"):
            return resolve_img(item["resourceURL"], image_base)
    return None


def fmt_day_iso(ts: str | None) -> str:
    if not ts or len(ts) < 8:
        return ""
    return f"{ts[0:4]}-{ts[4:6]}-{ts[6:8]}"


def fmt_hhmm(ts: str | None) -> str:
    if not ts or len(ts) < 12:
        return ""
    return f"{ts[8:10]}:{ts[10:12]}"


def normalize_ranges(ranges) -> list[dict]:
    if not isinstance(ranges, list):
        return []
    out = []
    for r in ranges:
        if isinstance(r, dict) and (r.get("start") or r.get("end")):
            out.append(
                {
                    "start": r.get("start"),
                    "end": r.get("end"),
                    "startTime": fmt_hhmm(r.get("start")),
                    "endTime": fmt_hhmm(r.get("end")),
                    "openNow": bool(r.get("opennow")),
                }
            )
    return out


def normalize_ports(itin: dict, img_base: str) -> list[dict]:
    ports = []
    for p in itin.get("ports") or []:
        day_key = (p.get("date") or "")[:8]
        ports.append(
            {
                "cruiseDay": int(p["cruiseDay"]) if str(p.get("cruiseDay", "")).isdigit() else None,
                "dayKey": day_key,
                "dateIso": fmt_day_iso(p.get("date")),
                "portCode": p.get("portCode") or p.get("code") or "",
                "name": p.get("name") or "",
                "country": p.get("countryDescription") or "",
                "isSeaDay": bool(p.get("seaday")),
                "atAnchor": bool(p.get("atAnchor")),
                "arrivalTime": p.get("arrivalTime"),
                "arrivalHHMM": fmt_hhmm(p.get("arrivalTime")),
                "departureTime": p.get("departureTime"),
                "departureHHMM": fmt_hhmm(p.get("departureTime")),
                "aboardTime": p.get("aboardTime"),
                "aboardHHMM": fmt_hhmm(p.get("aboardTime")),
                "terminalName": p.get("terminalName") or "",
                "localCurrency": p.get("localCurrency") or "",
                "localTimeZone": p.get("localTimeZone") or "",
                "timeToCenter": p.get("timeToReachTheCityCenter") or "",
                "description": decode_html(p.get("description")),
                "image": first_image(p.get("thumbnail") or p.get("mediaGallery"), img_base),
            }
        )
    return ports


def normalize_milestones(pa: dict, port_by_day: dict[str, dict]) -> list[dict]:
    milestones = []
    for block in pa.get("personalAgenda") or []:
        day_key = (block.get("day") or "")[:8]
        pinfo = port_by_day.get(day_key)
        for item in block.get("items") or []:
            tkey = item.get("title-key") or item.get("titleKey") or ""
            label = MILESTONE_LABELS.get(tkey) or item.get("title") or tkey or "Ship Event"
            port_suffix = (
                f" — {pinfo['name']}" if pinfo and pinfo.get("name") and not pinfo.get("isSeaDay") else ""
            )
            milestones.append(
                {
                    "id": item.get("id") or f"{day_key}_{tkey}",
                    "dayKey": day_key,
                    "dateIso": fmt_day_iso(item.get("startTime") or block.get("day")),
                    "startTime": item.get("startTime") or "",
                    "timeHHMM": fmt_hhmm(item.get("startTime")),
                    "titleKey": tkey,
                    "title": f"{label}{port_suffix}",
                    "portCode": item.get("portCode") or (pinfo["portCode"] if pinfo else ""),
                    "locked": bool(item.get("locked")),
                    "location": (pinfo["terminalName"] or pinfo["name"]) if pinfo else "",
                }
            )
    return milestones


def normalize_daily_program(
    dp: dict,
    dc: dict,
    ports: list[dict],
    img_base: str,
) -> tuple[list[dict], list[dict], list[dict]]:
    emo_map = {}
    for c in (dc.get("emotionals") or []) + (dp.get("emotionalCategories") or []):
        cid = str(c.get("id", ""))
        if cid:
            emo_map[cid] = {
                "id": cid,
                "name": c.get("name") or f"Category {cid}",
                "color": EMOTIONAL_COLORS.get(cid, "#1d4ed8"),
            }

    func_map = {}
    for c in (dc.get("functionals") or []) + (dp.get("functionalCategories") or []):
        cid = str(c.get("id", ""))
        if cid:
            func_map[cid] = {
                "id": cid,
                "name": c.get("name") or cid,
                "color": c.get("color") or "#334155",
            }

    days_map = {}
    for p in ports:
        days_map[p["dayKey"]] = {
            "dayKey": p["dayKey"],
            "dateIso": p["dateIso"],
            "cruiseDay": p["cruiseDay"],
            "portName": p["name"],
            "portCode": p["portCode"],
            "isSeaDay": p["isSeaDay"],
            "dayTheme": "",
            "arrivalHHMM": p["arrivalHHMM"],
            "departureHHMM": p["departureHHMM"],
            "aboardHHMM": p["aboardHHMM"],
            "activityCount": 0,
        }

    activities = []
    seen_cats = {}

    for d in dp.get("dailies") or []:
        day_key = (d.get("day") or "")[:8]
        date_iso = fmt_day_iso(d.get("day"))
        day_theme = d.get("dayTheme") or ""
        if day_key not in days_map:
            days_map[day_key] = {
                "dayKey": day_key,
                "dateIso": date_iso,
                "cruiseDay": None,
                "portName": "",
                "portCode": "",
                "isSeaDay": False,
                "dayTheme": day_theme,
                "arrivalHHMM": "",
                "departureHHMM": "",
                "aboardHHMM": "",
                "activityCount": 0,
            }
        day_meta = days_map[day_key]
        if day_theme:
            day_meta["dayTheme"] = day_theme
        items = d.get("items") or []
        day_meta["activityCount"] = len(items)

        for it in items:
            emo_id = str(it["emotionalCategory"]) if it.get("emotionalCategory") else None
            func_id = str(it["functionalCategory"]) if it.get("functionalCategory") else None
            cat_obj = (
                emo_map.get(emo_id)
                or func_map.get(func_id)
                or {"id": "general", "name": "MSC Info", "color": "#334155"}
            )
            seen_cats[cat_obj["id"]] = cat_obj
            st = it.get("startTime") or ""
            et = it.get("endTime") or ""
            loc = it.get("location") if isinstance(it.get("location"), dict) else {}
            activities.append(
                {
                    "id": it.get("id") or f"{day_key}_{st}_{it.get('title', '')}",
                    "dayKey": day_key,
                    "dateIso": date_iso,
                    "dayTheme": day_theme,
                    "title": decode_html(it.get("title") or "Untitled Activity"),
                    "description": decode_html(it.get("description")),
                    "startTime": st,
                    "endTime": et,
                    "startHHMM": fmt_hhmm(st),
                    "endHHMM": fmt_hhmm(et),
                    "venue": decode_html(loc.get("description")),
                    "deck": str(loc["deck"]) if loc.get("deck") is not None else "",
                    "categoryId": cat_obj["id"],
                    "categoryName": cat_obj["name"],
                    "categoryColor": cat_obj["color"],
                    "functionalCategory": func_id or "",
                    "highlighted": bool(it.get("highlighted")),
                    "specialOffer": bool(it.get("specialOffer")),
                    "addedToPersonalAgenda": bool(it.get("addedToPersonalAgenda")),
                    "image": first_image(it.get("mediaGallery"), img_base),
                }
            )

    activities.sort(key=lambda a: (a["startTime"], a["title"].lower()))
    days = sorted(days_map.values(), key=lambda x: x["dayKey"])
    categories = sorted(seen_cats.values(), key=lambda c: c["name"].lower())
    return days, activities, categories


def _poi_hours_index(results: dict) -> tuple[dict[str, dict], dict[str, dict]]:
    by_name: dict[str, dict] = {}
    by_map: dict[str, dict] = {}
    poi_sum = results.get("poiSummary", {}).get("data")
    if isinstance(poi_sum, dict) and isinstance(poi_sum.get("locations"), list):
        for loc in poi_sum["locations"]:
            ranges = normalize_ranges(loc.get("openingTime") or loc.get("openingTimes"))
            info = {"openingHours": ranges, "closedToday": bool(loc.get("closedToday"))}
            if loc.get("mapId"):
                by_map[str(loc["mapId"])] = info
            nm = loc.get("desc") or loc.get("description")
            if nm:
                by_name[nm.lower()] = info
    return by_name, by_map


def normalize_venues(results: dict, img_base: str) -> list[dict]:
    poi_hours_by_name, poi_hours_by_map = _poi_hours_index(results)
    venues: list[dict] = []
    venue_seen: set[str] = set()

    def add_venue(v: dict):
        name = (v.get("name") or "").strip()
        if not name:
            return
        dk = f"{name.lower()}|{v.get('deck', '')}|{v.get('category', '')}"
        if dk in venue_seen:
            return
        venue_seen.add(dk)
        if not v.get("openingHours"):
            extra = poi_hours_by_map.get(v.get("mapId", "")) or poi_hours_by_name.get(name.lower())
            if extra and extra["openingHours"]:
                v["openingHours"] = extra["openingHours"]
                v["closedToday"] = extra["closedToday"]
        venues.append(v)

    # 1. Casino
    cas = results.get("casino", {}).get("data")
    if results.get("casino", {}).get("ok") and isinstance(cas, dict):
        loc = cas.get("location") or {}
        sub_sched = [
            {"label": t.get("name") or "Schedule", "ranges": normalize_ranges(t.get("ranges"))}
            for t in cas.get("times") or []
        ]
        add_venue(
            {
                "id": f"casino_{loc.get('id', 'main')}",
                "name": decode_html(cas.get("name") or loc.get("description") or "Casino"),
                "category": "Casino",
                "categoryCode": "CASINO",
                "deck": str(loc["deck"]) if loc.get("deck") is not None else "",
                "mapId": str(loc["mapId"]) if loc.get("mapId") is not None else "",
                "description": decode_html(cas.get("description")),
                "openingHours": normalize_ranges(loc.get("openingTime")),
                "subSchedules": sub_sched,
                "closedToday": bool(loc.get("closedToday")),
                "image": first_image(cas.get("mediaGallery"), img_base),
                "menus": [],
                "games": [
                    decode_html(g.get("name") or g.get("title"))
                    for g in cas.get("tog") or []
                    if isinstance(g, dict) and (g.get("name") or g.get("title"))
                ],
            }
        )

    # 2. Restaurants
    for code, label in RESTAURANT_TYPES:
        rdata = results.get(f"rest_{code}", {}).get("data") or {}
        for r in rdata.get("restaurants") or []:
            loc = r.get("location") or {}
            menus = [
                {
                    "title": m.get("title") or "Menu",
                    "pages": [
                        resolve_img(mg.get("resourceURL"), img_base)
                        for mg in m.get("mediaGallery") or []
                        if isinstance(mg, dict) and mg.get("resourceURL")
                    ],
                }
                for m in r.get("menu") or []
            ]
            add_venue(
                {
                    "id": f"rest_{code}_{r.get('restaurantId') or r.get('name')}",
                    "name": decode_html(r.get("name")),
                    "category": label,
                    "categoryCode": f"RST_{code}",
                    "deck": str(loc["deck"]) if loc.get("deck") is not None else "",
                    "mapId": str(loc["mapId"]) if loc.get("mapId") is not None else "",
                    "description": decode_html(r.get("description") or r.get("shortDescription")),
                    "openingHours": normalize_ranges(loc.get("openingTime") or r.get("openingTime")),
                    "subSchedules": [],
                    "closedToday": bool(loc.get("closedToday")),
                    "image": first_image(r.get("thumbnail") or r.get("mediaGallery"), img_base),
                    "menus": menus,
                }
            )

    # 3. Kids Club Venues
    kcv = results.get("kidsClubVenues", {}).get("data") or {}
    for c in kcv.get("cards") or []:
        loc = c.get("location") or {}
        add_venue(
            {
                "id": f"kids_{c.get('id') or loc.get('description')}",
                "name": decode_html(loc.get("description")),
                "category": "Family & Kids",
                "categoryCode": "KIDS",
                "deck": str(loc["deck"]) if loc.get("deck") is not None else "",
                "mapId": str(loc["mapId"]) if loc.get("mapId") is not None else "",
                "description": decode_html(c.get("description")),
                "openingHours": normalize_ranges(loc.get("openingTime")),
                "subSchedules": [],
                "closedToday": bool(loc.get("closedToday")),
                "image": first_image(c.get("thumbnail") or c.get("mediaGallery"), img_base),
                "menus": [],
            }
        )

    # 4. POI categories
    for code, label in POI_CATEGORIES:
        pdata = results.get(f"poi_{code}", {}).get("data") or {}
        for c in pdata.get("cards") or []:
            loc = c.get("location") or {}
            add_venue(
                {
                    "id": f"poi_{code}_{c.get('id') or loc.get('description')}",
                    "name": decode_html(loc.get("description")),
                    "category": label,
                    "categoryCode": code,
                    "deck": str(loc["deck"]) if loc.get("deck") is not None else "",
                    "mapId": str(loc["mapId"]) if loc.get("mapId") is not None else "",
                    "description": decode_html(c.get("description")),
                    "openingHours": normalize_ranges(loc.get("openingTime")),
                    "subSchedules": [],
                    "closedToday": bool(loc.get("closedToday")),
                    "image": first_image(c.get("thumbnail") or c.get("mediaGallery"), img_base),
                    "menus": [],
                }
            )

    venues.sort(key=lambda v: v["name"].lower())
    return venues


def normalize_theaters(results: dict, img_base: str) -> list[dict]:
    theaters = []
    for t in (results.get("theaters", {}).get("data") or {}).get("theaters") or []:
        loc = t.get("location") or {}
        theaters.append(
            {
                "id": t.get("id") or "",
                "name": decode_html(loc.get("description") or "Theatre"),
                "deck": str(loc["deck"]) if loc.get("deck") is not None else "",
                "image": first_image(t.get("thumbnail") or t.get("mediaGallery"), img_base),
                "events": [
                    {
                        "id": ev.get("id") or ev.get("name"),
                        "name": decode_html(ev.get("name")),
                        "description": decode_html(ev.get("description") or ev.get("shortDescription")),
                        "durationMin": ev.get("durationMin"),
                        "bookingType": ev.get("bookingType") or "",
                        "noReservationNeeded": bool(ev.get("noReservationNeeded")),
                        "image": first_image(ev.get("thumbnail") or ev.get("mediaGallery"), img_base),
                        "dates": ev.get("dates") or [],
                    }
                    for ev in t.get("events") or []
                ],
            }
        )
    return theaters


def normalize_excursions(results: dict, img_base: str) -> list[dict]:
    return [
        {
            "id": ex.get("id") or ex.get("no"),
            "code": ex.get("no") or "",
            "name": decode_html(ex.get("name")),
            "description": decode_html(ex.get("description")),
            "portCode": ex.get("portCode") or "",
            "durationMin": int(ex["duration"]) if str(ex.get("duration", "")).isdigit() else None,
            "departureDates": ex.get("departureDates") or [],
            "image": first_image(ex.get("thumbnail") or ex.get("mediaGallery"), img_base),
        }
        for ex in (results.get("excursions", {}).get("data") or {}).get("excursions") or []
    ]


def normalize_family_highlights(results: dict, img_base: str) -> list[dict]:
    return [
        {
            "title": decode_html(it.get("title") or it.get("name")),
            "description": decode_html(it.get("description")),
            "image": first_image(it.get("thumbnail") or it.get("mediaGallery"), img_base),
        }
        for it in (results.get("familyActivity", {}).get("data") or {}).get("items") or []
    ]


def normalize_cruise_summary(
    itin: dict,
    cd: dict,
    mc: dict,
    days: list[dict],
    img_base: str,
) -> dict:
    cruise_info = cd.get("cruiseInfo") or {}
    ship_name = itin.get("shipName") or cruise_info.get("shipName") or "MSC Cruise"
    ship_code = resolve_ship_code(
        ship_name=ship_name,
        explicit_code=itin.get("shipCode") or cruise_info.get("shipCode") or mc.get("shipCode") or "",
        cruise_id=mc.get("cruiseId") or cruise_info.get("cruiseId") or "",
    )
    emb = cruise_info.get("embarkationInfo") or {}
    disemb = cruise_info.get("disembarkationInfo") or {}
    return {
        "shipName": ship_name,
        "shipCode": ship_code,
        "departureDate": fmt_day_iso(itin.get("departureDate") or emb.get("date") or emb.get("embarkationDate")),
        "arrivalDate": fmt_day_iso(itin.get("arrivalDate") or disemb.get("date") or disemb.get("disembarkationDate")),
        "durationNights": itin.get("durationNight") or cruise_info.get("durationNight") or max(0, len(days) - 1),
        "durationDays": itin.get("durationDay") or len(days),
        "departurePort": (itin.get("departureFrom") or {}).get("name")
        or emb.get("portName")
        or emb.get("embarkationPortName")
        or "",
        "departureCountry": (itin.get("departureFrom") or {}).get("country") or "",
        "arrivalPort": (itin.get("arrivalFrom") or {}).get("name")
        or disemb.get("portName")
        or disemb.get("disembarkationPortName")
        or "",
        "captain": (cd.get("captain") or {}).get("name") or (mc.get("captain") or {}).get("name") or "",
        "captainImage": first_image(
            (cd.get("captain") or {}).get("thumbnail") or (mc.get("captain") or {}).get("thumbnail"),
            img_base,
        ),
        "deckMapPdf": (
            f"https://service.msccruises.com/images/shipmap/pdfs/{ship_code.lower()}_en-us.pdf"
            if ship_code
            else None
        ),
        "itineraryMapImage": first_image(itin.get("map"), img_base),
        "experience": cd.get("experienceDescription") or mc.get("experienceDescription") or "",
        "amenities": [
            {
                "name": decode_html(a.get("name")),
                "description": decode_html(a.get("description")),
            }
            for a in mc.get("amenities") or []
        ],
    }


def normalize_all(results: dict, session: dict, env: dict) -> dict:
    img_base = env["imageBase"]
    dp = results.get("dailyProgram", {}).get("data") or {}
    dc = (results.get("dailyCategories", {}).get("data") or {}).get("categories") or {}
    itin = results.get("itinerary", {}).get("data") or {}
    pa = results.get("personalAgenda", {}).get("data") or {}
    cd = results.get("cruiseData", {}).get("data") or {}
    mc = results.get("myCruise", {}).get("data") or {}

    ports = normalize_ports(itin, img_base)
    port_by_day = {p["dayKey"]: p for p in ports if p["dayKey"]}
    milestones = normalize_milestones(pa, port_by_day)
    days, activities, categories = normalize_daily_program(dp, dc, ports, img_base)
    venues = normalize_venues(results, img_base)
    theaters = normalize_theaters(results, img_base)
    excursions = normalize_excursions(results, img_base)
    family_highlights = normalize_family_highlights(results, img_base)
    cruise = normalize_cruise_summary(itin, cd, mc, days, img_base)

    endpoint_status = {
        k: {
            "ok": bool(v.get("ok")),
            "status": v.get("status", 0),
            "error": None if v.get("ok") else v.get("error", "unavailable"),
        }
        for k, v in results.items()
    }

    synced_at = datetime.now(timezone.utc).isoformat()
    return {
        "schemaVersion": 1,
        "syncedAt": synced_at,
        "reservation": normalize_reservation(results, synced_at),
        "mode": session["mode"],
        "environmentName": env["name"],
        "cruise": cruise,
        "stats": {
            "daysCount": len(days),
            "activitiesCount": len(activities),
            "venuesCount": len(venues),
            "venuesWithHoursCount": sum(
                1 for v in venues if v.get("openingHours") or v.get("subSchedules")
            ),
            "portsCount": sum(1 for p in ports if not p.get("isSeaDay")),
            "excursionsCount": len(excursions),
            "theaterShowsCount": sum(len(t["events"]) for t in theaters),
        },
        "categories": categories,
        "days": days,
        "activities": activities,
        "milestones": milestones,
        "ports": ports,
        "venues": venues,
        "theaters": theaters,
        "excursions": excursions,
        "familyHighlights": family_highlights,
        "endpointStatus": endpoint_status,
    }
