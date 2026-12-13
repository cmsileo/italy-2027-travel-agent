"""Flight search providers: SerpApi Google Flights, Amadeus Self-Service, and Baseline Simulator.

Supports both round-trip and open-jaw / multi-city routing (e.g., PHL→VCE / FCO→PHL).
"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from typing import Any

from agent.models import FlightOffer


def _http_json(
    url: str,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    timeout: int = 25,
) -> dict[str, Any]:
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _parse_iso_duration_minutes(iso_dur: str) -> int:
    """Parse ISO-8601 duration like 'PT10H25M' into total minutes."""
    if not iso_dur or not iso_dur.startswith("PT"):
        return 0
    s = iso_dur[2:]
    hours = 0
    minutes = 0
    if "H" in s:
        h_part, s = s.split("H", 1)
        hours = int(h_part or 0)
    if "M" in s:
        m_part = s.split("M", 1)[0]
        minutes = int(m_part or 0)
    return hours * 60 + minutes


def _google_flights_deeplink(
    origin: str,
    dest_in: str,
    depart_date: str,
    return_date: str,
    adults: int,
    children: int,
    dest_out: str | None = None,
) -> str:
    if dest_out and dest_out != dest_in:
        q = (
            f"Flights from {origin} to {dest_in} on {depart_date} "
            f"and from {dest_out} to {origin} on {return_date} "
            f"for {adults} adults and {children} children"
        )
    else:
        q = (
            f"Flights from {origin} to {dest_in} departing {depart_date} "
            f"returning {return_date} for {adults} adults and {children} children"
        )
    return "https://www.google.com/travel/flights?q=" + urllib.parse.quote(q)


def _get_route_pairs(config: dict[str, Any]) -> list[tuple[str, str]]:
    dests = config["destinations"]
    if dests.get("route_pairs"):
        return [(rp["in"], rp["out"]) for rp in dests["route_pairs"]]
    gateways = [g["code"] for g in dests["italy_gateways"]]
    return [(g, g) for g in gateways]


def _ordered_search_tasks(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Build deduplicated search tasks with flagged/favorite scenarios prioritized FIRST."""
    tasks: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str, str]] = set()

    # 1. Flagged / favorite scenarios always go first so they are monitored closely on every run
    for f in config.get("flagged_scenarios") or []:
        if not isinstance(f, dict):
            continue
        origin = (f.get("origin") or "").upper()
        dest_in = (f.get("arrive_italy") or "").upper()
        dest_out = (f.get("depart_italy") or dest_in).upper()
        depart_date = f.get("depart_date") or config["dates"]["candidate_date_pairs"][0]["depart"]
        return_date = f.get("return_date") or config["dates"]["candidate_date_pairs"][0]["return"]
        if not (origin and dest_in and dest_out):
            continue
        tup = (origin, dest_in, dest_out, depart_date, return_date)
        if tup in seen:
            continue
        seen.add(tup)
        tasks.append(
            {
                "origin": origin,
                "dest_in": dest_in,
                "dest_out": dest_out,
                "depart_date": depart_date,
                "return_date": return_date,
                "label": f.get("date_label") or f"{depart_date} → {return_date}",
                "is_flagged_route": True,
                "nonstop_only": bool(f.get("nonstop_only", False)),
            }
        )

    # 2. Standard hub × route_pair × date_pair matrix (primary dates first)
    hubs = [h["code"] for h in config["origin"]["hubs"]]
    route_pairs = _get_route_pairs(config)
    date_pairs = sorted(
        config["dates"]["candidate_date_pairs"],
        key=lambda d: (0 if d.get("is_primary") else 1),
    )
    for dp in date_pairs:
        depart_date = dp["depart"]
        return_date = dp["return"]
        label = dp.get("label", f"{depart_date} → {return_date}")
        for dest_in, dest_out in route_pairs:
            for origin in hubs:
                tup = (origin, dest_in, dest_out, depart_date, return_date)
                if tup in seen:
                    continue
                seen.add(tup)
                tasks.append(
                    {
                        "origin": origin,
                        "dest_in": dest_in,
                        "dest_out": dest_out,
                        "depart_date": depart_date,
                        "return_date": return_date,
                        "label": label,
                        "is_flagged_route": False,
                        "nonstop_only": False,
                    }
                )
    return tasks


