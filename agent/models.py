"""Data models for flight offers, ground transport legs, and scored itineraries."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class FlightOffer:
    """Raw flight offer returned by a search provider for all travelers combined."""

    offer_id: str
    provider: str
    is_simulated: bool
    origin_airport: str
    arrive_italy_airport: str
    depart_italy_airport: str
    return_airport: str
    depart_date: str
    return_date: str
    date_label: str
    airline: str
    is_open_jaw: bool
    outbound_stops: int
    return_stops: int
    outbound_duration_min: int
    return_duration_min: int
    max_layover_min: int
    min_layover_min: int
    airfare_total_usd: float  # Total for all travelers (2 adults + 2 kids)
    fare_class: str = "Economy"
    bags_included: bool = False
    booking_url: str = ""
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class EvaluatedItinerary:
    """Complete door-to-door itinerary from Lancaster, PA to Italy and back."""

    itinerary_id: str
    rank: int
    offer: FlightOffer
    trip_days: int
    us_ground_mode: str
    us_ground_label: str
    us_ground_cost_usd: float
    us_ground_one_way_min: int
    us_ground_notes: str
    italy_rail_cost_usd: float
    italy_rail_min: int
    italy_rail_notes: str
    estimated_bag_fee_usd: float
    door_to_door_total_usd: float
    per_person_avg_usd: float
    outbound_door_to_door_min: int
    return_door_to_door_min: int
    price_score: float
    family_comfort_score: float
    overall_score: float
    recommendation: str  # "STRONG BUY" | "BUY NOW" | "WATCH (WAIT)" | "WAIT"
    recommendation_reason: str
    badges: list[str] = field(default_factory=list)
    price_trend: dict[str, Any] = field(default_factory=dict)
    buy_timing: dict[str, Any] = field(default_factory=dict)
    is_flagged: bool = False
    scenario_key: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        return data
