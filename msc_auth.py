"""MSC for Me JSON-RPC 2.0 authentication helpers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import re

DEFAULT_APP_VERSION = "5.9.0"
DEFAULT_SYSTEM_SCOPE = "IOS_mobile"
DEFAULT_GUEST_SCOPE = "IOS_guest"
DEFAULT_CHANNEL = f"Mobile_IOS_{DEFAULT_APP_VERSION}"


class MSCAuthError(RuntimeError):
    """Sanitized MSC authentication error (never contains credentials or tokens)."""

    code = "AUTH_ERROR"


class MSCAmbiguousLoginError(MSCAuthError):
    """Multiple passengers matched booking number and name; dateOfBirth or cruiseId required."""

    code = "AMBIGUOUS_LOGIN"


def strip_bearer(token: str | None) -> str:
    if not token:
        return ""
    return re.sub(r"^Bearer\s+", "", str(token), flags=re.IGNORECASE).strip()


def normalize_date_of_birth(value: str | None) -> str:
    """Normalize optional date of birth to MSC yyyyMMdd format, or empty string."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    for fmt in ("%Y%m%d", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y%m%d")
        except ValueError:
            continue
    raise ValueError("Invalid date of birth format; expected YYYY-MM-DD or YYYYMMDD.")


def compute_expires_at(expires_in, now: datetime | None = None) -> str | None:
    """Convert MSC numeric expiresIn seconds into an ISO-8601 UTC timestamp."""
    if expires_in is None or expires_in == "":
        return None
    try:
        seconds = int(str(expires_in).strip())
    except (ValueError, TypeError):
        return None
    if seconds <= 0:
        return None
    base = now or datetime.now(timezone.utc)
    return (base + timedelta(seconds=seconds)).isoformat()


def is_token_expired(
    expires_at: str | None,
    skew_seconds: int = 120,
    now: datetime | None = None,
) -> bool:
    """Return True only when an explicit expires_at timestamp is present and expired/near expiry."""
    if not expires_at:
        return False
    try:
        dt = datetime.fromisoformat(str(expires_at))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    current = now or datetime.now(timezone.utc)
    return current >= (dt - timedelta(seconds=skew_seconds))


def build_jsonrpc_body(method: str, params: dict, request_id: int = 1) -> dict:
    return {
        "jsonrpc": "2.0",
        "method": method,
        "id": request_id,
        "params": params,
    }


def build_login_system_params(
    client_id: str,
    secret: str,
    device_id: str,
    scope: str = DEFAULT_SYSTEM_SCOPE,
    channel: str = DEFAULT_CHANNEL,
) -> dict:
    return {
        "clientId": client_id,
        "secret": secret,
        "scope": scope,
        "channel": channel,
        "deviceId": device_id,
    }


def build_booking_login_params(
    booking_number: str,
    first_name: str,
    last_name: str,
    date_of_birth: str = "",
    cruise_id: str = "",
    scope: str = DEFAULT_GUEST_SCOPE,
) -> dict:
    """Build exact 6-parameter schema required by /msc.auth login-passenger-by-booking-number."""
    booking = str(booking_number or "").strip()
    first = str(first_name or "").strip()
    last = str(last_name or "").strip()
    if not booking or not first or not last:
        raise ValueError("Booking number, first name, and last name are required.")
    return {
        "bookingNumber": booking,
        "firstName": first,
        "lastName": last,
        "dateOfBirth": normalize_date_of_birth(date_of_birth),
        "cruiseId": str(cruise_id or "").strip(),
        "scope": scope or DEFAULT_GUEST_SCOPE,
    }


def build_refresh_login_params(refresh_token: str) -> dict:
    token = str(refresh_token or "").strip()
    if not token:
        raise ValueError("Refresh token is required.")
    return {"refreshToken": token}


def _safe_messages(messages) -> str:
    if not isinstance(messages, list):
        return ""
    parts = []
    for item in messages:
        if isinstance(item, dict):
            code = item.get("code")
            msg = str(item.get("message") or "").strip()
            if msg:
                parts.append(f"[{code}] {msg}" if code is not None else msg)
            elif code is not None:
                parts.append(f"code={code}")
        elif item is not None:
            parts.append(str(item).strip())
    return "; ".join(p for p in parts if p)


def parse_jsonrpc_result(parsed) -> dict:
    """Validate an MSC JSON-RPC 2.0 response envelope and return its inner data dict."""
    if not isinstance(parsed, dict):
        raise MSCAuthError("Unexpected non-object response from MSC authentication service.")
    if "error" in parsed and parsed["error"] is not None:
        err = parsed["error"]
        if isinstance(err, dict):
            code = err.get("code")
            msg = err.get("message") or "JSON-RPC error"
            raise MSCAuthError(f"MSC auth RPC error ({code}): {msg}")
        raise MSCAuthError("MSC auth RPC error.")
    result = parsed.get("result", parsed)
    if not isinstance(result, dict):
        raise MSCAuthError("Unexpected MSC auth result payload.")
    if result.get("success") is False:
        msg = _safe_messages(result.get("messages")) or "Authentication rejected by MSC."
        raise MSCAuthError(msg)
    data = result.get("data")
    if not isinstance(data, dict):
        raise MSCAuthError("MSC auth response did not include a data object.")
    return data


