"""Redacted synthetic fixture tests for MSC JSON-RPC auth, session renewal, and OSS hygiene."""

from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

import msc
from msc_auth import (
    MSCAmbiguousLoginError,
    MSCAuthError,
    build_booking_login_params,
    build_jsonrpc_body,
    build_login_system_params,
    build_refresh_login_params,
    compute_expires_at,
    extract_user_tokens,
    is_token_expired,
    load_app_auth_config,
    normalize_date_of_birth,
    parse_jsonrpc_result,
)
from msc_client import MSCClient, MSCUnauthorizedError
from normalizer import resolve_ship_code


FAKE_APP_AUTH = {
    "ashore": {
        "apiKey": "REDACTED_API_KEY",
        "clientId": "REDACTED_CLIENT_ID",
        "secret": "REDACTED_CLIENT_SECRET",
        "systemScope": "IOS_mobile",
        "guestScope": "IOS_guest",
        "channel": "Mobile_IOS_5.9.0",
    }
}


class FakeHTTPResponse:
    def __init__(self, payload: dict, status: int = 200):
        self._raw = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def make_http_401(url: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, 401, "Unauthorized", {}, io.BytesIO(b""))


def jsonrpc_ok(data: dict) -> dict:
    return {"jsonrpc": "2.0", "result": {"success": True, "data": data}}


def jsonrpc_fail(code: int, message: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "result": {"success": False, "data": {}, "messages": [{"code": code, "message": message}]},
    }


class AuthSchemaTests(unittest.TestCase):
    def test_booking_params_always_include_all_six_fields(self):
        params = build_booking_login_params("BOOKING123", "Jane", "Doe")
        self.assertEqual(
            params,
            {
                "bookingNumber": "BOOKING123",
                "firstName": "Jane",
                "lastName": "Doe",
                "dateOfBirth": "",
                "cruiseId": "",
                "scope": "IOS_guest",
            },
        )
        with_dob = build_booking_login_params("BOOKING123", "Jane", "Doe", date_of_birth="1990-05-14", cruise_id="CR1")
        self.assertEqual(with_dob["dateOfBirth"], "19900514")
        self.assertEqual(with_dob["cruiseId"], "CR1")

    def test_invalid_dob_does_not_echo_value(self):
        with self.assertRaises(ValueError) as ctx:
            normalize_date_of_birth("1999-99-99")
        self.assertNotIn("1999-99-99", str(ctx.exception))

    def test_extract_user_tokens_supports_direct_and_passenger_envelope(self):
        now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        direct = extract_user_tokens(
            {"token": "Bearer USER_TOK_1", "tokenExpiresIn": "3600", "refreshToken": "REF_1", "refreshTokenExpiresIn": "7200"},
            now=now,
        )
        self.assertEqual(direct["userToken"], "USER_TOK_1")
        self.assertEqual(direct["refreshToken"], "REF_1")
        self.assertEqual(direct["userTokenExpiresAt"], (now + timedelta(seconds=3600)).isoformat())

        nested = extract_user_tokens(
            {"passenger": {"token": "USER_TOK_2", "refreshToken": "REF_2", "tokenExpiresIn": 1800}},
            now=now,
        )
        self.assertEqual(nested["userToken"], "USER_TOK_2")
        self.assertEqual(nested["refreshToken"], "REF_2")

    def test_ambiguous_users_raises_sanitized_error(self):
        with self.assertRaises(MSCAmbiguousLoginError) as ctx:
            extract_user_tokens({"passenger": {"ambiguousUsers": [{"firstName": "PRIVATE_NAME", "passengerId": "999"}]}})
        self.assertNotIn("PRIVATE_NAME", str(ctx.exception))
        self.assertNotIn("999", str(ctx.exception))

    def test_jsonrpc_error_and_expiry_helpers(self):
        with self.assertRaises(MSCAuthError):
            parse_jsonrpc_result({"jsonrpc": "2.0", "error": {"code": -32602, "message": "method parameters invalid"}})
        with self.assertRaises(MSCAuthError):
            parse_jsonrpc_result(jsonrpc_fail(7, "@CRM: Booking not found"))
        now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        self.assertFalse(is_token_expired(None, now=now))
        self.assertFalse(is_token_expired(compute_expires_at(3600, now=now), now=now))
        self.assertTrue(is_token_expired(compute_expires_at(60, now=now), skew_seconds=120, now=now))

    def test_builders_shape(self):
        body = build_jsonrpc_body("login-system", build_login_system_params("CID", "SEC", "DEV-UUID"))
        self.assertEqual(body["jsonrpc"], "2.0")
        self.assertEqual(body["method"], "login-system")
        self.assertEqual(set(body["params"]), {"clientId", "secret", "scope", "channel", "deviceId"})
        self.assertEqual(build_refresh_login_params("RT"), {"refreshToken": "RT"})

    def test_env_app_auth_config_works_without_app_bundle(self):
        env = {
            "MSC_API_KEY": "ENV_API_KEY",
            "MSC_CLIENT_ID": "ENV_CLIENT_ID",
            "MSC_CLIENT_SECRET": "ENV_SECRET",
        }
        with patch.dict(os.environ, env, clear=False):
            cfg = load_app_auth_config("ashore")
        self.assertEqual(cfg["apiKey"], "ENV_API_KEY")
        self.assertEqual(cfg["clientId"], "ENV_CLIENT_ID")
        self.assertEqual(cfg["secret"], "ENV_SECRET")

    def test_resolve_ship_code_fleet_and_cruise_id(self):
        self.assertEqual(resolve_ship_code("MSC Grandiosa"), "GR")
        self.assertEqual(resolve_ship_code("MSC World America"), "WA")
        self.assertEqual(resolve_ship_code("MSC Seascape"), "SC")
        self.assertEqual(resolve_ship_code("MSC Euribia"), "ER")
        self.assertEqual(resolve_ship_code("Unknown Ship", explicit_code="wx"), "WX")
        self.assertEqual(resolve_ship_code("Unknown Ship", cruise_id="WE20270501123456"), "WE")
        self.assertEqual(resolve_ship_code("Unknown Ship"), "")


