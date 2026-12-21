#!/usr/bin/env python3
"""Headless, agent-friendly read-only CLI for MSC Cruise Companion."""

from __future__ import annotations

import argparse
from getpass import getpass
import json
import os
from pathlib import Path
import sys
import warnings

from msc_client import MSCClient
from reservation import FIELDS, cached_reservation

def _default_root_dir() -> Path:
    env_dir = os.environ.get("MSC_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    here = Path(__file__).resolve().parent
    if (here / ".secrets").exists() or (here / "data").exists() or (here / "pyproject.toml").exists():
        return here
    return Path.home() / ".config" / "msc-cruise-companion"


ROOT_DIR = _default_root_dir()


def load_data(client: MSCClient, refresh: bool = False) -> dict:
    if refresh:
        return client.sync_all()
    data = client.load_cache()
    if not data:
        print("No cached cruise data found. Run: python3 msc.py sync", file=sys.stderr)
        sys.exit(1)
    return data


def resolve_day_key(data: dict, day_arg: str | None) -> str | None:
    if not day_arg or day_arg.lower() == "all":
        return None
    raw = day_arg.strip()
    digits = raw.replace("-", "")
    if len(digits) == 8 and digits.isdigit():
        return digits
    if raw.isdigit():
        num = int(raw)
        for d in data.get("days") or []:
            if d.get("cruiseDay") == num:
                return d["dayKey"]
    # Match port name or theme substring
    low = raw.lower()
    for d in data.get("days") or []:
        if low in (d.get("portName") or "").lower():
            return d["dayKey"]
    return digits


def filter_activities(data: dict, args) -> list[dict]:
    acts = data.get("activities") or []
    day_key = resolve_day_key(data, getattr(args, "day", None))
    cat_q = (getattr(args, "category", None) or "").strip().lower()
    deck_q = (getattr(args, "deck", None) or "").strip().lower()
    venue_q = (getattr(args, "venue", None) or "").strip().lower()
    search_q = (getattr(args, "search", None) or "").strip().lower()
    offers_only = bool(getattr(args, "offers", False))

    out = []
    for a in acts:
        if day_key and a.get("dayKey") != day_key:
            continue
        if cat_q and cat_q != "all":
            if cat_q != (a.get("categoryId") or "").lower() and cat_q not in (a.get("categoryName") or "").lower():
                continue
        if deck_q and deck_q != "all" and (a.get("deck") or "").lower() != deck_q:
            continue
        if venue_q and venue_q not in (a.get("venue") or "").lower():
            continue
        if offers_only and not (a.get("specialOffer") or a.get("highlighted")):
            continue
        if search_q:
            hay = " ".join(
                [
                    a.get("title") or "",
                    a.get("description") or "",
                    a.get("venue") or "",
                    f"deck {a.get('deck') or ''}",
                    a.get("categoryName") or "",
                    a.get("dayTheme") or "",
                ]
            ).lower()
            if search_q not in hay:
                continue
        out.append(a)
    return out


def _read_credentials_stdin_json() -> dict:
    raw = sys.stdin.read().strip()
    if not raw:
        raise ValueError("Empty JSON input on stdin.")
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise ValueError("Invalid JSON input on stdin.") from exc
    if not isinstance(parsed, dict):
        raise ValueError("Expected a JSON object with bookingNumber, firstName, and lastName.")
    return {
        "bookingNumber": str(parsed.get("bookingNumber") or "").strip(),
        "firstName": str(parsed.get("firstName") or "").strip(),
        "lastName": str(parsed.get("lastName") or "").strip(),
        "dateOfBirth": str(parsed.get("dateOfBirth") or "").strip(),
        "cruiseId": str(parsed.get("cruiseId") or "").strip(),
    }


def _read_credentials_env() -> dict:
    return {
        "bookingNumber": os.environ.get("MSC_BOOKING_NUMBER", "").strip(),
        "firstName": os.environ.get("MSC_FIRST_NAME", "").strip(),
        "lastName": os.environ.get("MSC_LAST_NAME", "").strip(),
        "dateOfBirth": os.environ.get("MSC_DATE_OF_BIRTH", "").strip(),
        "cruiseId": os.environ.get("MSC_CRUISE_ID", "").strip(),
    }


def _prompt_credentials_tty() -> dict:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        booking = getpass("Booking number (hidden): ").strip()
        first = getpass("First name (hidden): ").strip()
        last = getpass("Last name (hidden): ").strip()
        dob = getpass("Date of birth YYYY-MM-DD (hidden, optional; Enter to skip): ").strip()
        cruise_id = getpass("Cruise ID (hidden, optional; Enter to skip): ").strip()
    return {
        "bookingNumber": booking,
        "firstName": first,
        "lastName": last,
        "dateOfBirth": dob,
        "cruiseId": cruise_id,
    }


def cmd_login(client: MSCClient, args):
    if args.stored:
        settings = client.login_with_stored_credentials(mode=args.mode)
    else:
        if args.stdin_json:
            creds = _read_credentials_stdin_json()
        elif args.env:
            creds = _read_credentials_env()
        elif sys.stdin.isatty():
            creds = _prompt_credentials_tty()
        else:
            env_creds = _read_credentials_env()
            if env_creds["bookingNumber"] and env_creds["firstName"] and env_creds["lastName"]:
                creds = env_creds
            else:
                raise ValueError(
                    "No interactive terminal detected. Use --stdin-json, --env, or --stored."
                )

        settings = client.login_with_booking(
            booking_number=creds["bookingNumber"],
            first_name=creds["firstName"],
            last_name=creds["lastName"],
            date_of_birth=creds.get("dateOfBirth") or "",
            cruise_id=creds.get("cruiseId") or "",
            mode=args.mode,
            save_credentials=not args.no_save_credentials,
        )

    if args.json:
        print(json.dumps({"ok": True, "settings": settings}, indent=2, ensure_ascii=False))
        return
    print(
        f"Authenticated [{settings['mode']}]: token stored ({settings['userTokenLength']} chars), "
        f"refresh token={settings['hasRefreshToken']}, "
        f"auto-renewal credentials saved={settings['hasBookingCredentials']}."
    )


def cmd_sync(client: MSCClient, args):
    if args.mode:
        client.save_session({"mode": args.mode})
    data = client.sync_all(allow_system_login=not args.no_system_login)
    if args.json:
        print(json.dumps({"ok": True, "syncedAt": data["syncedAt"], "mode": data["mode"], "cruise": data["cruise"], "stats": data["stats"]}, indent=2))
        return
    c = data["cruise"]
    s = data["stats"]
    print(
        f"Synced {c['shipName']} ({c['departureDate']} to {c['arrivalDate']}) [{data['mode']}]: "
        f"{s['activitiesCount']} activities across {s['daysCount']} days, "
        f"{s['venuesCount']} venues ({s['venuesWithHoursCount']} with structured hours), "
        f"{s['portsCount']} ports, {s['excursionsCount']} excursions."
    )
    print(f"Export written to {client.export_path}")


def cmd_summary(client: MSCClient, args):
    data = load_data(client, args.refresh)
    out = {
        "syncedAt": data["syncedAt"],
        "mode": data["mode"],
        "cruise": data["cruise"],
        "stats": data["stats"],
        "categories": data["categories"],
        "days": data["days"],
    }
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return
    c = data["cruise"]
    s = data["stats"]
    print(f"{c['shipName']} | {c['departureDate']} -> {c['arrivalDate']} ({c['durationNights']} nights)")
    if c.get("captain"):
        print(f"Captain: {c['captain']} | Experience: {c.get('experience') or 'N/A'}")
    print(
        f"Synced: {data['syncedAt']} ({data['mode']}) | "
        f"{s['activitiesCount']} activities, {s['venuesCount']} venues, {s['excursionsCount']} excursions"
    )
    print("\nDays:")
    for d in data["days"]:
        loc = "At Sea" if d["isSeaDay"] else d["portName"]
        times = []
        if d.get("arrivalHHMM"):
            times.append(f"arr {d['arrivalHHMM']}")
        if d.get("aboardHHMM"):
            times.append(f"aboard {d['aboardHHMM']}")
        if d.get("departureHHMM"):
            times.append(f"dep {d['departureHHMM']}")
        tstr = f" ({', '.join(times)})" if times else ""
        print(
            f"  Day {d['cruiseDay']}: {d['dateIso']} | {loc}{tstr} | "
            f"Theme: {d.get('dayTheme') or '-'} | {d['activityCount']} events"
        )


def cmd_reservation(client: MSCClient, args):
    out = cached_reservation(client.load_cache() or {})
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return
    for name in FIELDS:
        detail = out[name]
        value = detail["value"]
        print(f"{name}: {detail['status']}" + (f" ({value})" if value is not None else ""))
    print(f"Source: {out['source']} | Fetched: {out['fetchedAt'] or 'unknown'}")


def cmd_schedule(client: MSCClient, args):
    data = load_data(client, args.refresh)
    acts = filter_activities(data, args)
    if args.limit and args.limit > 0:
        acts = acts[: args.limit]
    if args.json:
        print(json.dumps({"count": len(acts), "activities": acts}, indent=2, ensure_ascii=False))
        return
    if not acts:
        print("No matching activities.")
        return
    cur_day = None
    for a in acts:
        if a["dayKey"] != cur_day:
            cur_day = a["dayKey"]
            dmeta = next((d for d in data["days"] if d["dayKey"] == cur_day), {})
            loc = "At Sea" if dmeta.get("isSeaDay") else dmeta.get("portName", "")
            print(f"\n=== Day {dmeta.get('cruiseDay', '?')} · {a['dateIso']} · {loc} ({a.get('dayTheme') or 'No theme'}) ===")
        time_span = f"{a['startHHMM']}-{a['endHHMM']}" if a.get("endHHMM") else f"{a['startHHMM']}      "
        loc_str = f"{a['venue']} (Deck {a['deck']})" if a.get("venue") and a.get("deck") else (a.get("venue") or f"Deck {a['deck']}" if a.get("deck") else "")
        print(f"  {time_span} | [{a['categoryName']}] {a['title']} — {loc_str}")
        if args.descriptions and a.get("description"):
            print(f"             {a['description']}")


def cmd_venues(client: MSCClient, args):
    data = load_data(client, args.refresh)
    venues = data.get("venues") or []
    cat_q = (args.category or "").strip().lower()
    deck_q = (args.deck or "").strip().lower()
    search_q = (args.search or "").strip().lower()

    acts = data.get("activities") or []
    filtered = []
    for v in venues:
        if cat_q and cat_q != "all" and cat_q not in v["category"].lower() and cat_q != v["categoryCode"].lower():
            continue
        if deck_q and deck_q != "all" and (v.get("deck") or "").lower() != deck_q:
            continue
        has_hours = bool(v.get("openingHours") or v.get("subSchedules"))
        if args.hours_only and not has_hours:
            continue
        if search_q:
            hay = f"{v['name']} {v['category']} {v.get('description', '')} deck {v.get('deck', '')}".lower()
            if search_q not in hay:
                continue
        vnorm = "".join(ch for ch in v["name"].lower() if ch.isalnum())
        ev_count = sum(
            1
            for a in acts
            if vnorm and len(vnorm) >= 3 and vnorm in "".join(ch for ch in (a.get("venue") or "").lower() if ch.isalnum())
        )
        filtered.append({**v, "scheduledEventsCount": ev_count})

    if args.json:
        print(json.dumps({"count": len(filtered), "venues": filtered}, indent=2, ensure_ascii=False))
        return
    if not filtered:
        print("No matching venues.")
        return
    for v in filtered:
        deck = f"Deck {v['deck']}" if v.get("deck") else "Deck ?"
        print(f"- {v['name']} [{v['category']} | {deck}] (events: {v['scheduledEventsCount']})")
        if v.get("openingHours"):
            hrs = ", ".join(f"{r['startTime']}-{r['endTime']}" for r in v["openingHours"])
            print(f"    Hours: {hrs}")
        for sub in v.get("subSchedules") or []:
            hrs = ", ".join(f"{r['startTime']}-{r['endTime']}" for r in sub["ranges"])
            print(f"    {sub['label']}: {hrs}")


def cmd_itinerary(client: MSCClient, args):
    data = load_data(client, args.refresh)
    ports = data.get("ports") or []
    excursions = data.get("excursions") or []
    port_q = (args.port or "").strip().lower()

    out = []
    for p in ports:
        if port_q and port_q != (p.get("portCode") or "").lower() and port_q not in (p.get("name") or "").lower():
            continue
        item = dict(p)
        if args.excursions:
            item["excursions"] = [
                ex
                for ex in excursions
                if ex.get("portCode") == p.get("portCode")
                and (not ex.get("departureDates") or p.get("dayKey") in ex["departureDates"])
            ]
        out.append(item)

    if args.json:
        print(json.dumps({"ports": out, "milestones": data.get("milestones", [])}, indent=2, ensure_ascii=False))
        return
    for p in out:
        kind = "At Sea" if p["isSeaDay"] else f"{p['name']} ({p['portCode']})"
        times = []
        if p.get("arrivalHHMM"):
            times.append(f"Arrive {p['arrivalHHMM']}")
        if p.get("aboardHHMM"):
            times.append(f"All On Board {p['aboardHHMM']}")
        if p.get("departureHHMM"):
            times.append(f"Depart {p['departureHHMM']}")
        print(f"Day {p['cruiseDay']} · {p['dateIso']} · {kind}" + (f" | {' · '.join(times)}" if times else ""))
        if p.get("terminalName") or p.get("localCurrency"):
            print(f"  Terminal: {p.get('terminalName') or '-'} | Currency: {p.get('localCurrency') or '-'} | TZ: {p.get('localTimeZone') or '-'}")
        if args.excursions and p.get("excursions"):
            print(f"  Excursions ({len(p['excursions'])}):")
            for ex in p["excursions"]:
                dur = f" ({ex['durationMin']/60:.1f}h)" if ex.get("durationMin") else ""
                print(f"    - [{ex['code']}] {ex['name']}{dur}")


def cmd_shows(client: MSCClient, args):
    data = load_data(client, args.refresh)
    theaters = data.get("theaters") or []
    theater_acts = [
        a
        for a in data.get("activities") or []
        if any(w in (a.get("venue") or "").lower() for w in ("théâtre", "theatre", "theater", "carousel"))
    ]
    if args.json:
        print(json.dumps({"theaters": theaters, "scheduledTheaterEvents": theater_acts}, indent=2, ensure_ascii=False))
        return
    print("=== Featured Theatre Listings ===")
    for t in theaters:
        print(f"{t['name']} (Deck {t['deck']}):")
        for ev in t.get("events") or []:
            print(f"  - {ev['name']} ({ev.get('bookingType') or 'N/A'})")
    print(f"\n=== Scheduled Theatre/Carousel Venue Events ({len(theater_acts)}) ===")
    for a in theater_acts:
        print(f"  {a['dateIso']} {a['startHHMM']} | {a['title']} @ {a['venue']}")


def cmd_status(client: MSCClient, args):
    settings = client.get_public_settings()
    cache = client.load_cache()
    out = {
        "settings": settings,
        "cacheExists": bool(cache),
        "cachePath": str(client.cache_path),
        "exportPath": str(client.export_path),
        "syncedAt": cache.get("syncedAt") if cache else None,
        "stats": cache.get("stats") if cache else None,
        "endpointStatus": cache.get("endpointStatus") if cache else None,
    }
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return
    print(f"Mode:          {settings['mode']} ({settings['environment']['apiBase']})")
    print(
        f"Token stored:  {settings['hasUserToken']} ({settings['userTokenLength']} chars) | "
        f"Refresh token: {settings['hasRefreshToken']} | System token: {settings['hasSystemToken']}"
    )
    print(
        f"Booking creds: {settings['hasBookingCredentials']} | "
        f"User token expires: {settings['userTokenExpiresAt'] or 'unknown'}"
    )
    print(f"Last synced:   {out['syncedAt']}")
    print(f"JSON export:   {out['exportPath']}")


def cmd_config(client: MSCClient, args):
    patch = {}
    if args.mode:
        patch["mode"] = args.mode
    if args.language:
        patch["language"] = args.language
    if args.token_stdin:
        tok = sys.stdin.read().strip()
        if not tok:
            print("Empty token on stdin.", file=sys.stderr)
            sys.exit(1)
        patch["userToken"] = tok
    if args.refresh_token_stdin:
        rtok = sys.stdin.read().strip()
        patch["refreshToken"] = rtok
    if args.system_token_stdin:
        stok = sys.stdin.read().strip()
        if not stok:
            print("Empty system token on stdin.", file=sys.stderr)
            sys.exit(1)
        patch["systemToken"] = stok
    if args.credentials_stdin_json:
        creds = _read_credentials_stdin_json()
        if not creds["bookingNumber"] or not creds["firstName"] or not creds["lastName"]:
            raise ValueError("bookingNumber, firstName, and lastName are required.")
        patch["credentials"] = creds
    if args.clear_credentials:
        patch["credentials"] = {}
    if args.app_auth_stdin_json:
        raw = sys.stdin.read().strip()
        if not raw:
            raise ValueError("Empty JSON input on stdin.")
        try:
            parsed = json.loads(raw)
        except ValueError as exc:
            raise ValueError("Invalid JSON input on stdin.") from exc
        if not isinstance(parsed, dict):
            raise ValueError("Expected JSON object with apiKey, clientId, and secret (or ashore/onboard keys).")
        cur_app = dict((client.load_session().get("appAuth") or {}))
        if any(k in parsed for k in ("ashore", "onboard")):
            for env_key in ("ashore", "onboard"):
                if isinstance(parsed.get(env_key), dict):
                    entry = parsed[env_key]
                    if not all(str(entry.get(f) or "").strip() for f in ("apiKey", "clientId", "secret")):
                        raise ValueError(f"{env_key} appAuth requires apiKey, clientId, and secret.")
                    cur_app[env_key] = entry
        else:
            if not all(str(parsed.get(f) or "").strip() for f in ("apiKey", "clientId", "secret")):
                raise ValueError("appAuth JSON requires apiKey, clientId, and secret.")
            target_mode = args.mode or client.load_session()["mode"]
            cur_app[target_mode] = parsed
        patch["appAuth"] = cur_app
    if not patch:
        print("Nothing to update. See --help.", file=sys.stderr)
        sys.exit(1)
    client.save_session(patch)
    print(json.dumps({"ok": True, "settings": client.get_public_settings()}, indent=2))


def main():
    parser = argparse.ArgumentParser(
        prog="msc.py",
        description="Read-only headless MSC cruise data CLI for agents and personal scripts.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_login = sub.add_parser("login", help="Authenticate with booking number, first name, and last name")
    p_login.add_argument("--mode", choices=["ashore", "onboard"], help="Switch API environment before logging in")
    p_login.add_argument("--stored", action="store_true", help="Renew session using credentials saved in .secrets/session.json")
    p_login.add_argument("--stdin-json", action="store_true", help="Read JSON credentials object from stdin")
    p_login.add_argument("--env", action="store_true", help="Read credentials from MSC_BOOKING_NUMBER / MSC_FIRST_NAME / MSC_LAST_NAME")
    p_login.add_argument("--no-save-credentials", action="store_true", help="Do not persist booking credentials in .secrets/session.json")
    p_login.add_argument("--json", action="store_true", help="Output safe non-secret JSON status")

    p_sync = sub.add_parser("sync", help="Fetch fresh read-only data from MSC API and update local cache/export")
    p_sync.add_argument("--mode", choices=["ashore", "onboard"], help="Switch API environment before syncing")
    p_sync.add_argument("--no-system-login", action="store_true", help="Never call login-system or use stored appAuth during renewal")
    p_sync.add_argument("--json", action="store_true", help="Output JSON")

    p_sum = sub.add_parser("summary", help="Show cruise overview, dates, themes, and counts")
    p_sum.add_argument("--refresh", action="store_true")
    p_sum.add_argument("--json", action="store_true")

    p_res = sub.add_parser("reservation", help="Show available reservation details from the private cache")
    p_res.add_argument("--json", action="store_true", help="Output JSON")

    p_sch = sub.add_parser("schedule", help="Query chronological daily programme activities")
    p_sch.add_argument("--day", help="Day number (1..8), YYYY-MM-DD, YYYYMMDD, or port name")
    p_sch.add_argument("--category", help="Category ID or name substring (e.g. entertainment, wellbeing, kids)")
    p_sch.add_argument("--deck", help="Deck number (e.g. 6, 7, 15, 16)")
    p_sch.add_argument("--venue", help="Venue name substring")
    p_sch.add_argument("--search", "-q", help="Search title, description, venue, theme")
    p_sch.add_argument("--offers", action="store_true", help="Only special offers / highlighted picks")
    p_sch.add_argument("--descriptions", "-d", action="store_true", help="Include full descriptions in text output")
    p_sch.add_argument("--limit", type=int, default=0, help="Max results")
    p_sch.add_argument("--refresh", action="store_true")
    p_sch.add_argument("--json", action="store_true")

    p_ven = sub.add_parser("venues", help="Query ship venues and opening hours")
    p_ven.add_argument("--category", help="Category substring or code (e.g. bars, dining, casino, kids, BRLN)")
    p_ven.add_argument("--deck", help="Deck number")
    p_ven.add_argument("--search", "-q", help="Search venue name/description")
    p_ven.add_argument("--hours-only", action="store_true", help="Only venues with structured opening hours")
    p_ven.add_argument("--refresh", action="store_true")
    p_ven.add_argument("--json", action="store_true")

    p_it = sub.add_parser("itinerary", help="Show voyage itinerary, port times, and optional excursions")
    p_it.add_argument("--port", help="Port code (e.g. NAS, CZM, 1SC) or name substring")
    p_it.add_argument("--excursions", action="store_true", help="Include shore excursions per port")
    p_it.add_argument("--refresh", action="store_true")
    p_it.add_argument("--json", action="store_true")

    p_sh = sub.add_parser("shows", help="Show theatre listings and scheduled theater venue events")
    p_sh.add_argument("--refresh", action="store_true")
    p_sh.add_argument("--json", action="store_true")

    p_st = sub.add_parser("status", help="Show connection settings, cache state, and endpoint availability")
    p_st.add_argument("--json", action="store_true")

    p_cfg = sub.add_parser("config", help="Update secure .secrets/session.json settings")
    p_cfg.add_argument("--mode", choices=["ashore", "onboard"])
    p_cfg.add_argument("--language")
    p_cfg.add_argument("--token-stdin", action="store_true", help="Read Bearer session token from stdin")
    p_cfg.add_argument("--refresh-token-stdin", action="store_true", help="Read refresh token from stdin")
    p_cfg.add_argument("--system-token-stdin", action="store_true", help="Read system Bearer token from stdin")
    p_cfg.add_argument("--credentials-stdin-json", action="store_true", help="Read booking credentials JSON from stdin")
    p_cfg.add_argument("--clear-credentials", action="store_true", help="Remove stored booking credentials")
    p_cfg.add_argument("--app-auth-stdin-json", action="store_true", help="Read mobile client appAuth JSON from stdin")

    args = parser.parse_args()
    client = MSCClient(ROOT_DIR)
    handlers = {
        "login": cmd_login,
        "sync": cmd_sync,
        "summary": cmd_summary,
        "reservation": cmd_reservation,
        "schedule": cmd_schedule,
        "venues": cmd_venues,
        "itinerary": cmd_itinerary,
        "shows": cmd_shows,
        "status": cmd_status,
        "config": cmd_config,
    }
    try:
        handlers[args.cmd](client, args)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
