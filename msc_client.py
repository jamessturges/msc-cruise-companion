"""Strictly read-only MSC for Me API client (Ashore & Onboard)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
import urllib.error
import urllib.request
import uuid

from msc_auth import (
    DEFAULT_CHANNEL,
    DEFAULT_GUEST_SCOPE,
    has_app_auth_config,
    MSCAuthError,
    build_booking_login_params,
    build_jsonrpc_body,
    build_login_system_params,
    build_refresh_login_params,
    extract_system_tokens,
    extract_user_tokens,
    is_token_expired,
    load_app_auth_config,
    normalize_date_of_birth,
    parse_jsonrpc_result,
    strip_bearer,
)
from normalizer import (
    POI_CATEGORIES,
    RESTAURANT_TYPES,
    normalize_all,
)

ENVIRONMENTS = {
    "ashore": {
        "name": "Ashore (Pre-Cruise)",
        "apiBase": "https://msc4me-api.msccruises.com/api/jsonws",
        "imageBase": "https://service.msccruises.com",
    },
    "onboard": {
        "name": "Onboard (Ship Wi-Fi)",
        "apiBase": "https://api.mscsmartship.com/api/jsonws",
        "imageBase": "https://cms.mscsmartship.com",
    },
}


class MSCUnauthorizedError(RuntimeError):
    code = "UNAUTHORIZED"


class MSCNoTokenError(RuntimeError):
    code = "NO_TOKEN"


def write_secure_json(file_path: Path, payload: dict, mode: int = 0o600) -> None:
    file_path.parent.mkdir(parents=True, exist_ok=True)
    if file_path.parent.name == ".secrets":
        try:
            os.chmod(file_path.parent, 0o700)
        except OSError:
            pass
    tmp = file_path.with_suffix(file_path.suffix + ".tmp")
    fd = os.open(str(tmp), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    os.replace(tmp, file_path)
    try:
        os.chmod(file_path, mode)
    except OSError:
        pass


def read_json_safe(file_path: Path, fallback=None):
    try:
        if not file_path.exists():
            return fallback
        with open(file_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return fallback


def _normalize_credentials(creds) -> dict:
    if not isinstance(creds, dict):
        return {}
    booking = str(creds.get("bookingNumber") or "").strip()
    first = str(creds.get("firstName") or "").strip()
    last = str(creds.get("lastName") or "").strip()
    dob = str(creds.get("dateOfBirth") or "").strip()
    cruise_id = str(creds.get("cruiseId") or "").strip()
    if dob:
        dob = normalize_date_of_birth(dob)
    out = {}
    if booking:
        out["bookingNumber"] = booking
    if first:
        out["firstName"] = first
    if last:
        out["lastName"] = last
    if dob:
        out["dateOfBirth"] = dob
    if cruise_id:
        out["cruiseId"] = cruise_id
    return out


def _has_booking_credentials(creds) -> bool:
    return (
        isinstance(creds, dict)
        and bool(str(creds.get("bookingNumber") or "").strip())
        and bool(str(creds.get("firstName") or "").strip())
        and bool(str(creds.get("lastName") or "").strip())
    )


class MSCClient:
    def __init__(self, root_dir: Path | str):
        self.root_dir = Path(root_dir)
        self.secrets_path = self.root_dir / ".secrets" / "session.json"
        self.cache_path = self.root_dir / "data" / "cruise-cache.json"
        self.export_path = self.root_dir / "data" / "cruise-export.json"
        self._auth_lock = threading.Lock()

    def load_session(self) -> dict:
        s = read_json_safe(self.secrets_path, {}) or {}
        mode = "onboard" if s.get("mode") == "onboard" else "ashore"
        try:
            auto_mins = int(s.get("autoRefreshMinutes", 30))
        except (ValueError, TypeError):
            auto_mins = 30
        raw_creds = s.get("credentials") if isinstance(s.get("credentials"), dict) else {}
        creds = {}
        for k in ("bookingNumber", "firstName", "lastName", "dateOfBirth", "cruiseId"):
            val = str(raw_creds.get(k) or "").strip()
            if val:
                creds[k] = val
        out = {
            "mode": mode,
            "userToken": strip_bearer(s.get("userToken")),
            "userTokenExpiresAt": s.get("userTokenExpiresAt"),
            "refreshToken": strip_bearer(s.get("refreshToken")),
            "refreshTokenExpiresAt": s.get("refreshTokenExpiresAt"),
            "systemToken": strip_bearer(s.get("systemToken")),
            "systemTokenExpiresAt": s.get("systemTokenExpiresAt"),
            "systemRefreshToken": strip_bearer(s.get("systemRefreshToken")),
            "systemRefreshTokenExpiresAt": s.get("systemRefreshTokenExpiresAt"),
            "deviceId": str(s.get("deviceId") or "").strip(),
            "credentials": creds,
            "language": str(s.get("language") or "en-us").strip() or "en-us",
            "autoRefreshMinutes": max(0, min(1440, auto_mins)),
            "updatedAt": s.get("updatedAt"),
        }
        if isinstance(s.get("appAuth"), dict):
            out["appAuth"] = s["appAuth"]
        return out

    def save_session(self, patch: dict) -> dict:
        cur = self.load_session()
        nxt = {**cur, **patch, "updatedAt": datetime.now(timezone.utc).isoformat()}
        for k in ("userToken", "systemToken", "refreshToken", "systemRefreshToken"):
            nxt[k] = strip_bearer(nxt.get(k))
        if "credentials" in patch:
            nxt["credentials"] = _normalize_credentials(patch["credentials"])
        write_secure_json(self.secrets_path, nxt, 0o600)
        return nxt

    def get_public_settings(self) -> dict:
        s = self.load_session()
        creds = s.get("credentials") or {}
        return {
            "mode": s["mode"],
            "environment": ENVIRONMENTS[s["mode"]],
            "hasUserToken": bool(s["userToken"]),
            "userTokenLength": len(s["userToken"]),
            "userTokenExpiresAt": s.get("userTokenExpiresAt"),
            "hasRefreshToken": bool(s["refreshToken"]),
            "refreshTokenExpiresAt": s.get("refreshTokenExpiresAt"),
            "hasSystemToken": bool(s["systemToken"]),
            "hasAppAuth": has_app_auth_config(s["mode"], session=s),
            "systemTokenExpiresAt": s.get("systemTokenExpiresAt"),
            "hasBookingCredentials": _has_booking_credentials(creds),
            "hasDateOfBirth": bool(creds.get("dateOfBirth")),
            "hasCruiseId": bool(creds.get("cruiseId")),
            "language": s["language"],
            "autoRefreshMinutes": s["autoRefreshMinutes"],
            "updatedAt": s["updatedAt"],
        }

    def build_headers(
        self,
        token: str,
        language: str = "en-us",
        auth_scheme: str = "Bearer",
        channel: str = DEFAULT_CHANNEL,
    ) -> dict:
        return {
            "Authorization": f"{auth_scheme} {token}",
            "Accept": "*/*",
            "Accept-Language": language,
            "Content-Type": "application/json; charset=utf-8",
            "Source-Channel": channel,
            "User-Agent": "mymscapp",
            "OS-Name": "iOS",
            "OS-Version": "18.6",
        }

    def _load_app_config(self, session: dict) -> dict:
        return load_app_auth_config(session["mode"], session=session)

    def _auth_channel_and_guest_scope(self, session: dict) -> tuple[str, str]:
        if has_app_auth_config(session["mode"], session=session):
            cfg = self._load_app_config(session)
            return cfg["channel"], cfg["guestScope"]
        return DEFAULT_CHANNEL, DEFAULT_GUEST_SCOPE

    def _post_auth_rpc(
        self,
        method: str,
        params: dict,
        auth_token: str,
        auth_scheme: str,
        session: dict,
        channel: str = DEFAULT_CHANNEL,
    ) -> dict:
        env = ENVIRONMENTS[session["mode"]]
        url = f"{env['apiBase']}/msc.auth"
        body = json.dumps(build_jsonrpc_body(method, params)).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers=self.build_headers(
                auth_token,
                session.get("language") or "en-us",
                auth_scheme=auth_scheme,
                channel=channel,
            ),
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            code = e.code
            e.close()
            if code == 401:
                raise MSCUnauthorizedError(f"MSC {method} unauthorized (HTTP 401).") from e
            raise MSCAuthError(f"MSC {method} request failed (HTTP {code}).") from e
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            raise MSCAuthError(f"MSC {method} request failed: {type(e).__name__}") from e

        try:
            parsed = json.loads(raw)
        except ValueError as e:
            raise MSCAuthError(f"MSC {method} returned invalid JSON.") from e
        return parse_jsonrpc_result(parsed)

    def login_system(self, session: dict | None = None) -> dict:
        cur = session if session is not None else self.load_session()
        app_cfg = self._load_app_config(cur)
        device_id = cur.get("deviceId") or str(uuid.uuid4()).upper()
        params = build_login_system_params(
            client_id=app_cfg["clientId"],
            secret=app_cfg["secret"],
            device_id=device_id,
            scope=app_cfg["systemScope"],
            channel=app_cfg["channel"],
        )
        data = self._post_auth_rpc(
            "login-system",
            params,
            auth_token=app_cfg["apiKey"],
            auth_scheme="Basic",
            session=cur,
            channel=app_cfg["channel"],
        )
        tokens = extract_system_tokens(data)
        return self.save_session({**tokens, "deviceId": device_id})

    def ensure_system_token(
        self,
        session: dict | None = None,
        force_refresh: bool = False,
        allow_system_login: bool = True,
    ) -> dict:
        cur = session if session is not None else self.load_session()
        if (
            not force_refresh
            and cur.get("systemToken")
            and not is_token_expired(cur.get("systemTokenExpiresAt"))
        ):
            return cur
        if not allow_system_login:
            raise MSCAuthError("System token is missing or expired and --no-system-login is active.")
        return self.login_system(cur)

    def try_refresh_token(self, session: dict, allow_system_login: bool = True) -> dict | None:
        refresh_token = strip_bearer(session.get("refreshToken"))
        if not refresh_token:
            return None
        if is_token_expired(session.get("refreshTokenExpiresAt"), skew_seconds=30):
            return None

        try:
            sys_session = self.ensure_system_token(session, allow_system_login=allow_system_login)
            channel, _ = self._auth_channel_and_guest_scope(sys_session)
            params = build_refresh_login_params(refresh_token)
            try:
                data = self._post_auth_rpc(
                    "refresh-login",
                    params,
                    auth_token=sys_session["systemToken"],
                    auth_scheme="Bearer",
                    session=sys_session,
                    channel=channel,
                )
            except MSCUnauthorizedError:
                if not allow_system_login:
                    return None
                sys_session = self.ensure_system_token(sys_session, force_refresh=True, allow_system_login=True)
                data = self._post_auth_rpc(
                    "refresh-login",
                    params,
                    auth_token=sys_session["systemToken"],
                    auth_scheme="Bearer",
                    session=sys_session,
                    channel=channel,
                )
            tokens = extract_user_tokens(data)
            if not tokens.get("refreshToken"):
                tokens["refreshToken"] = refresh_token
            return self.save_session(tokens)
        except (MSCAuthError, MSCUnauthorizedError, OSError, ValueError):
            return None

    def login_with_booking(
        self,
        booking_number: str,
        first_name: str,
        last_name: str,
        date_of_birth: str = "",
        cruise_id: str = "",
        mode: str | None = None,
        save_credentials: bool = True,
        allow_system_login: bool = True,
    ) -> dict:
        """Authenticate passenger via /msc.auth login-passenger-by-booking-number."""
        cur = self.load_session()
        if mode and mode in ENVIRONMENTS and cur["mode"] != mode:
            cur = self.save_session({"mode": mode})

        channel, guest_scope = self._auth_channel_and_guest_scope(cur)
        params = build_booking_login_params(
            booking_number=booking_number,
            first_name=first_name,
            last_name=last_name,
            date_of_birth=date_of_birth,
            cruise_id=cruise_id,
            scope=guest_scope,
        )

        sys_session = self.ensure_system_token(cur, allow_system_login=allow_system_login)
        try:
            data = self._post_auth_rpc(
                "login-passenger-by-booking-number",
                params,
                auth_token=sys_session["systemToken"],
                auth_scheme="Bearer",
                session=sys_session,
                channel=channel,
            )
        except MSCUnauthorizedError:
            if not allow_system_login:
                raise
            sys_session = self.ensure_system_token(sys_session, force_refresh=True, allow_system_login=True)
            data = self._post_auth_rpc(
                "login-passenger-by-booking-number",
                params,
                auth_token=sys_session["systemToken"],
                auth_scheme="Bearer",
                session=sys_session,
                channel=channel,
            )

        tokens = extract_user_tokens(data)
        patch = dict(tokens)
        if save_credentials:
            patch["credentials"] = {
                "bookingNumber": params["bookingNumber"],
                "firstName": params["firstName"],
                "lastName": params["lastName"],
                "dateOfBirth": params["dateOfBirth"],
                "cruiseId": params["cruiseId"],
            }
        self.save_session(patch)
        return self.get_public_settings()

    def login_with_stored_credentials(
        self,
        mode: str | None = None,
        allow_system_login: bool = True,
    ) -> dict:
        cur = self.load_session()
        creds = cur.get("credentials") or {}
        if not _has_booking_credentials(creds):
            raise MSCAuthError("No stored booking credentials in .secrets/session.json.")
        return self.login_with_booking(
            booking_number=creds["bookingNumber"],
            first_name=creds["firstName"],
            last_name=creds["lastName"],
            date_of_birth=creds.get("dateOfBirth") or "",
            cruise_id=creds.get("cruiseId") or "",
            mode=mode or cur["mode"],
            save_credentials=True,
            allow_system_login=allow_system_login,
        )

    def renew_session(
        self,
        session: dict | None = None,
        allow_booking_login: bool = True,
        allow_system_login: bool = True,
    ) -> dict | None:
        """Thread-safe session renewal: try refresh-login first, then stored booking login."""
        stale_token = strip_bearer((session or {}).get("userToken"))
        with self._auth_lock:
            cur = self.load_session()
            if (
                stale_token
                and cur.get("userToken")
                and cur["userToken"] != stale_token
                and not is_token_expired(cur.get("userTokenExpiresAt"))
            ):
                return cur

            refreshed = self.try_refresh_token(cur, allow_system_login=allow_system_login)
            if refreshed and refreshed.get("userToken"):
                return refreshed

            if allow_booking_login and _has_booking_credentials(cur.get("credentials")):
                try:
                    self.login_with_stored_credentials(
                        mode=cur["mode"],
                        allow_system_login=allow_system_login,
                    )
                    return self.load_session()
                except (MSCAuthError, MSCUnauthorizedError, ValueError):
                    return None
            return None

    def fetch_read_only(
        self,
        endpoint: str,
        session: dict,
        retried: bool = False,
        allow_system_login: bool = True,
    ) -> dict:
        env = ENVIRONMENTS[session["mode"]]
        url = f"{env['apiBase']}{endpoint}"
        req = urllib.request.Request(
            url,
            headers=self.build_headers(session["userToken"], session.get("language") or "en-us"),
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw)
                if isinstance(parsed, dict) and parsed.get("success") is False:
                    msgs = parsed.get("messages") or []
                    err_msg = "; ".join(
                        m.get("message", str(m)) if isinstance(m, dict) else str(m)
                        for m in msgs
                    ) or "Endpoint returned success=false"
                    return {"ok": False, "status": resp.status, "data": None, "error": err_msg}
                data = parsed.get("data", parsed) if isinstance(parsed, dict) else parsed
                return {"ok": True, "status": resp.status, "data": data}
        except urllib.error.HTTPError as e:
            code = e.code
            e.close()
            if code == 401:
                if not retried and (session.get("refreshToken") or _has_booking_credentials(session.get("credentials"))):
                    renewed = self.renew_session(session, allow_system_login=allow_system_login)
                    if renewed and renewed.get("userToken"):
                        return self.fetch_read_only(
                            endpoint,
                            renewed,
                            retried=True,
                            allow_system_login=allow_system_login,
                        )
                raise MSCUnauthorizedError(
                    "Session token expired or unauthorized (HTTP 401). Run: python3 msc.py login"
                ) from e
            return {"ok": False, "status": code, "data": None, "error": f"HTTP {code}"}
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as e:
            return {"ok": False, "status": 0, "data": None, "error": str(e)}

    def load_cache(self) -> dict | None:
        return read_json_safe(self.cache_path, None)

    def sync_all(self, allow_system_login: bool = True) -> dict:
        session = self.load_session()
        if not session.get("userToken") or is_token_expired(session.get("userTokenExpiresAt")):
            renewed = self.renew_session(session, allow_system_login=allow_system_login)
            if renewed:
                session = renewed
        if not session.get("userToken"):
            raise MSCNoTokenError("No session token configured in .secrets/session.json. Run: python3 msc.py login")

        env = ENVIRONMENTS[session["mode"]]
        endpoint_defs = [
            ("dailyProgram", "/msc.mscuser/get-daily-program"),
            ("dailyCategories", "/msc.daily/get-daily-categories"),
            ("itinerary", "/msc.itinerary/get-itinerary/-lastSignature/needsPackage/false"),
            ("personalAgenda", "/msc.personalagenda/get-personal-agenda"),
            ("cruiseData", "/msc.cruises/get-cruise-data"),
            ("myCruise", "/msc.cruises/get-my-cruise"),
            ("embarkationInfo", "/msc.cruises/get-embarkation-info"),
            ("myCabin", "/msc.passengers/get-my-cabin"),
            ("theaters", "/msc.theater/get-theaters"),
            ("restaurantCategories", "/msc.restaurant/get-restaurant-categories"),
            ("casino", "/msc.casino/get-casino"),
            ("kidsClub", "/msc.family/get-kids-club"),
            ("kidsClubVenues", "/msc.family/get-kids-club-venues"),
            ("familyActivity", "/msc.family/get-family-activity"),
            ("spaCategories", "/msc.spacategory/get-spa-categories"),
            ("excursions", "/msc.excursion/get-excursions/-port/-date"),
            ("poiSummary", "/msc.poi/get-poi-summary"),
            ("diningInfo", "/msc.restaurant/get-dining-info"),
            ("weather", "/msc.weather/get-weather/-lastSignature"),
            *[(f"poi_{c}", f"/msc.poi/get-poi-by-poi-code/externalId/{c}") for c, _ in POI_CATEGORIES],
            *[
                (f"rest_{r}", f"/msc.restaurant/get-restaurants/restaurantTypes/%22{r}%22")
                for r, _ in RESTAURANT_TYPES
            ],
        ]

        # Fail fast on 401 with dailyProgram first
        first_key, first_ep = endpoint_defs[0]
        results = {first_key: self.fetch_read_only(first_ep, session) if allow_system_login else self.fetch_read_only(first_ep, session, allow_system_login=False)}
        # Reload session in case refresh token or booking login rotated during first call
        session = self.load_session()

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = {
                (pool.submit(self.fetch_read_only, ep, session) if allow_system_login else pool.submit(self.fetch_read_only, ep, session, False, False)): key
                for key, ep in endpoint_defs[1:]
            }
            for fut in as_completed(futures):
                key = futures[fut]
                try:
                    results[key] = fut.result()
                except MSCUnauthorizedError:
                    raise
                except (OSError, ValueError, RuntimeError) as e:
                    results[key] = {"ok": False, "status": 0, "data": None, "error": str(e)}

        # Read-only Web Check-In arrival slot lookup using top-level leadPaxId in memory only.
        try:
            wci_tm = self.fetch_read_only("/msc.webcheckin/get-travel-mates", session) if allow_system_login else self.fetch_read_only("/msc.webcheckin/get-travel-mates", session, allow_system_login=False)
            tm_data = wci_tm.get("data") if wci_tm.get("ok") else None
            lead_pax_id = str(tm_data.get("leadPaxId") or "").strip() if isinstance(tm_data, dict) else ""
            if lead_pax_id and lead_pax_id.isalnum():
                wci_ep = f"/msc.webcheckin/get-wci-slot-arrival-time/leadPassengerId/{lead_pax_id}"
                results["wciSlot"] = (
                    self.fetch_read_only(wci_ep, session)
                    if allow_system_login
                    else self.fetch_read_only(wci_ep, session, allow_system_login=False)
                )
        except MSCUnauthorizedError:
            raise
        except (OSError, ValueError):
            pass

        normalized = self.normalize(results, session, env)
        write_secure_json(self.cache_path, normalized, 0o600)
        # Reservation details and private check-in slot probe status belong only in the private cache.
        export_payload = {k: v for k, v in normalized.items() if k != "reservation"}
        if isinstance(export_payload.get("endpointStatus"), dict):
            export_payload["endpointStatus"] = {
                k: v for k, v in export_payload["endpointStatus"].items() if k != "wciSlot"
            }
        write_secure_json(self.export_path, export_payload, 0o644)
        return normalized

    def normalize(self, results: dict, session: dict, env: dict) -> dict:
        return normalize_all(results, session, env)
