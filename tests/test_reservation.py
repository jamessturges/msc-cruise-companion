"""Redacted synthetic response fixtures; no network, real cache, or session reads."""

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import msc
from msc_client import MSCClient, ENVIRONMENTS
from reservation import cached_reservation, normalize_reservation


STAMP = "2026-01-01T12:00:00+00:00"
AGENDA = {"ok": True, "data": {"personalAgenda": [{"day": "20260101", "items": [
    {"title-key": "embarkation", "startTime": "202601011400", "locked": True},
]}]}}


def response(**values):
    return {"ok": True, "status": 200, "data": values}


class ReservationTests(unittest.TestCase):
    def test_missing_cache_returns_unknown(self):
        result = cached_reservation({})
        self.assertIsNone(result["source"])
        self.assertIsNone(result["fetchedAt"])
        self.assertEqual(result["cabinNumber"]["status"], "not_exposed")

    def test_legacy_cache_with_milestone_reports_unknown(self):
        cache = {"syncedAt": STAMP, "milestones": [{"titleKey": "embarkation", "startTime": "202601011400"}]}
        result = cached_reservation(cache)
        for key in ("assignedCheckInTime", "availableEarlierCheckInSlots", "cabinNumber", "cabinCategory"):
            self.assertEqual(result[key], {"status": "not_exposed", "value": None, "source": None})
        self.assertEqual(result["fetchedAt"], STAMP)
        self.assertEqual(result["source"], "cache")

    def test_allowlisted_values_and_sources(self):
        result = normalize_reservation({
            "personalAgenda": AGENDA,
            "embarkationInfo": response(assignedCheckInTime="14:00", availableCheckInSlots=["15:00", "11:30", "14:00", "10:00"]),
            "cruiseData": response(cruiseInfo={"cabinNumber": "12345", "cabinCategory": "EXAMPLE", "unrelated": "[REDACTED]"}),
        }, STAMP)
        self.assertEqual(result["assignedCheckInTime"], {"status": "assigned", "value": "14:00", "source": ["embarkationInfo"]})
        self.assertEqual(result["availableEarlierCheckInSlots"], {"status": "available", "value": ["10:00", "11:30"], "source": ["embarkationInfo"]})
        self.assertEqual(result["cabinNumber"]["value"], "12345")
        self.assertEqual(result["cabinCategory"]["value"], "EXAMPLE")
        self.assertEqual(result["cabinCategory"]["source"], ["cruiseData.cruiseInfo"])
        self.assertEqual(result["fetchedAt"], STAMP)
        self.assertNotIn("REDACTED", json.dumps(result))
        self.assertEqual(set(result), {"assignedCheckInTime", "availableEarlierCheckInSlots", "cabinNumber", "cabinCategory", "source", "fetchedAt"})

    def test_missing_vs_empty_and_unassigned(self):
        results = {"personalAgenda": AGENDA, "myCruise": response(cabinNumber="GTY", cabinCategory="EXAMPLE")}
        unknown = normalize_reservation(results, STAMP)
        self.assertEqual(unknown["cabinNumber"]["status"], "guarantee_unassigned")
        self.assertEqual(unknown["availableEarlierCheckInSlots"]["status"], "not_exposed")
        self.assertEqual(unknown["assignedCheckInTime"]["status"], "not_exposed")
        results["embarkationInfo"] = response(availableEarlierCheckInSlots=[])
        self.assertEqual(normalize_reservation(results, STAMP)["availableEarlierCheckInSlots"]["status"], "no_alternatives")
        results["embarkationInfo"] = response(assignedCheckInTime="14:00", availableCheckInSlots=["14:00", "15:00"])
        self.assertEqual(normalize_reservation(results, STAMP)["availableEarlierCheckInSlots"]["value"], [])
        results["myCruise"] = response(cabinNumber="")
        self.assertEqual(normalize_reservation(results, STAMP)["cabinNumber"]["status"], "not_exposed")
        results["myCruise"] = response(cabinStatus="unassigned")
        self.assertEqual(normalize_reservation(results, STAMP)["cabinNumber"]["status"], "guarantee_unassigned")

    def test_generic_slots_failed_responses_and_conflicts_do_not_establish_facts(self):
        result = normalize_reservation({
            "embarkationInfo": response(assignedCheckInTime="14:00", slots=["09:00"], availableCheckInSlots=["invalid"]),
            "cruiseData": response(cabinNumber="12345", assignedCheckInTime="15:00"),
            "myCruise": {"ok": False, "data": {"cabinCategory": "EXAMPLE"}},
            "personalAgenda": AGENDA,
        }, STAMP)
        self.assertEqual(result["assignedCheckInTime"]["status"], "not_exposed")
        self.assertEqual(result["availableEarlierCheckInSlots"]["status"], "not_exposed")
        self.assertEqual(result["cabinCategory"]["status"], "not_exposed")
        self.assertEqual(result["cabinNumber"]["value"], "12345")

    def test_cli_reads_only_cache_and_sync_keeps_reservation_private(self):
        with tempfile.TemporaryDirectory() as directory:
            client = MSCClient(directory)
            fixture = response(assignedCheckInTime="202601011400", availableCheckInSlots=["202601011300"], cabinNumber="12345")
            # Mock existing sync operations using synthetic responses only.
            def fetch(endpoint, session):
                return fixture if endpoint == "/msc.cruises/get-embarkation-info" else response()
            with patch.object(client, "load_session", return_value={"mode": "ashore", "userToken": "fixture"}), patch.object(client, "fetch_read_only", side_effect=fetch):
                client.sync_all()
            cache = json.loads(client.cache_path.read_text())
            export = json.loads(client.export_path.read_text())
            self.assertIn("reservation", cache)
            self.assertNotIn("reservation", export)
            self.assertEqual(client.cache_path.stat().st_mode & 0o777, 0o600)
            output = io.StringIO()
            with patch.object(msc, "ROOT_DIR", Path(directory)), patch("sys.argv", ["msc.py", "reservation", "--json"]), patch.object(MSCClient, "load_session", side_effect=AssertionError("session access")), patch.object(MSCClient, "sync_all", side_effect=AssertionError("sync called")), redirect_stdout(output):
                msc.main()
            self.assertEqual(json.loads(output.getvalue()), cached_reservation(cache))
            self.assertEqual(json.loads(output.getvalue())["availableEarlierCheckInSlots"]["value"], ["202601011300"])

    def test_raw_agenda_milestone_does_not_establish_assignment_or_availability(self):
        client = MSCClient(".")
        normalized = client.normalize({"personalAgenda": AGENDA}, {"mode": "ashore"}, ENVIRONMENTS["ashore"])
        self.assertEqual(len(normalized["milestones"]), 1)
        self.assertEqual(normalized["reservation"]["assignedCheckInTime"]["status"], "not_exposed")
        self.assertEqual(normalized["reservation"]["availableEarlierCheckInSlots"]["status"], "not_exposed")


    def test_live_msc_schema_guarantee_unassigned_and_wci_slots(self):
        results = {
            "cruiseData": response(
                cruiseInfo={"embarkationInfo": {"timeSlotStart": "1200", "timeSlotEnd": "1230"}},
            ),
            "myCruise": response(cabin="G00000", experience="EXP1"),
            "embarkationInfo": response(embarkationProcedures=[{"id": "p1"}]),
            "myCabin": response(),
            "wciSlot": response(
                choiceStatus="DEFAULT",
                assignedSlot={"slotInventoryId": "100", "timeSlotStart": "1200", "timeSlotEnd": "1230"},
                availableSlots=[{"slotInventoryId": "100", "timeSlotStart": "1200", "timeSlotEnd": "1230"}],
            ),
        }
        res = normalize_reservation(results, STAMP)
        self.assertEqual(res["assignedCheckInTime"], {
            "status": "assigned",
            "value": "12:00",
            "source": ["cruiseData.cruiseInfo.embarkationInfo", "wciSlot.assignedSlot"],
        })
        self.assertEqual(res["availableEarlierCheckInSlots"], {
            "status": "no_alternatives",
            "value": [],
            "source": ["wciSlot"],
        })
        self.assertEqual(res["cabinNumber"], {
            "status": "guarantee_unassigned",
            "value": None,
            "source": ["myCruise"],
        })
        self.assertEqual(res["cabinCategory"], {
            "status": "not_exposed",
            "value": None,
            "source": None,
        })

    def test_live_msc_schema_earlier_slots_and_assigned_cabin_category(self):
        results = {
            "cruiseData": response(
                cruiseInfo={"embarkationInfo": {"timeSlotStart": "1200", "timeSlotEnd": "1230"}},
                cabinLocation={"cabin": "9102", "categoryCode": "BR2", "deck": "9"},
            ),
            "myCruise": response(cabin="9102"),
            "myCabin": response(cabin="9102", categoryCode="BR2"),
            "wciSlot": response(
                assignedSlot={"slotInventoryId": "100", "timeSlotStart": "1200", "timeSlotEnd": "1230"},
                availableSlots=[
                    {"slotInventoryId": "98", "timeSlotStart": "1030", "timeSlotEnd": "1100"},
                    {"slotInventoryId": "99", "timeSlotStart": "1100", "timeSlotEnd": "1130"},
                    {"slotInventoryId": "100", "timeSlotStart": "1200", "timeSlotEnd": "1230"},
                ],
            ),
        }
        res = normalize_reservation(results, STAMP)
        self.assertEqual(res["assignedCheckInTime"]["value"], "12:00")
        self.assertEqual(res["availableEarlierCheckInSlots"], {
            "status": "available",
            "value": ["10:30", "11:00"],
            "source": ["wciSlot"],
        })
        self.assertEqual(res["cabinNumber"], {
            "status": "assigned",
            "value": "9102",
            "source": ["cruiseData.cabinLocation", "myCruise", "myCabin"],
        })
        self.assertEqual(res["cabinCategory"], {
            "status": "available",
            "value": "BR2",
            "source": ["cruiseData.cabinLocation", "myCabin"],
        })

if __name__ == "__main__":
    unittest.main()
