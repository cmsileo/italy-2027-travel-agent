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
        hubs = [h["code"] for h in config["origin"]["hubs"]]
        route_pairs = _get_route_pairs(config)
        date_pairs = sorted(
            config["dates"]["candidate_date_pairs"],
            key=lambda d: (0 if d.get("is_primary") else 1),
        )
        max_stops = int(config["preferences"].get("max_stops", 1))
        stops_param = min(max_stops + 1, 3)
        max_queries = int(
            os.environ.get("SERPAPI_MAX_QUERIES")
            or config.get("integrations", {}).get("serpapi_max_queries_per_run", 8)
        )
        queries_used = 0

        for dp in date_pairs:
            depart_date = dp["depart"]
            return_date = dp["return"]
            label = dp.get("label", f"{depart_date} → {return_date}")

            for dest_in, dest_out in route_pairs:
                for origin in hubs:
                    if queries_used >= max_queries:
                        print(
                            f"[serpapi] Reached per-run query cap ({queries_used}/{max_queries}); "
                            "stopping to protect API limits."
                        )
                        return offers
                    queries_used += 1
                    is_oj = dest_in != dest_out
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
                            "stops": stops_param,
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
                            "stops": stops_param,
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

                    candidates = (payload.get("best_flights") or []) + (
                        payload.get("other_flights") or []
                    )[:2]
                    for idx, item in enumerate(candidates[:3]):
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
                                notes="Live Google Flights price via SerpApi.",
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
    """Free open-source Google Flights scraper via `fast-flights` (no API key needed)."""

    name = "python_fast_flights"

    def __init__(self) -> None:
        self.stats: dict[str, Any] = {
            "queries_attempted": 0,
            "queries_succeeded": 0,
            "queries_failed": 0,
            "success_rate_pct": 0.0,
            "errors": [],
        }

    def search(self, config: dict[str, Any]) -> list[FlightOffer]:
        import time

        try:
            import fast_flights
        except ImportError as exc:
            msg = f"fast-flights package not installed: {exc}"
            print(f"[scraper] {msg}")
            self.stats["errors"].append(msg)
            return []

        offers: list[FlightOffer] = []
        travelers = config["travelers"]
        adults = int(travelers["adults"])
        children = int(travelers["children"])
        hubs = [h["code"] for h in config["origin"]["hubs"]]
        route_pairs = _get_route_pairs(config)
        date_pairs = sorted(
            config["dates"]["candidate_date_pairs"],
            key=lambda d: (0 if d.get("is_primary") else 1),
        )
        max_stops = int(config["preferences"].get("max_stops", 1))
        max_queries = int(
            os.environ.get("SCRAPER_MAX_QUERIES")
            or config.get("integrations", {}).get("scraper_max_queries_per_run", 8)
        )

        # Match the same primary routes SerpApi checks so comparisons are apples-to-apples
        for dp in date_pairs:
            depart_date = dp["depart"]
            return_date = dp["return"]
            label = dp.get("label", f"{depart_date} → {return_date}")

            for dest_in, dest_out in route_pairs:
                for origin in hubs:
                    if self.stats["queries_attempted"] >= max_queries:
                        break
                    self.stats["queries_attempted"] += 1
                    is_oj = dest_in != dest_out

                    try:
                        q = fast_flights.create_query(
                            flights=[
                                fast_flights.FlightQuery(
                                    date=depart_date,
                                    from_airport=origin,
                                    to_airport=dest_in,
                                    max_stops=max_stops,
                                ),
                                fast_flights.FlightQuery(
                                    date=return_date,
                                    from_airport=dest_out,
                                    to_airport=origin,
                                    max_stops=max_stops,
                                ),
                            ],
                            seat=config["preferences"].get("cabin_class", "economy").lower(),
                            trip="multi-city" if is_oj else "round-trip",
                            passengers=fast_flights.Passengers(adults=adults, children=children),
                            language="en-US",
                            currency="USD",
                            max_stops=max_stops,
                        )
                        html = fast_flights.fetch_flights_html(q)
                        parsed_items = self._safe_parse_html(html)
                    except Exception as exc:
                        err = f"{origin}->{dest_in}/{dest_out} ({depart_date}): {type(exc).__name__}: {exc}"
                        print(f"[scraper] Error on {err}")
                        self.stats["queries_failed"] += 1
                        self.stats["errors"].append(err[:180])
                        time.sleep(1.5)
                        continue

                    if not parsed_items:
                        self.stats["queries_failed"] += 1
                        self.stats["errors"].append(
                            f"{origin}->{dest_in}/{dest_out} ({depart_date}): 0 results returned"
                        )
                        time.sleep(1.2)
                        continue

                    self.stats["queries_succeeded"] += 1
                    for idx, item in enumerate(parsed_items[:3]):
                        price = item["price"]
                        if not price or price <= 0:
                            continue
                        airlines = item["airlines"]
                        out_stops = item["stops"]
                        out_dur = item["duration_min"]
                        layover_mins = item["layover_mins"]

                        offers.append(
                            FlightOffer(
                                offer_id=f"ff_{origin}_{dest_in}_{dest_out}_{depart_date}_{idx}",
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
                                max_layover_min=max(layover_mins) if layover_mins else (120 if out_stops else 0),
                                min_layover_min=min(layover_mins) if layover_mins else (95 if out_stops else 0),
                                airfare_total_usd=round(float(price), 2),
                                fare_class=config["preferences"].get("cabin_class", "ECONOMY"),
                                bags_included=False,
                                booking_url=_google_flights_deeplink(
                                    origin, dest_in, depart_date, return_date, adults, children, dest_out
                                ),
                                notes="Live price via free Python fast-flights scraper.",
                            )
                        )
                    time.sleep(1.5)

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
    def _safe_parse_html(html: str) -> list[dict[str, Any]]:
        """Defensively parse Google Flights `script.ds:1` JSON without crashing on missing optional fields."""
        from selectolax.lexbor import LexborHTMLParser

        parser = LexborHTMLParser(html)
        script = parser.css_first(r"script.ds\:1")
        if script is None:
            return []
        js = script.text()
        if "data:" not in js:
            return []
        data = js.split("data:", 1)[1].rsplit(",", 1)[0]
        if data.endswith("errorHasStatus: true"):
            return []
        payload = json.loads(data)

        # Google Flights stores "best flights" in payload[2][0] and "other flights" in payload[3][0]
        raw_groups: list[Any] = []
        for idx in (2, 3):
            if isinstance(payload, list) and len(payload) > idx and isinstance(payload[idx], list):
                if payload[idx] and isinstance(payload[idx][0], list):
                    raw_groups.extend(payload[idx][0])

        parsed: list[dict[str, Any]] = []
        for k in raw_groups:
            try:
                if not isinstance(k, list) or len(k) < 2:
                    continue
                flight = k[0]
                price_block = k[1]
                # Price sits at k[1][0][1]
                price = None
                if (
                    isinstance(price_block, list)
                    and price_block
                    and isinstance(price_block[0], list)
                    and len(price_block[0]) > 1
                ):
                    price = price_block[0][1]
                if not isinstance(price, (int, float)) or price <= 0:
                    continue

                airlines = flight[1] if isinstance(flight, list) and len(flight) > 1 and isinstance(flight[1], list) else []
                segs = flight[2] if isinstance(flight, list) and len(flight) > 2 and isinstance(flight[2], list) else []
                stops = max(0, len(segs) - 1)

                # Total outbound duration: flight[9] if present, else sum of segment durations
                dur_min = 0
                if isinstance(flight, list) and len(flight) > 9 and isinstance(flight[9], int):
                    dur_min = flight[9]
                if not dur_min:
                    dur_min = sum(
                        int(s[11]) for s in segs if isinstance(s, list) and len(s) > 11 and isinstance(s[11], int)
                    ) or 560

                # Compute layover durations from consecutive segment arrival/departure times
                layover_mins: list[int] = []
                for s_i in range(len(segs) - 1):
                    try:
                        arr = segs[s_i][10] or []
                        dep = segs[s_i + 1][8] or []
                        arr_h = arr[0] if len(arr) > 0 and arr[0] is not None else 0
                        arr_m = arr[1] if len(arr) > 1 and arr[1] is not None else 0
                        dep_h = dep[0] if len(dep) > 0 and dep[0] is not None else 0
                        dep_m = dep[1] if len(dep) > 1 and dep[1] is not None else 0
                        diff = (dep_h * 60 + dep_m) - (arr_h * 60 + arr_m)
                        if diff < 0:
                            diff += 24 * 60
                        if 20 <= diff <= 900:
                            layover_mins.append(diff)
                    except Exception:
                        pass

                parsed.append(
                    {
                        "price": float(price),
                        "airlines": [str(a) for a in airlines if a],
                        "stops": stops,
                        "duration_min": dur_min,
                        "layover_mins": layover_mins,
                    }
                )
            except Exception:
                continue

        # Sort cheapest first
        parsed.sort(key=lambda x: x["price"])
        return parsed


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