class SerpApiProvider:
    """Live Google Flights search via SerpApi (supports round-trip & multi-city open-jaw)."""

    name = "serpapi_google_flights"

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def search(self, config: dict[str, Any]) -> list[FlightOffer]:
        offers: list[FlightOffer] = []
        travelers = config["travelers"]
        adults = int(travelers["adults"])
        children = int(travelers["children"])
        max_stops = int(config["preferences"].get("max_stops", 1))
        stops_param = min(max_stops + 1, 3)
        max_queries = int(
            os.environ.get("SERPAPI_MAX_QUERIES")
            or config.get("integrations", {}).get("serpapi_max_queries_per_run", 8)
        )
        queries_used = 0

        for task in _ordered_search_tasks(config):
            if queries_used >= max_queries:
                print(
                    f"[serpapi] Reached per-run query cap ({queries_used}/{max_queries}); "
                    "stopping to protect API limits."
                )
                return offers
            queries_used += 1
            origin = task["origin"]
            dest_in = task["dest_in"]
            dest_out = task["dest_out"]
            depart_date = task["depart_date"]
            return_date = task["return_date"]
            label = task["label"]
            is_oj = dest_in != dest_out
            is_flagged_route = task["is_flagged_route"]
            # Flagged nonstop routes query nonstop-specific results if requested; otherwise standard max_stops
            task_stops = 1 if task.get("nonstop_only") else stops_param

            if is_oj:
                multi_city = [
                    {"departure_id": origin, "arrival_id": dest_in, "date": depart_date},
                    {"departure_id": dest_out, "arrival_id": origin, "date": return_date},
                ]
                params = {
                    "engine": "google_flights",
                    "type": "3",  # Multi-city / open-jaw
                    "multi_city_json": json.dumps(multi_city),
                    "adults": adults,
                    "children": children,
                    "currency": "USD",
                    "hl": "en",
                    "stops": task_stops,
                    "api_key": self.api_key,
                }
            else:
                params = {
                    "engine": "google_flights",
                    "type": "1",  # Round-trip
                    "departure_id": origin,
                    "arrival_id": dest_in,
                    "outbound_date": depart_date,
                    "return_date": return_date,
                    "adults": adults,
                    "children": children,
                    "currency": "USD",
                    "hl": "en",
                    "stops": task_stops,
                    "api_key": self.api_key,
                }

            url = "https://serpapi.com/search.json?" + urllib.parse.urlencode(params)
            try:
                payload = _http_json(url)
            except urllib.error.HTTPError as exc:
                print(f"[serpapi] Skipping {origin}->{dest_in}/{dest_out} ({depart_date}): {exc}")
                if exc.code in (401, 403):
                    print("[serpapi] Auth/quota error (HTTP 401/403); aborting remaining queries.")
                    return offers
                continue
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                print(f"[serpapi] Skipping {origin}->{dest_in}/{dest_out} ({depart_date}): {exc}")
                continue

            # Capture deeper candidate pool (up to 5) on flagged routes for closer monitoring
            limit = 5 if is_flagged_route else 3
            candidates = (payload.get("best_flights") or []) + (
                payload.get("other_flights") or []
            )[:limit]
            for idx, item in enumerate(candidates[:limit]):
                price = item.get("price")
                if not price:
                    continue
                flights = item.get("flights") or []
                airlines = sorted({f.get("airline", "Multiple") for f in flights})
                layovers = item.get("layovers") or []
                layover_mins = [int(l.get("duration", 0)) for l in layovers if l.get("duration")]
                out_dur = int(item.get("total_duration", 560))
                out_stops = max(0, len(flights) - 1)

                offers.append(
                    FlightOffer(
                        offer_id=f"serp_{origin}_{dest_in}_{dest_out}_{depart_date}_{idx}",
                        provider=self.name,
                        is_simulated=False,
                        origin_airport=origin,
                        arrive_italy_airport=dest_in,
                        depart_italy_airport=dest_out,
                        return_airport=origin,
                        depart_date=depart_date,
                        return_date=return_date,
                        date_label=label,
                        airline=" / ".join(airlines[:2]) or "Airline",
                        is_open_jaw=is_oj,
                        outbound_stops=out_stops,
                        return_stops=out_stops,
                        outbound_duration_min=out_dur,
                        return_duration_min=int(out_dur * 1.12),
                        max_layover_min=max(layover_mins) if layover_mins else 0,
                        min_layover_min=min(layover_mins) if layover_mins else 0,
                        airfare_total_usd=round(float(price), 2),
                        fare_class=config["preferences"].get("cabin_class", "ECONOMY"),
                        bags_included=False,
                        booking_url=_google_flights_deeplink(
                            origin, dest_in, depart_date, return_date, adults, children, dest_out
                        ),
                        notes="Live Google Flights price via SerpApi."
                        + (" (Closely monitored flagged route)" if is_flagged_route else ""),
                    )
                )
        return offers


