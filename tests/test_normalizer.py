"""Redacted synthetic fixture tests for normalizer.py."""

import unittest

from msc_client import ENVIRONMENTS
from normalizer import (
    decode_html,
    fmt_day_iso,
    fmt_hhmm,
    normalize_all,
    normalize_daily_program,
    normalize_excursions,
    normalize_milestones,
    normalize_ports,
    normalize_theaters,
    normalize_venues,
    resolve_img,
)

IMG_BASE = ENVIRONMENTS["ashore"]["imageBase"]


def ok(data: dict) -> dict:
    return {"ok": True, "status": 200, "data": data}


class NormalizerTests(unittest.TestCase):
    def test_html_and_time_helpers(self):
        self.assertEqual(decode_html("<p>Live&nbsp;Jazz<br/>Deck 7 &amp; Bar</p>"), "Live Jazz\nDeck 7 & Bar")
        self.assertEqual(fmt_day_iso("20260601160000"), "2026-06-01")
        self.assertEqual(fmt_hhmm("20260601163000"), "16:30")
        self.assertEqual(resolve_img("/img/a.jpg", IMG_BASE), f"{IMG_BASE}/img/a.jpg")
        self.assertEqual(resolve_img("https://example.com/a.jpg", IMG_BASE), "https://example.com/a.jpg")

    def test_ports_and_milestones(self):
        itin = {
            "ports": [
                {
                    "cruiseDay": "1",
                    "date": "20260601000000",
                    "portCode": "MIA",
                    "name": "Miami",
                    "countryDescription": "United States",
                    "seaday": False,
                    "departureTime": "20260601160000",
                    "terminalName": "Terminal 10",
                },
                {
                    "cruiseDay": "2",
                    "date": "20260602000000",
                    "portCode": "",
                    "name": "At Sea",
                    "seaday": True,
                },
            ]
        }
        ports = normalize_ports(itin, IMG_BASE)
        self.assertEqual(len(ports), 2)
        self.assertEqual(ports[0]["departureHHMM"], "16:00")
        self.assertTrue(ports[1]["isSeaDay"])

        pa = {
            "personalAgenda": [
                {
                    "day": "20260601",
                    "items": [{"title-key": "embarkation", "startTime": "20260601120000", "locked": True}],
                }
            ]
        }
        milestones = normalize_milestones(pa, {p["dayKey"]: p for p in ports})
        self.assertEqual(len(milestones), 1)
        self.assertEqual(milestones[0]["title"], "Embarkation — Miami")
        self.assertEqual(milestones[0]["location"], "Terminal 10")
        self.assertEqual(milestones[0]["timeHHMM"], "12:00")

    def test_daily_program_sorting_and_categories(self):
        ports = [{"dayKey": "20260601", "dateIso": "2026-06-01", "cruiseDay": 1, "name": "Miami", "portCode": "MIA", "isSeaDay": False, "arrivalHHMM": "", "departureHHMM": "16:00", "aboardHHMM": ""}]
        dp = {
            "dailies": [
                {
                    "day": "20260601",
                    "dayTheme": "Casual",
                    "items": [
                        {
                            "id": "b",
                            "title": "Evening Show",
                            "startTime": "20260601200000",
                            "endTime": "20260601210000",
                            "emotionalCategory": 6,
                            "location": {"description": "Theatre", "deck": 6},
                        },
                        {
                            "id": "a",
                            "title": "Sailaway Party",
                            "startTime": "20260601160000",
                            "endTime": "20260601170000",
                            "emotionalCategory": 7,
                            "highlighted": True,
                            "location": {"description": "Pool Deck", "deck": 15},
                        },
                    ],
                }
            ]
        }
        dc = {"emotionals": [{"id": 6, "name": "Entertainment"}, {"id": 7, "name": "Music"}]}
        days, acts, cats = normalize_daily_program(dp, dc, ports, IMG_BASE)
        self.assertEqual(days[0]["dayTheme"], "Casual")
        self.assertEqual(days[0]["activityCount"], 2)
        self.assertEqual([a["title"] for a in acts], ["Sailaway Party", "Evening Show"])
        self.assertEqual([c["name"] for c in cats], ["Entertainment", "Music"])

    def test_venues_deduping_and_poi_summary_enrichment(self):
        results = {
            "poiSummary": ok(
                {
                    "locations": [
                        {
                            "mapId": "M1",
                            "desc": "Sky Lounge",
                            "openingTime": [{"start": "20260601170000", "end": "20260601230000", "opennow": True}],
                        }
                    ]
                }
            ),
            "poi_BRLN": ok(
                {
                    "cards": [
                        {"id": "1", "description": "Panoramic bar", "location": {"description": "Sky Lounge", "deck": 18, "mapId": "M1"}},
                        {"id": "2", "description": "Duplicate", "location": {"description": "Sky Lounge", "deck": 18, "mapId": "M1"}},
                    ]
                }
            ),
            "rest_TH": ok(
                {
                    "restaurants": [
                        {
                            "restaurantId": "R1",
                            "name": "Butcher's Cut",
                            "location": {"deck": 7},
                            "menu": [{"title": "Dinner", "mediaGallery": [{"resourceURL": "/menus/dinner.jpg"}]}],
                        }
                    ]
                }
            ),
            "casino": ok(
                {
                    "name": "Grand Casino",
                    "location": {"id": "c1", "deck": 7},
                    "times": [{"name": "Tables", "ranges": [{"start": "20260601180000", "end": "20260601235900"}]}],
                    "tog": [{"name": "Blackjack"}],
                }
            ),
        }
        venues = normalize_venues(results, IMG_BASE)
        by_name = {v["name"]: v for v in venues}
        self.assertEqual(set(by_name), {"Butcher's Cut", "Grand Casino", "Sky Lounge"})
        self.assertEqual(by_name["Sky Lounge"]["openingHours"][0]["startTime"], "17:00")
        self.assertEqual(by_name["Butcher's Cut"]["menus"][0]["pages"], [f"{IMG_BASE}/menus/dinner.jpg"])
        self.assertEqual(by_name["Grand Casino"]["games"], ["Blackjack"])

    def test_theaters_excursions_and_normalize_all_summary(self):
        results = {
            "itinerary": ok({"shipName": "MSC World America", "durationNight": 7, "departureDate": "20270201000000", "arrivalDate": "20270208000000"}),
            "myCruise": ok({"cruiseId": "WA20270201123456", "cabin": "G00000"}),
            "theaters": ok({"theaters": [{"id": "T1", "location": {"description": "World Theatre", "deck": 6}, "events": [{"name": "Show A"}]}]}),
            "excursions": ok({"excursions": [{"no": "EX1", "name": "Reef Snorkel", "portCode": "CZM", "duration": "180"}]}),
        }
        out = normalize_all(results, {"mode": "ashore"}, ENVIRONMENTS["ashore"])
        self.assertEqual(out["cruise"]["shipCode"], "WA")
        self.assertEqual(out["cruise"]["deckMapPdf"], "https://service.msccruises.com/images/shipmap/pdfs/wa_en-us.pdf")
        self.assertEqual(out["stats"]["theaterShowsCount"], 1)
        self.assertEqual(out["stats"]["excursionsCount"], 1)
        self.assertEqual(normalize_theaters(results, IMG_BASE)[0]["events"][0]["name"], "Show A")
        self.assertEqual(normalize_excursions(results, IMG_BASE)[0]["durationMin"], 180)


if __name__ == "__main__":
    unittest.main()