def extract_system_tokens(data: dict, now: datetime | None = None) -> dict:
    token = strip_bearer(data.get("token"))
    if not token:
        raise MSCAuthError("MSC login-system response did not include a system token.")
    return {
        "systemToken": token,
        "systemTokenExpiresAt": compute_expires_at(data.get("tokenExpiresIn"), now=now),
        "systemRefreshToken": strip_bearer(data.get("refreshToken")),
        "systemRefreshTokenExpiresAt": compute_expires_at(data.get("refreshTokenExpiresIn"), now=now),
    }


def extract_user_tokens(data: dict, now: datetime | None = None) -> dict:
    """Extract user session tokens from login-passenger-by-booking-number or refresh-login."""
    container = data
    if isinstance(data.get("passenger"), dict):
        container = data["passenger"]

    token = strip_bearer(container.get("token") or data.get("token"))
    if not token:
        ambiguous = container.get("ambiguousUsers") or data.get("ambiguousUsers")
        if isinstance(ambiguous, list) and ambiguous:
            raise MSCAmbiguousLoginError(
                "Multiple passengers matched the booking and name. Provide dateOfBirth and/or cruiseId."
            )
        raise MSCAuthError("MSC authentication response did not include a user session token.")

    refresh = strip_bearer(container.get("refreshToken") or data.get("refreshToken"))
    token_exp = container.get("tokenExpiresIn") if container.get("tokenExpiresIn") is not None else data.get("tokenExpiresIn")
    refresh_exp = (
        container.get("refreshTokenExpiresIn")
        if container.get("refreshTokenExpiresIn") is not None
        else data.get("refreshTokenExpiresIn")
    )
    return {
        "userToken": token,
        "userTokenExpiresAt": compute_expires_at(token_exp, now=now),
        "refreshToken": refresh,
        "refreshTokenExpiresAt": compute_expires_at(refresh_exp, now=now),
    }


def _normalize_app_auth_entry(entry: dict) -> dict:
    return {
        "apiKey": str(entry["apiKey"]).strip(),
        "clientId": str(entry["clientId"]).strip(),
        "secret": str(entry["secret"]).strip(),
        "systemScope": str(entry.get("systemScope") or DEFAULT_SYSTEM_SCOPE).strip(),
        "guestScope": str(entry.get("guestScope") or DEFAULT_GUEST_SCOPE).strip(),
        "channel": str(entry.get("channel") or DEFAULT_CHANNEL).strip(),
    }


def has_app_auth_config(mode: str, session: dict | None = None) -> bool:
    env_mode = "onboard" if mode == "onboard" else "ashore"
    if (
        os.environ.get("MSC_API_KEY", "").strip()
        and os.environ.get("MSC_CLIENT_ID", "").strip()
        and os.environ.get("MSC_CLIENT_SECRET", "").strip()
    ):
        return True
    if isinstance(session, dict):
        override = (session.get("appAuth") or {}).get(env_mode)
        if isinstance(override, dict) and all(str(override.get(k) or "").strip() for k in ("apiKey", "clientId", "secret")):
            return True
    return False


def load_app_auth_config(mode: str, session: dict | None = None) -> dict:
    """Load user-supplied API client config from environment variables or .secrets/session.json."""
    env_mode = "onboard" if mode == "onboard" else "ashore"

    env_api_key = os.environ.get("MSC_API_KEY", "").strip()
    env_client_id = os.environ.get("MSC_CLIENT_ID", "").strip()
    env_secret = os.environ.get("MSC_CLIENT_SECRET", "").strip()
    if env_api_key and env_client_id and env_secret:
        return _normalize_app_auth_entry(
            {
                "apiKey": env_api_key,
                "clientId": env_client_id,
                "secret": env_secret,
                "systemScope": os.environ.get("MSC_SYSTEM_SCOPE") or DEFAULT_SYSTEM_SCOPE,
                "guestScope": os.environ.get("MSC_GUEST_SCOPE") or DEFAULT_GUEST_SCOPE,
                "channel": os.environ.get("MSC_CHANNEL") or DEFAULT_CHANNEL,
            }
        )

    if isinstance(session, dict):
        override = (session.get("appAuth") or {}).get(env_mode)
        if isinstance(override, dict) and all(str(override.get(k) or "").strip() for k in ("apiKey", "clientId", "secret")):
            return _normalize_app_auth_entry(override)

    raise MSCAuthError(
        "No API client config found in environment variables (MSC_API_KEY, MSC_CLIENT_ID, MSC_CLIENT_SECRET) "
        "or .secrets/session.json (`python3 msc.py config --app-auth-stdin-json`). "
        "Alternatively, provide a system token (`--system-token-stdin`) or session token (`--token-stdin`)."
    )