class AmadeusProvider:
    """Live flight search via Amadeus Self-Service Flight Offers API (supports open-jaw POST)."""

    name = "amadeus_api"

    def __init__(self, client_id: str, client_secret: str, env: str = "test") -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.base_url = (
            "https://api.amadeus.com"
            if env.lower() == "production"
            else "https://test.api.amadeus.com"
        )
        self._token: str | None = None

    def _authenticate(self) -> str:
        if self._token:
            return self._token
        body = urllib.parse.urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            }
        ).encode("utf-8")
        res = _http_json(
            f"{self.base_url}/v1/security/oauth2/token",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data=body,
        )
        self._token = res["access_token"]
        return self._token

    def search(self, config: dict[str, Any]) -> list[FlightOffer]:
        token = self._authenticate()
        offers: list[FlightOffer] = []
        travelers_cfg = config["travelers"]
        adults = int(travelers_cfg["adults"])
        children = int(travelers_cfg["children"])
        hubs = [h["code"] for h in config["origin"]["hubs"]]
        route_pairs = _get_route_pairs(config)
        date_pairs = config["dates"]["candidate_date_pairs"]
        max_stops = int(config["preferences"].get("max_stops", 1))
        cabin = config["preferences"].get("cabin_class", "ECONOMY")

        traveler_list = [{"id": str(i + 1), "travelerType": "ADULT"} for i in range(adults)] + [
            {"id": str(adults + j + 1), "travelerType": "CHILD"} for j in range(children)
        ]

        for dp in date_pairs:
            depart_date = dp["depart"]
            return_date = dp["return"]
            label = dp.get("label", f"{depart_date} → {return_date}")

            for origin in hubs:
                for dest_in, dest_out in route_pairs:
                    is_oj = dest_in != dest_out
                    body = {
                        "currencyCode": "USD",
                        "originDestinations": [
                            {
                                "id": "1",
                                "originLocationCode": origin,
                                "destinationLocationCode": dest_in,
                                "departureDateTimeRange": {"date": depart_date},
                            },
                            {
                                "id": "2",
                                "originLocationCode": dest_out,
                                "destinationLocationCode": origin,
                                "departureDateTimeRange": {"date": return_date},
                            },
                        ],
                        "travelers": traveler_list,
                        "sources": ["GDS"],
                        "searchCriteria": {
                            "maxFlightOffers": 3,
                            "flightFilters": {
                                "cabinRestrictions": [
                                    {
                                        "cabin": cabin,
                                        "coverage": "MOST_SEGMENTS",
                                        "originDestinationIds": ["1", "2"],
                                    }
                                ]
                            },
                        },
                    }
                    url = f"{self.base_url}/v2/shopping/flight-offers"
                    try:
                        payload = _http_json(
                            url,
                            headers={
                                "Authorization": f"Bearer {token}",
                                "Content-Type": "application/json",
                            },
                            data=json.dumps(body).encode("utf-8"),
                        )
                    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                        print(f"[amadeus] Skipping {origin}->{dest_in}/{dest_out} ({depart_date}): {exc}")
                        continue

                    dictionaries = payload.get("dictionaries", {}).get("carriers", {})
                    for idx, item in enumerate(payload.get("data", [])):
                        itins = item.get("itineraries") or []
                        if len(itins) < 2:
                            continue
                        out_segs = itins[0].get("segments", [])
                        ret_segs = itins[1].get("segments", [])
                        out_stops = max(0, len(out_segs) - 1)
                        ret_stops = max(0, len(ret_segs) - 1)
                        if out_stops > max_stops or ret_stops > max_stops:
                            continue

                        carriers = {
                            dictionaries.get(s.get("carrierCode", ""), s.get("carrierCode", ""))
                            for s in (out_segs + ret_segs)
                        }
                        total_usd = float(item["price"]["grandTotal"])

                        offers.append(
                            FlightOffer(
                                offer_id=f"amad_{origin}_{dest_in}_{dest_out}_{depart_date}_{idx}",
                                provider=self.name,
                                is_simulated=False,
                                origin_airport=origin,
                                arrive_italy_airport=dest_in,
                                depart_italy_airport=dest_out,
                                return_airport=origin,
                                depart_date=depart_date,
                                return_date=return_date,
                                date_label=label,
                                airline=" / ".join(sorted(carriers)[:2]),
                                is_open_jaw=is_oj,
                                outbound_stops=out_stops,
                                return_stops=ret_stops,
                                outbound_duration_min=_parse_iso_duration_minutes(
                                    itins[0].get("duration", "")
                                ),
                                return_duration_min=_parse_iso_duration_minutes(
                                    itins[1].get("duration", "")
                                ),
                                max_layover_min=110 if (out_stops or ret_stops) else 0,
                                min_layover_min=90 if (out_stops or ret_stops) else 0,
                                airfare_total_usd=round(total_usd, 2),
                                fare_class=cabin,
                                bags_included=False,
                                booking_url=_google_flights_deeplink(
                                    origin, dest_in, depart_date, return_date, adults, children, dest_out
                                ),
                                notes="Live Amadeus Flight Offers API price (all 4 travelers).",
                            )
                        )
        return offers