class ClientAuthFlowTests(unittest.TestCase):
    def _make_client(self, directory: str) -> MSCClient:
        client = MSCClient(directory)
        client.save_session({"mode": "ashore", "appAuth": FAKE_APP_AUTH})
        return client

    def test_booking_login_fetches_system_token_then_user_token(self):
        with tempfile.TemporaryDirectory() as directory:
            client = self._make_client(directory)
            calls = []

            def fake_urlopen(req, timeout=20):
                body = json.loads(req.data.decode("utf-8")) if req.data else None
                calls.append((req.full_url, req.get_method(), dict(req.header_items()), body))
                if body["method"] == "login-system":
                    return FakeHTTPResponse(
                        jsonrpc_ok(
                            {
                                "token": "SYS_TOK_NEW",
                                "tokenExpiresIn": "604800",
                                "refreshToken": "SYS_REF_NEW",
                                "refreshTokenExpiresIn": "2592000",
                            }
                        )
                    )
                if body["method"] == "login-passenger-by-booking-number":
                    return FakeHTTPResponse(
                        jsonrpc_ok(
                            {
                                "passenger": {
                                    "token": "USER_TOK_LIVE",
                                    "tokenExpiresIn": "86400",
                                    "refreshToken": "USER_REF_LIVE",
                                    "refreshTokenExpiresIn": "2592000",
                                }
                            }
                        )
                    )
                raise AssertionError(f"Unexpected call: {body}")

            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                pub = client.login_with_booking("BKG999", "Alex", "River", date_of_birth="1985-04-03")

            self.assertEqual(len(calls), 2)
            url0, method0, hdr0, body0 = calls[0]
            self.assertTrue(url0.endswith("/api/jsonws/msc.auth"))
            self.assertEqual(method0, "POST")
            self.assertEqual(hdr0["Authorization"], "Basic REDACTED_API_KEY")
            self.assertEqual(body0["method"], "login-system")
            self.assertEqual(body0["params"]["clientId"], "REDACTED_CLIENT_ID")
            self.assertEqual(body0["params"]["secret"], "REDACTED_CLIENT_SECRET")
            self.assertEqual(body0["params"]["scope"], "IOS_mobile")

            url1, method1, hdr1, body1 = calls[1]
            self.assertTrue(url1.endswith("/api/jsonws/msc.auth"))
            self.assertEqual(hdr1["Authorization"], "Bearer SYS_TOK_NEW")
            self.assertEqual(body1["method"], "login-passenger-by-booking-number")
            self.assertEqual(
                body1["params"],
                {
                    "bookingNumber": "BKG999",
                    "firstName": "Alex",
                    "lastName": "River",
                    "dateOfBirth": "19850403",
                    "cruiseId": "",
                    "scope": "IOS_guest",
                },
            )
            pub_text = json.dumps(pub)
            for secret in ("BKG999", "Alex", "River", "19850403", "USER_TOK_LIVE", "USER_REF_LIVE", "SYS_TOK_NEW", "REDACTED_"):
                self.assertNotIn(secret, pub_text)
            self.assertTrue(pub["hasUserToken"])
            self.assertTrue(pub["hasRefreshToken"])
            self.assertTrue(pub["hasSystemToken"])
            self.assertTrue(pub["hasBookingCredentials"])
            self.assertEqual(client.secrets_path.stat().st_mode & 0o777, 0o600)

    def test_fetch_401_uses_refresh_with_system_token_then_falls_back_to_booking_login(self):
        with tempfile.TemporaryDirectory() as directory:
            client = self._make_client(directory)
            client.save_session(
                {
                    "userToken": "EXPIRED_USER_TOK",
                    "refreshToken": "STALE_REFRESH_TOK",
                    "systemToken": "VALID_SYS_TOK",
                    "systemTokenExpiresAt": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
                    "credentials": {
                        "bookingNumber": "BKG111",
                        "firstName": "Sam",
                        "lastName": "Lee",
                    },
                }
            )
            seen = []

            def fake_urlopen(req, timeout=20):
                hdrs = dict(req.header_items())
                if req.get_method() == "GET":
                    seen.append(("GET", hdrs["Authorization"]))
                    if hdrs["Authorization"] == "Bearer EXPIRED_USER_TOK":
                        raise make_http_401(req.full_url)
                    return FakeHTTPResponse({"success": True, "data": {"ok": True}})
                body = json.loads(req.data.decode("utf-8"))
                seen.append((body["method"], hdrs["Authorization"]))
                if body["method"] == "refresh-login":
                    return FakeHTTPResponse(jsonrpc_fail(1, "Refresh token expired"))
                if body["method"] == "login-passenger-by-booking-number":
                    return FakeHTTPResponse(
                        jsonrpc_ok(
                            {
                                "token": "FRESH_USER_TOK",
                                "tokenExpiresIn": "3600",
                                "refreshToken": "FRESH_REF_TOK",
                                "refreshTokenExpiresIn": "86400",
                            }
                        )
                    )
                raise AssertionError(f"Unexpected method: {body}")

            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                res = client.fetch_read_only("/msc.cruises/get-cruise-data", client.load_session())

            self.assertTrue(res["ok"])
            self.assertEqual(
                seen,
                [
                    ("GET", "Bearer EXPIRED_USER_TOK"),
                    ("refresh-login", "Bearer VALID_SYS_TOK"),
                    ("login-passenger-by-booking-number", "Bearer VALID_SYS_TOK"),
                    ("GET", "Bearer FRESH_USER_TOK"),
                ],
            )
            self.assertEqual(client.load_session()["userToken"], "FRESH_USER_TOK")

    def test_stale_system_token_retries_login_system_on_401(self):
        with tempfile.TemporaryDirectory() as directory:
            client = self._make_client(directory)
            client.save_session({"systemToken": "EXPIRED_SYS_TOK"})
            seen = []

            def fake_urlopen(req, timeout=20):
                hdrs = dict(req.header_items())
                body = json.loads(req.data.decode("utf-8"))
                seen.append((body["method"], hdrs["Authorization"]))
                if body["method"] == "login-passenger-by-booking-number" and hdrs["Authorization"] == "Bearer EXPIRED_SYS_TOK":
                    raise make_http_401(req.full_url)
                if body["method"] == "login-system":
                    return FakeHTTPResponse(jsonrpc_ok({"token": "ROTATED_SYS_TOK", "tokenExpiresIn": "604800"}))
                if body["method"] == "login-passenger-by-booking-number" and hdrs["Authorization"] == "Bearer ROTATED_SYS_TOK":
                    return FakeHTTPResponse(jsonrpc_ok({"token": "USER_OK", "tokenExpiresIn": "3600"}))
                raise AssertionError(f"Unexpected call: {body}")

            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                client.login_with_booking("BKG222", "Pat", "Kim", save_credentials=False)

            self.assertEqual(
                seen,
                [
                    ("login-passenger-by-booking-number", "Bearer EXPIRED_SYS_TOK"),
                    ("login-system", "Basic REDACTED_API_KEY"),
                    ("login-passenger-by-booking-number", "Bearer ROTATED_SYS_TOK"),
                ],
            )
            self.assertFalse(client.get_public_settings()["hasBookingCredentials"])

    def test_cli_login_and_app_auth_stdin_json_never_print_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg_out = io.StringIO()
            app_payload = json.dumps(FAKE_APP_AUTH["ashore"])
            with (
                patch.object(msc, "ROOT_DIR", Path(directory)),
                patch("sys.argv", ["msc.py", "config", "--app-auth-stdin-json"]),
                patch("sys.stdin", io.StringIO(app_payload)),
                redirect_stdout(cfg_out),
            ):
                msc.main()
            self.assertNotIn("REDACTED_", cfg_out.getvalue())

            def fake_urlopen(req, timeout=20):
                body = json.loads(req.data.decode("utf-8"))
                if body["method"] == "login-system":
                    return FakeHTTPResponse(jsonrpc_ok({"token": "SECRET_SYS_TOKEN", "tokenExpiresIn": "604800"}))
                return FakeHTTPResponse(
                    jsonrpc_ok(
                        {
                            "token": "SECRET_USER_TOKEN",
                            "tokenExpiresIn": "3600",
                            "refreshToken": "SECRET_REFRESH_TOKEN",
                            "refreshTokenExpiresIn": "86400",
                        }
                    )
                )

            stdin_payload = json.dumps(
                {"bookingNumber": "SECRET_BOOKING_99", "firstName": "SECRET_FIRST", "lastName": "SECRET_LAST"}
            )
            out = io.StringIO()
            with (
                patch.object(msc, "ROOT_DIR", Path(directory)),
                patch("sys.argv", ["msc.py", "login", "--stdin-json", "--json"]),
                patch("sys.stdin", io.StringIO(stdin_payload)),
                patch("urllib.request.urlopen", side_effect=fake_urlopen),
                redirect_stdout(out),
            ):
                msc.main()

            text = out.getvalue()
            parsed = json.loads(text)
            self.assertTrue(parsed["ok"])
            self.assertTrue(parsed["settings"]["hasUserToken"])
            self.assertTrue(parsed["settings"]["hasBookingCredentials"])
            for secret in (
                "SECRET_BOOKING_99",
                "SECRET_FIRST",
                "SECRET_LAST",
                "SECRET_USER_TOKEN",
                "SECRET_REFRESH_TOKEN",
                "SECRET_SYS_TOKEN",
                "REDACTED_",
            ):
                self.assertNotIn(secret, text)

    def test_sync_all_proactively_renews_and_excludes_wci_slot_from_export(self):
        with tempfile.TemporaryDirectory() as directory:
            client = self._make_client(directory)
            client.save_session(
                {
                    "userToken": "OLD_TOK",
                    "userTokenExpiresAt": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
                    "refreshToken": "GOOD_REF",
                    "systemToken": "GOOD_SYS",
                    "systemTokenExpiresAt": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
                }
            )

            def fake_urlopen(req, timeout=20):
                if req.get_method() == "POST":
                    return FakeHTTPResponse(
                        jsonrpc_ok(
                            {
                                "token": "RENEWED_TOK",
                                "tokenExpiresIn": "3600",
                                "refreshToken": "ROTATED_REF",
                                "refreshTokenExpiresIn": "86400",
                            }
                        )
                    )
                hdrs = dict(req.header_items())
                self.assertEqual(hdrs["Authorization"], "Bearer RENEWED_TOK")
                if req.full_url.endswith("/msc.webcheckin/get-travel-mates"):
                    return FakeHTTPResponse({"success": True, "data": {"leadPaxId": "PAX123"}})
                if "/msc.webcheckin/get-wci-slot-arrival-time/leadPassengerId/PAX123" in req.full_url:
                    return FakeHTTPResponse(
                        {
                            "success": True,
                            "data": {
                                "assignedSlot": {"timeSlotStart": "1200", "timeSlotEnd": "1230"},
                                "availableSlots": [{"timeSlotStart": "1200", "timeSlotEnd": "1230"}],
                            },
                        }
                    )
                return FakeHTTPResponse({"success": True, "data": {}})

            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                client.sync_all()

            self.assertEqual(client.load_session()["userToken"], "RENEWED_TOK")
            self.assertEqual(client.load_session()["refreshToken"], "ROTATED_REF")
            cache = json.loads(client.cache_path.read_text())
            export = json.loads(client.export_path.read_text())
            self.assertIn("wciSlot", cache["endpointStatus"])
            self.assertNotIn("wciSlot", export["endpointStatus"])
            self.assertNotIn("reservation", export)
            self.assertNotIn("PAX123", json.dumps(cache))
            self.assertNotIn("PAX123", json.dumps(export))


    def test_booking_login_works_with_prestored_system_token_without_app_auth(self):
        with tempfile.TemporaryDirectory() as directory:
            client = MSCClient(directory)
            client.save_session(
                {
                    "mode": "ashore",
                    "systemToken": "PRESTORED_SYS_TOK",
                    "systemTokenExpiresAt": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
                }
            )
            calls = []

            def fake_urlopen(req, timeout=20):
                body = json.loads(req.data.decode("utf-8"))
                calls.append((body["method"], dict(req.header_items())["Authorization"]))
                return FakeHTTPResponse(jsonrpc_ok({"token": "USER_FROM_SYS", "tokenExpiresIn": "3600"}))

            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                pub = client.login_with_booking("BKG777", "Taylor", "Morgan")

            self.assertEqual(calls, [("login-passenger-by-booking-number", "Bearer PRESTORED_SYS_TOK")])
            self.assertTrue(pub["hasUserToken"])
            self.assertFalse(pub["hasAppAuth"])

    def test_no_system_login_never_calls_login_system(self):
        with tempfile.TemporaryDirectory() as directory:
            client = self._make_client(directory)
            client.save_session(
                {
                    "userToken": "EXPIRED_USER",
                    "refreshToken": "SOME_REF",
                    "systemToken": "",
                    "credentials": {"bookingNumber": "BKG1", "firstName": "A", "lastName": "B"},
                }
            )
            called = []

            def fake_urlopen(req, timeout=20):
                if req.get_method() == "POST":
                    called.append(json.loads(req.data.decode("utf-8"))["method"])
                    raise AssertionError("login-system must not be called when allow_system_login=False")
                raise make_http_401(req.full_url)

            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                with self.assertRaises(MSCUnauthorizedError):
                    client.sync_all(allow_system_login=False)
            self.assertEqual(called, [])

if __name__ == "__main__":
    unittest.main()