class BaselineSimulatorProvider:
    """Realistic June 2027 US-East-Coast → Venice/Rome baseline estimator for testing before API keys are added.

    Includes Allison's exact PHL→VCE / FCO→PHL American Airlines nonstop benchmark alongside
    cost-saving alternatives from PHL, MDT, BWI, and EWR.
    """

    name = "simulated_baseline"

    ROUTES: list[dict[str, Any]] = [
        # PHL — Allison's benchmark nonstop open-jaw + budget 1-stop / round-trip options
        {
            "origin": "PHL",
            "in": "VCE",
            "out": "FCO",
            "airline": "American Airlines (Benchmark Nonstop)",
            "stops": (0, 0),
            "dur": (500, 580),  # 8h 20m PHL->VCE, 9h 40m FCO->PHL (matches Allison's screenshot!)
            "layover": (0, 0),
            "pp_usd": 1035,
            "bags": False,
            "notes": "Matches Allison's doc benchmark: AA Nonstop PHL→VCE (7:35p–9:55a+1) & FCO→PHL (11:05a–2:45p).",
        },
        {
            "origin": "PHL",
            "in": "VCE",
            "out": "FCO",
            "airline": "Aer Lingus / Iberia (1-Stop Open-Jaw)",
            "stops": (1, 1),
            "dur": (690, 745),
            "layover": (105, 135),
            "pp_usd": 845,
            "bags": False,
            "notes": "1-stop via Dublin/Madrid; saves ~$700+ vs nonstop while still flying into VCE & out of FCO.",
        },
        {
            "origin": "PHL",
            "in": "FCO",
            "out": "FCO",
            "airline": "American Airlines (Round-Trip FCO)",
            "stops": (0, 0),
            "dur": (525, 580),
            "layover": (0, 0),
            "pp_usd": 950,
            "bags": False,
            "notes": "Nonstop RT to Rome, but requires a ~4h Frecciarossa train up to Venice after landing.",
        },
        {
            "origin": "PHL",
            "in": "MXP",
            "out": "FCO",
            "airline": "British Airways / Aer Lingus",
            "stops": (1, 1),
            "dur": (675, 735),
            "layover": (110, 140),
            "pp_usd": 810,
            "bags": False,
            "notes": "Fly into Milan + Frecciarossa to Venice (~3.5h), fly home from Rome.",
        },
        # MDT — Harrisburg (45-min drive, easiest terminal, 1-stop)
        {
            "origin": "MDT",
            "in": "VCE",
            "out": "FCO",
            "airline": "American / United (Open-Jaw)",
            "stops": (1, 1),
            "dur": (715, 780),
            "layover": (105, 140),
            "pp_usd": 1110,
            "bags": False,
            "notes": "Easy 45-min drive from Lancaster; connects through PHL, EWR, or ORD.",
        },
        {
            "origin": "MDT",
            "in": "FCO",
            "out": "FCO",
            "airline": "Delta / United (Round-Trip FCO)",
            "stops": (1, 1),
            "dur": (720, 775),
            "layover": (115, 150),
            "pp_usd": 1045,
            "bags": False,
            "notes": "Easy MDT departure, but adds 1 stop + Rome-to-Venice train on Day 2.",
        },
        # BWI — Baltimore (90-min drive + $12/day parking, strong 1-stop deals)
        {
            "origin": "BWI",
            "in": "VCE",
            "out": "FCO",
            "airline": "British Airways / Lufthansa (Open-Jaw)",
            "stops": (1, 1),
            "dur": (680, 740),
            "layover": (105, 135),
            "pp_usd": 835,
            "bags": False,
            "notes": "Strong open-jaw value from BWI + cheap $12/day long-term parking.",
        },
        {
            "origin": "BWI",
            "in": "BLQ",
            "out": "FCO",
            "airline": "British Airways (Open-Jaw via Bologna)",
            "stops": (1, 1),
            "dur": (675, 730),
            "layover": (100, 130),
            "pp_usd": 805,
            "bags": False,
            "notes": "Bologna is only 1h 30m by Frecciarossa from Venice; often undercuts VCE fares.",
        },
        {
            "origin": "BWI",
            "in": "FCO",
            "out": "FCO",
            "airline": "Icelandair / British Airways",
            "stops": (1, 1),
            "dur": (685, 745),
            "layover": (110, 150),
            "pp_usd": 785,
            "bags": False,
            "notes": "Lowest BWI airfare, though adds Rome→Venice train on arrival day.",
        },
        # EWR — Newark (higher effort, nonstop VCE/FCO/MXP options)
        {
            "origin": "EWR",
            "in": "VCE",
            "out": "FCO",
            "airline": "United Airlines (Nonstop Open-Jaw)",
            "stops": (0, 0),
            "dur": (510, 575),
            "layover": (0, 0),
            "pp_usd": 935,
            "bags": False,
            "notes": "Nonstop United into Venice & home from Rome; compare savings vs Newark effort.",
        },
        {
            "origin": "EWR",
            "in": "MXP",
            "out": "FCO",
            "airline": "United / ITA Airways (Nonstop Open-Jaw)",
            "stops": (0, 0),
            "dur": (505, 575),
            "layover": (0, 0),
            "pp_usd": 875,
            "bags": False,
            "notes": "Nonstop into Milan + train to Venice, nonstop home from Rome.",
        },
        {
            "origin": "EWR",
            "in": "MXP",
            "out": "MXP",
            "airline": "Emirates (Nonstop Round-Trip MXP)",
            "stops": (0, 0),
            "dur": (500, 555),
            "layover": (0, 0),
            "pp_usd": 745,
            "bags": True,
            "notes": "Lowest nonstop airfare + checked bags included, but requires Milan↔Venice/Rome trains.",
        },
    ]

    def search(self, config: dict[str, Any]) -> list[FlightOffer]:
        offers: list[FlightOffer] = []
        travelers = config["travelers"]
        adults = int(travelers["adults"])
        children = int(travelers["children"])
        pax_multiplier = adults + children * 0.92
        allowed_hubs = {h["code"] for h in config["origin"]["hubs"]}
        allowed_gateways = {g["code"] for g in config["destinations"]["italy_gateways"]}
        allow_open_jaw = bool(config["destinations"].get("allow_open_jaw", True))
        date_pairs = config["dates"]["candidate_date_pairs"]
        today_seed = date.today().isoformat()

        for dp_idx, dp in enumerate(date_pairs):
            depart_date = dp["depart"]
            return_date = dp["return"]
            label = dp.get("label", f"{depart_date} → {return_date}")

            # Slight pricing difference for Sat/Fri shifts vs Sun-Thu exact itinerary
            day_shift_factor = 1.0 if dp.get("is_primary") else (1.03 if dp_idx == 1 else 0.97)

            for r_idx, route in enumerate(self.ROUTES):
                if route["origin"] not in allowed_hubs:
                    continue
                if route["in"] not in allowed_gateways or route["out"] not in allowed_gateways:
                    continue
                is_oj = route["in"] != route["out"]
                if is_oj and not allow_open_jaw:
                    continue

                digest = hashlib.sha256(
                    f"{today_seed}:{route['origin']}:{route['in']}:{route['out']}:{depart_date}".encode()
                ).hexdigest()
                jitter = ((int(digest[:4], 16) % 70) - 35) / 1000.0
                total_usd = round(route["pp_usd"] * pax_multiplier * day_shift_factor * (1 + jitter), 2)

                offers.append(
                    FlightOffer(
                        offer_id=f"sim_{route['origin']}_{route['in']}_{route['out']}_{dp_idx}_{r_idx}",
                        provider=self.name,
                        is_simulated=True,
                        origin_airport=route["origin"],
                        arrive_italy_airport=route["in"],
                        depart_italy_airport=route["out"],
                        return_airport=route["origin"],
                        depart_date=depart_date,
                        return_date=return_date,
                        date_label=label,
                        airline=route["airline"],
                        is_open_jaw=is_oj,
                        outbound_stops=route["stops"][0],
                        return_stops=route["stops"][1],
                        outbound_duration_min=route["dur"][0],
                        return_duration_min=route["dur"][1],
                        max_layover_min=route["layover"][1],
                        min_layover_min=route["layover"][0],
                        airfare_total_usd=total_usd,
                        fare_class=config["preferences"].get("cabin_class", "ECONOMY"),
                        bags_included=bool(route["bags"]),
                        booking_url=_google_flights_deeplink(
                            route["origin"],
                            route["in"],
                            depart_date,
                            return_date,
                            adults,
                            children,
                            dest_out=route["out"] if is_oj else None,
                        ),
                        notes=route["notes"],
                    )
                )
        return offers


class FastFlightsScraperProvider:
    """Free open-source Google Flights scraper using Playwright headless Chromium + fast-flights URL builder."""

    name = "python_playwright_flights"

    def __init__(self) -> None:
        self.stats: dict[str, Any] = {
            "queries_attempted": 0,
            "queries_succeeded": 0,
            "queries_failed": 0,
            "success_rate_pct": 0.0,
            "errors": [],
        }

    def search(self, config: dict[str, Any]) -> list[FlightOffer]:
        import re
        import time

        try:
            import fast_flights
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            msg = f"Playwright or fast-flights not installed: {exc}"
            print(f"[scraper] {msg}")
            self.stats["errors"].append(msg)
            return []

        offers: list[FlightOffer] = []
        travelers = config["travelers"]
        adults = int(travelers["adults"])
        children = int(travelers["children"])
        max_stops = int(config["preferences"].get("max_stops", 1))
        max_queries = int(
            os.environ.get("SCRAPER_MAX_QUERIES")
            or config.get("integrations", {}).get("scraper_max_queries_per_run", 8)
        )

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 1440, "height": 900},
                locale="en-US",
                timezone_id="America/New_York",
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
            )
            page = context.new_page()

            try:
                for task in _ordered_search_tasks(config):
                    if self.stats["queries_attempted"] >= max_queries:
                        break
                    self.stats["queries_attempted"] += 1
                    origin = task["origin"]
                    dest_in = task["dest_in"]
                    dest_out = task["dest_out"]
                    depart_date = task["depart_date"]
                    return_date = task["return_date"]
                    label = task["label"]
                    is_oj = dest_in != dest_out
                    is_flagged_route = task["is_flagged_route"]
                    task_max_stops = 0 if task.get("nonstop_only") else max_stops

                    q = fast_flights.create_query(
                        flights=[
                            fast_flights.FlightQuery(
                                date=depart_date,
                                from_airport=origin,
                                to_airport=dest_in,
                                max_stops=task_max_stops,
                            ),
                            fast_flights.FlightQuery(
                                date=return_date,
                                from_airport=dest_out,
                                to_airport=origin,
                                max_stops=task_max_stops,
                            ),
                        ],
                        seat=config["preferences"].get("cabin_class", "economy").lower(),
                        trip="multi-city" if is_oj else "round-trip",
                        passengers=fast_flights.Passengers(adults=adults, children=children),
                        language="en-US",
                        currency="USD",
                        max_stops=task_max_stops,
                    )
                    url = q.url()

                    try:
                        page.goto(url, wait_until="domcontentloaded", timeout=25000)
                        # Handle EU/US Google consent screen if shown
                        for btn_label in ("Reject all", "Accept all"):
                            consent_btn = page.locator(f"button:has-text('{btn_label}')").first
                            if consent_btn.is_visible(timeout=1200):
                                consent_btn.click()
                                page.wait_for_load_state("domcontentloaded", timeout=10000)
                                break

                        # Respect anti-bot/CAPTCHA gates — never attempt to bypass
                        page_url = page.url.lower()
                        title_lower = (page.title() or "").lower()
                        if "sorry" in page_url or "captcha" in title_lower or "unusual traffic" in title_lower:
                            err = f"{origin}->{dest_in}/{dest_out}: Blocked by Google anti-bot check"
                            print(f"[scraper] {err}")
                            self.stats["queries_failed"] += 1
                            self.stats["errors"].append(err)
                            return offers

                        # Wait for rendered flight cards
                        try:
                            page.wait_for_selector("li.pIav2d, [role='listitem'] [aria-label*='US dollars']", timeout=14000)
                        except Exception:
                            page.wait_for_timeout(3000)

                        parsed_items = self._extract_flights_from_page(page, re)
                    except Exception as exc:
                        err = f"{origin}->{dest_in}/{dest_out} ({depart_date}): {type(exc).__name__}: {exc}"
                        print(f"[scraper] Error on {err}")
                        self.stats["queries_failed"] += 1
                        self.stats["errors"].append(err[:180])
                        time.sleep(2.0)
                        continue

                    if not parsed_items:
                        self.stats["queries_failed"] += 1
                        self.stats["errors"].append(
                            f"{origin}->{dest_in}/{dest_out} ({depart_date}): 0 flight cards parsed"
                        )
                        time.sleep(1.5)
                        continue

                    self.stats["queries_succeeded"] += 1
                    limit = 5 if is_flagged_route else 3
                    for idx, item in enumerate(parsed_items[:limit]):
                        offers.append(
                            FlightOffer(
                                offer_id=f"pw_{origin}_{dest_in}_{dest_out}_{depart_date}_{idx}",
                                provider=self.name,
                                is_simulated=False,
                                origin_airport=origin,
                                arrive_italy_airport=dest_in,
                                depart_italy_airport=dest_out,
                                return_airport=origin,
                                depart_date=depart_date,
                                return_date=return_date,
                                date_label=label,
                                airline=item["airline"],
                                is_open_jaw=is_oj,
                                outbound_stops=item["stops"],
                                return_stops=item["stops"],
                                outbound_duration_min=item["duration_min"],
                                return_duration_min=int(item["duration_min"] * 1.12),
                                max_layover_min=item["max_layover_min"],
                                min_layover_min=item["min_layover_min"],
                                airfare_total_usd=round(float(item["price"]), 2),
                                fare_class=config["preferences"].get("cabin_class", "ECONOMY"),
                                bags_included=False,
                                booking_url=_google_flights_deeplink(
                                    origin, dest_in, depart_date, return_date, adults, children, dest_out
                                ),
                                notes="Live price via free Playwright Google Flights scraper."
                                + (" (Closely monitored flagged route)" if is_flagged_route else ""),
                            )
                        )
                    time.sleep(2.0)
            finally:
                browser.close()

        attempted = self.stats["queries_attempted"]
        self.stats["success_rate_pct"] = (
            round((self.stats["queries_succeeded"] / attempted) * 100.0, 1) if attempted else 0.0
        )
        print(
            f"[scraper] Completed {self.stats['queries_succeeded']}/{attempted} routes "
            f"({self.stats['success_rate_pct']}% success rate)."
        )
        return offers

    @staticmethod
    def _extract_flights_from_page(page: Any, re_mod: Any) -> list[dict[str, Any]]:
        """Extract flight price, airline, stops, duration, and layover from rendered Google Flights cards."""
        items: list[dict[str, Any]] = []
        cards = page.locator("li.pIav2d")
        count = min(cards.count(), 12)

        def parse_hm(text: str) -> int:
            h_m = re_mod.search(r"(\d+)\s*hr", text, re_mod.I)
            m_m = re_mod.search(r"(\d+)\s*min", text, re_mod.I)
            return (int(h_m.group(1)) * 60 if h_m else 0) + (int(m_m.group(1)) if m_m else 0)

        for i in range(count):
            card = cards.nth(i)
            # Google Flights puts a rich structured aria-label on the inner flight summary element
            aria = ""
            try:
                aria_el = card.locator("[aria-label*='US dollars'], [aria-label*='flight with']").first
                if aria_el.count() > 0:
                    aria = aria_el.get_attribute("aria-label") or ""
            except Exception:
                pass
            text = ""
            try:
                text = card.inner_text(timeout=2000) or ""
            except Exception:
                continue

            blob = f"{aria}\n{text}"

            # Price in USD (e.g. "From 3472 US dollars" or "$3,472")
            price = None
            m_aria_price = re_mod.search(r"(\d[\d,]*)\s+US dollars", aria, re_mod.I)
            if m_aria_price:
                price = float(m_aria_price.group(1).replace(",", ""))
            else:
                m_txt_price = re_mod.search(r"\$(\d[\d,]*)", text)
                if m_txt_price:
                    price = float(m_txt_price.group(1).replace(",", ""))
            if not price or price < 200:
                continue

            # Airline
            airline = "Airline"
            m_air = re_mod.search(r"flight with ([^.]+?)\.", aria, re_mod.I)
            if m_air:
                airline = m_air.group(1).strip()
            else:
                lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
                for ln in lines[1:5]:
                    if not re_mod.search(r"(\$|hr|min|stop|nonstop|kg CO2|AM|PM)", ln, re_mod.I):
                        airline = ln
                        break

            # Stops
            if re_mod.search(r"\bnonstop\b", blob, re_mod.I):
                stops = 0
            else:
                m_stops = re_mod.search(r"(\d+)\s+stop", blob, re_mod.I)
                stops = int(m_stops.group(1)) if m_stops else 1

            # Total duration
            m_dur = re_mod.search(r"Total duration\s+([^.]+)", aria, re_mod.I)
            dur_min = parse_hm(m_dur.group(1)) if m_dur else parse_hm(text)
            if dur_min < 200:
                dur_min = 560

            # Layover duration(s)
            layover_mins: list[int] = []
            for m_lay in re_mod.finditer(r"(\d+\s*hr(?:\s*\d+\s*min)?|\d+\s*min)\s+layover", aria, re_mod.I):
                mins = parse_hm(m_lay.group(1))
                if mins > 0:
                    layover_mins.append(mins)
            if not layover_mins and stops > 0:
                for m_lay2 in re_mod.finditer(r"(\d+\s*hr(?:\s*\d+\s*min)?)\s+[A-Z]{3}", text):
                    mins = parse_hm(m_lay2.group(1))
                    if 20 <= mins <= 720:
                        layover_mins.append(mins)

            items.append(
                {
                    "price": price,
                    "airline": airline,
                    "stops": stops,
                    "duration_min": dur_min,
                    "min_layover_min": min(layover_mins) if layover_mins else (105 if stops else 0),
                    "max_layover_min": max(layover_mins) if layover_mins else (120 if stops else 0),
                }
            )

        items.sort(key=lambda x: x["price"])
        return items


def get_provider(
    config: dict[str, Any],
    mode: str | None = None,
) -> SerpApiProvider | AmadeusProvider | FastFlightsScraperProvider | BaselineSimulatorProvider:
    """Select the best configured flight search provider from CLI mode or environment variables."""
    requested = (
        mode
        or os.environ.get("FLIGHT_PROVIDER")
        or config.get("integrations", {}).get("provider", "auto")
    ).lower()

    if requested in ("scraper", "fast_flights", "python_fast_flights"):
        return FastFlightsScraperProvider()

    serpapi_key = os.environ.get("SERPAPI_API_KEY", "").strip()
    amadeus_id = os.environ.get("AMADEUS_CLIENT_ID", "").strip()
    amadeus_secret = os.environ.get("AMADEUS_CLIENT_SECRET", "").strip()
    amadeus_env = os.environ.get("AMADEUS_ENV", "test").strip()

    if requested == "serpapi" and serpapi_key:
        return SerpApiProvider(serpapi_key)
    if requested == "amadeus" and amadeus_id and amadeus_secret:
        return AmadeusProvider(amadeus_id, amadeus_secret, env=amadeus_env)
    if requested == "auto":
        if serpapi_key:
            return SerpApiProvider(serpapi_key)
        if amadeus_id and amadeus_secret:
            return AmadeusProvider(amadeus_id, amadeus_secret, env=amadeus_env)

    return BaselineSimulatorProvider()
