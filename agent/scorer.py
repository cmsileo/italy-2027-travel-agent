"""Door-to-door cost calculator and family-friendliness scoring engine."""

from __future__ import annotations

from datetime import date
from typing import Any

from agent.models import EvaluatedItinerary, FlightOffer


def _days_between(start_iso: str, end_iso: str) -> int:
    d1 = date.fromisoformat(start_iso)
    d2 = date.fromisoformat(end_iso)
    return max(1, (d2 - d1).days)


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def evaluate_offers(
    offers: list[FlightOffer],
    config: dict[str, Any],
) -> list[EvaluatedItinerary]:
    """Combine flight offers with Lancaster PA ground transport and direction-aware Italy rail legs, then rank."""
    if not offers:
        return []

    hubs_by_code = {h["code"]: h for h in config["origin"]["hubs"]}
    gateways_by_code = {g["code"]: g for g in config["destinations"]["italy_gateways"]}
    primary_in = config["destinations"].get("primary_arrival_airport", "VCE")
    primary_out = config["destinations"].get("primary_departure_airport", "FCO")
    primary_dates = {
        (dp["depart"], dp["return"])
        for dp in config["dates"]["candidate_date_pairs"]
        if dp.get("is_primary")
    }

    prefs = config["preferences"]
    travelers = config["travelers"]
    total_pax = int(travelers["adults"]) + int(travelers["children"])

    checked_bags = int(prefs.get("checked_bags_total", 2))
    bag_fee_per_bag_rt = float(prefs.get("estimated_bag_fee_if_basic_usd", 150))
    target_usd = float(prefs.get("target_door_to_door_usd", 4600))
    alert_usd = float(prefs.get("alert_door_to_door_usd", 4000))
    min_layover = int(prefs.get("min_layover_minutes", 75))
    max_layover = int(prefs.get("max_layover_minutes", 240))
    weights = prefs.get("scoring_weights", {"price": 0.55, "family_comfort": 0.45})
    w_price = float(weights.get("price", 0.55))
    w_comfort = float(weights.get("family_comfort", 0.45))

    raw_items: list[dict[str, Any]] = []

    for offer in offers:
        hub = hubs_by_code.get(offer.origin_airport)
        if not hub:
            continue

        trip_days = _days_between(offer.depart_date, offer.return_date)
        parking_days = trip_days + 1

        # Pick best Lancaster PA ground option for this hub
        best_ground: dict[str, Any] | None = None
        best_ground_utility = float("-inf")
        for g_opt in hub["ground_options"]:
            g_cost = float(g_opt["fixed_cost_usd"]) + float(g_opt["daily_parking_usd"]) * parking_days
            utility = (
                -g_cost
                + float(g_opt.get("kid_friendly_bonus", 0)) * 12
                - float(g_opt["one_way_minutes"]) * 0.6
            )
            if utility > best_ground_utility:
                best_ground_utility = utility
                best_ground = {
                    **g_opt,
                    "computed_cost_usd": round(g_cost, 2),
                }

        assert best_ground is not None

        # Direction-aware Italy rail/transfer estimate:
        # Inbound: arrival airport -> Venice Airbnb
        # Outbound: Rome -> departure airport
        gw_in = gateways_by_code.get(offer.arrive_italy_airport, {})
        gw_out = gateways_by_code.get(offer.depart_italy_airport, {})

        rail_in_cost = float(
            gw_in.get("rail_to_venice_usd", gw_in.get("rail_transfer_to_target_usd", 70))
        )
        rail_in_min = int(
            gw_in.get("rail_to_venice_min", gw_in.get("rail_transfer_minutes", 45))
        )
        rail_out_cost = float(
            gw_out.get("rail_from_rome_usd", gw_out.get("rail_transfer_to_target_usd", 60))
        )
        rail_out_min = int(
            gw_out.get("rail_from_rome_min", gw_out.get("rail_transfer_minutes", 40))
        )

        italy_rail_cost = round(rail_in_cost + rail_out_cost, 2)
        italy_rail_notes = (
            f"Arrival ({offer.arrive_italy_airport}→Venice): ${rail_in_cost:.0f} (~{rail_in_min}m); "
            f"Departure (Rome→{offer.depart_italy_airport}): ${rail_out_cost:.0f} (~{rail_out_min}m)."
        )

        bag_fee = 0.0 if offer.bags_included else round(checked_bags * bag_fee_per_bag_rt, 2)
        door_to_door_total = round(
            offer.airfare_total_usd + best_ground["computed_cost_usd"] + italy_rail_cost + bag_fee,
            2,
        )

        # Airport buffer (120 min international check-in) + ground + flight + Italy transfer
        out_d2d_min = best_ground["one_way_minutes"] + 120 + offer.outbound_duration_min + rail_in_min
        ret_d2d_min = rail_out_min + 120 + offer.return_duration_min + best_ground["one_way_minutes"]

        # Family comfort score (0-100) tailored for kids ages 6 & 9
        comfort = 100.0
        comfort -= float(hub.get("effort_penalty_score", 10))
        comfort += float(best_ground.get("kid_friendly_bonus", 0))
        comfort -= (offer.outbound_stops + offer.return_stops) * 14.0
        if offer.outbound_stops == 0 and offer.return_stops == 0:
            comfort += 8.0
        if offer.min_layover_min > 0 and offer.min_layover_min < min_layover:
            comfort -= 15.0
        if offer.max_layover_min > max_layover:
            comfort -= 10.0

        # Reward exact gateway match (VCE in / FCO out) — avoids long post-flight train with jet-lagged kids!
        exact_gateways = (
            offer.arrive_italy_airport == primary_in and offer.depart_italy_airport == primary_out
        )
        if exact_gateways:
            comfort += 6.0
        else:
            # Extra train fatigue penalty if arrival or departure rail transfer > 90 min
            if rail_in_min > 90:
                comfort -= (rail_in_min - 90) / 15.0
            if rail_out_min > 90:
                comfort -= (rail_out_min - 90) / 15.0

        # Penalize very long door-to-door travel days (> 12h = 720 min)
        avg_d2d = (out_d2d_min + ret_d2d_min) / 2.0
        if avg_d2d > 720:
            comfort -= (avg_d2d - 720) / 18.0

        is_exact_dates = (offer.depart_date, offer.return_date) in primary_dates
        if not is_exact_dates and primary_dates:
            comfort -= 4.0  # Slight penalty for needing to adjust booked Airbnbs/tours

        comfort = round(_clamp(comfort), 1)

        raw_items.append(
            {
                "offer": offer,
                "trip_days": trip_days,
                "ground": best_ground,
                "italy_rail_cost": italy_rail_cost,
                "italy_rail_min": rail_in_min + rail_out_min,
                "italy_rail_notes": italy_rail_notes,
                "bag_fee": bag_fee,
                "door_to_door_total": door_to_door_total,
                "out_d2d_min": out_d2d_min,
                "ret_d2d_min": ret_d2d_min,
                "comfort": comfort,
                "exact_gateways": exact_gateways,
                "is_exact_dates": is_exact_dates,
            }
        )

    totals = [item["door_to_door_total"] for item in raw_items]
    min_total = min(totals)
    max_total = max(totals)
    spread = max(max_total - min_total, 400.0)

    evaluated: list[EvaluatedItinerary] = []
    for item in raw_items:
        offer: FlightOffer = item["offer"]
        total = item["door_to_door_total"]
        comfort = item["comfort"]

        rel_price_score = 100.0 - ((total - min_total) / spread) * 60.0
        budget_bonus = _clamp(((target_usd - total) / max(target_usd, 1.0)) * 120.0, -25.0, 25.0)
        price_score = round(_clamp(rel_price_score + budget_bonus), 1)
        overall_score = round(price_score * w_price + comfort * w_comfort, 1)

        rec, reason, timing_meta = _compute_buy_timing(
            offer=offer,
            door_to_door_total=total,
            comfort=comfort,
            total_pax=total_pax,
            target_usd=target_usd,
            alert_usd=alert_usd,
        )

        s_key = (
            f"{offer.origin_airport}->{offer.arrive_italy_airport}/"
            f"{offer.depart_italy_airport}->{offer.return_airport}|"
            f"{offer.depart_date}|{offer.return_date}|{offer.airline}"
        )
        flagged_list = config.get("flagged_scenarios") or []
        is_flagged = any(
            (f.get("key") == s_key)
            or (
                f.get("origin") == offer.origin_airport
                and f.get("arrive_italy") == offer.arrive_italy_airport
                and f.get("depart_italy") == offer.depart_italy_airport
                and (not f.get("airline") or f.get("airline").lower() in offer.airline.lower())
            )
            for f in flagged_list
            if isinstance(f, dict)
        )

        badges: list[str] = []
        if is_flagged:
            badges.append("⭐ Flagged")
        if item["is_exact_dates"]:
            badges.append("Exact Dates (Jun 6–17)")
        if item["exact_gateways"]:
            badges.append("Exact VCE→FCO Match")
        if offer.outbound_stops == 0 and offer.return_stops == 0:
            badges.append("Nonstop")
        if offer.is_open_jaw:
            badges.append("Open-Jaw")
        if item["ground"]["mode"] == "train":
            badges.append("Amtrak from Lancaster")
        if offer.bags_included:
            badges.append("Bags Included")
        if offer.origin_airport == "EWR":
            badges.append("Higher Effort Hub")
        elif offer.origin_airport == "MDT":
            badges.append("45m Drive")

        evaluated.append(
            EvaluatedItinerary(
                itinerary_id=f"itin_{offer.offer_id}",
                rank=0,
                offer=offer,
                trip_days=item["trip_days"],
                us_ground_mode=item["ground"]["mode"],
                us_ground_label=item["ground"]["label"],
                us_ground_cost_usd=item["ground"]["computed_cost_usd"],
                us_ground_one_way_min=int(item["ground"]["one_way_minutes"]),
                us_ground_notes=item["ground"].get("notes", ""),
                italy_rail_cost_usd=item["italy_rail_cost"],
                italy_rail_min=item["italy_rail_min"],
                italy_rail_notes=item["italy_rail_notes"],
                estimated_bag_fee_usd=item["bag_fee"],
                door_to_door_total_usd=total,
                per_person_avg_usd=round(total / max(total_pax, 1), 2),
                outbound_door_to_door_min=item["out_d2d_min"],
                return_door_to_door_min=item["ret_d2d_min"],
                price_score=price_score,
                family_comfort_score=comfort,
                overall_score=overall_score,
                recommendation=rec,
                recommendation_reason=reason,
                badges=badges,
                buy_timing=timing_meta,
                is_flagged=is_flagged,
                scenario_key=s_key,
            )
        )

    evaluated.sort(key=lambda x: (-x.overall_score, x.door_to_door_total_usd))
    for idx, itin in enumerate(evaluated, start=1):
        itin.rank = idx

    return evaluated


def _compute_buy_timing(
    offer: FlightOffer,
    door_to_door_total: float,
    comfort: float,
    total_pax: int,
    target_usd: float,
    alert_usd: float,
) -> tuple[str, str, dict[str, Any]]:
    """Evaluate Buy Now vs. Wait using historical June US-East-Coast → Italy fare trends,
    flight-date seasonality, days until departure, and 4-seat family inventory risk."""
    from datetime import timedelta

    today = date.today()
    dep_dt = date.fromisoformat(offer.depart_date)
    ret_dt = date.fromisoformat(offer.return_date)
    days_out = (dep_dt - today).days

    # 1. Historical June US-East-Coast → Italy airfare benchmarks (per-person RT/open-jaw USD)
    # Based on historical Google Flights / Expedia / Hopper summer transatlantic curves:
    is_nonstop = offer.outbound_stops == 0 and offer.return_stops == 0
    if is_nonstop:
        hist_low_pp, hist_typical_pp, hist_high_pp = 920.0, 1150.0, 1450.0
    else:
        hist_low_pp, hist_typical_pp, hist_high_pp = 700.0, 910.0, 1180.0

    # Flight-date seasonality adjustments (June ramp-up as US schools let out)
    date_notes: list[str] = []
    season_mult = 1.0
    if dep_dt.month == 6 and dep_dt.day <= 10:
        season_mult *= 0.94  # Early June is ~6-12% cheaper than peak late June/July
        date_notes.append("Early June depart (avoids mid-June school-out surge)")
    elif dep_dt.month == 6 and dep_dt.day >= 15:
        season_mult *= 1.08
        date_notes.append("Mid/Late June peak summer window (+8% seasonal premium)")

    # Day-of-week effect: Tue/Wed/Thu travel saves vs Fri/Sat/Sun
    if dep_dt.weekday() in (4, 5, 6):  # Fri, Sat, Sun
        season_mult *= 1.03
        date_notes.append(f"{dep_dt.strftime('%a')} outbound (slight weekend premium)")
    else:
        season_mult *= 0.96
        date_notes.append(f"{dep_dt.strftime('%a')} outbound (cheaper midweek depart)")

    if ret_dt.weekday() in (1, 2, 3):  # Tue, Wed, Thu
        season_mult *= 0.96
        date_notes.append(f"{ret_dt.strftime('%a')} return (midweek savings)")

    # Effective passenger multiplier (children ~92% of adult fare internationally)
    pax_factor = max(total_pax - 0.16, 1.0) if total_pax >= 4 else float(total_pax)
    hist_low_4 = round(hist_low_pp * pax_factor * season_mult)
    hist_typ_4 = round(hist_typical_pp * pax_factor * season_mult)
    hist_high_4 = round(hist_high_pp * pax_factor * season_mult)

    airfare = float(offer.airfare_total_usd)
    pct_vs_typ = round(((airfare - hist_typ_4) / max(hist_typ_4, 1)) * 100.0, 1)

    if airfare <= hist_low_4:
        vs_hist = f"Below Historical June Low ({pct_vs_typ:+.0f}% vs ${hist_typ_4:,} typical)"
    elif airfare <= hist_typ_4 * 0.95:
        vs_hist = f"Below Historical Avg ({pct_vs_typ:+.0f}% vs ${hist_typ_4:,} typical)"
    elif airfare <= hist_typ_4 * 1.08:
        vs_hist = f"Near Historical Avg ({pct_vs_typ:+.0f}% vs ${hist_typ_4:,} typical)"
    else:
        vs_hist = f"Above Historical Avg ({pct_vs_typ:+.0f}% vs ${hist_typ_4:,} typical)"

    # 2. Optimal purchase window for a family of 4 (need 4 seats in same fare bucket)
    # Historical sweet spot for June US→Europe: 75–125 days before departure
    win_start = dep_dt - timedelta(days=125)
    win_end = dep_dt - timedelta(days=75)
    best_buy_window = f"{win_start.strftime('%b %-d')} – {win_end.strftime('%b %-d, %Y')} (75–125d out)"

    if days_out > 135:
        phase = f"Early Window ({days_out}d out — winter sales usually drop fares in Feb–Mar)"
    elif days_out >= 75:
        phase = f"Prime Booking Window ({days_out}d out — historical lowest-fare sweet spot)"
    elif days_out >= 40:
        phase = f"Late Window ({days_out}d out — 4-seat family buckets tighten rapidly)"
    else:
        phase = f"Last-Minute ({days_out}d out — prices typically climb from here)"

    # 3. Synthesize Buy Now vs. Wait decision
    if (airfare <= hist_low_4 and comfort >= 50) or (door_to_door_total <= alert_usd and comfort >= 65):
        rec = "STRONG BUY"
        reason = (
            f"Buy now: airfare (${airfare:,.0f}) is already at/below historical June lows "
            f"(${hist_low_4:,} for 4) — rare to beat even during the {win_start.strftime('%b')}–{win_end.strftime('%b')} sweet spot."
        )
    elif days_out < 45:
        rec = "BUY NOW"
        reason = (
            f"Buy now: only {days_out} days until departure; summer 4-seat inventory rises sharply inside 45 days."
        )
    elif airfare <= hist_typ_4 * 0.94 and door_to_door_total <= target_usd and comfort >= 55:
        rec = "BUY NOW"
        reason = (
            f"Buy now: {abs(pct_vs_typ):.0f}% below typical June fares (${hist_typ_4:,}) and under your "
            f"${target_usd:,.0f} door-to-door target; good lock-in for 4 seats together."
        )
    elif days_out <= 125 and airfare <= hist_typ_4 * 1.03 and door_to_door_total <= target_usd * 1.05:
        rec = "BUY NOW"
        reason = (
            f"Buy now: you are in the prime booking window ({days_out}d out) and priced near historical average "
            f"(${hist_typ_4:,}); lock in 4 seats before spring price hikes."
        )
    elif airfare <= hist_typ_4 * 1.08 or door_to_door_total <= target_usd * 1.08:
        rec = "WATCH (WAIT)"
        reason = (
            f"Wait & watch: {vs_hist}. At {days_out}d out, historical US→Italy June fares typically dip "
            f"during {win_start.strftime('%b %-d')}–{win_end.strftime('%b %-d, %Y')} (best day to book: Sun/Tue sales)."
        )
    else:
        rec = "WAIT"
        reason = (
            f"Wait: {vs_hist}. Airlines typically hold high June fares {days_out}d out; "
            f"target buying between {win_start.strftime('%b %-d')} and {win_end.strftime('%b %-d, %Y')} when winter/spring Europe sales launch."
        )

    timing_meta = {
        "days_until_departure": days_out,
        "booking_phase": phase,
        "best_buy_window": best_buy_window,
        "historical_low_airfare_4pax": hist_low_4,
        "historical_typical_airfare_4pax": hist_typ_4,
        "historical_high_airfare_4pax": hist_high_4,
        "pct_vs_historical_typical": pct_vs_typ,
        "vs_historical_label": vs_hist,
        "flight_date_seasonality": " • ".join(date_notes),
    }
    return rec, reason, timing_meta


def route_history_key(offer: FlightOffer) -> str:
    """Stable route key for tracking per-scenario price history across days."""
    return (
        f"{offer.origin_airport}->{offer.arrive_italy_airport}/"
        f"{offer.depart_italy_airport}->{offer.return_airport}|"
        f"{offer.depart_date}|{offer.return_date}"
    )


def attach_price_history(
    itineraries: list[EvaluatedItinerary],
    route_history: dict[str, list[dict[str, Any]]],
    run_date: str,
) -> dict[str, list[dict[str, Any]]]:
    """Update per-route price history and attach price_trend summary to every scenario."""
    # Record today's lowest door-to-door total per route
    today_min_by_route: dict[str, tuple[float, float]] = {}
    for itin in itineraries:
        key = route_history_key(itin.offer)
        d2d = float(itin.door_to_door_total_usd)
        air = float(itin.offer.airfare_total_usd)
        if key not in today_min_by_route or d2d < today_min_by_route[key][0]:
            today_min_by_route[key] = (d2d, air)

    for key, (d2d, air) in today_min_by_route.items():
        pts = [p for p in route_history.get(key, []) if p.get("date") != run_date]
        pts.append({"date": run_date, "d2d_usd": round(d2d, 2), "airfare_usd": round(air, 2)})
        pts.sort(key=lambda p: p["date"])
        route_history[key] = pts[-90:]

    # Attach trend metadata to each scenario
    for itin in itineraries:
        key = route_history_key(itin.offer)
        pts = route_history.get(key, [])
        d2d = float(itin.door_to_door_total_usd)
        if not pts:
            itin.price_trend = {
                "status": "Baseline (Day 1)",
                "tracked_days": 1,
                "min_seen_usd": d2d,
                "max_seen_usd": d2d,
                "delta_from_min_usd": 0.0,
                "delta_from_prev_usd": None,
                "summary": f"Baseline day 1 (${d2d:,.0f})",
                "points": [{"date": run_date, "d2d_usd": d2d}],
            }
            continue

        min_seen = min(float(p["d2d_usd"]) for p in pts)
        max_seen = max(float(p["d2d_usd"]) for p in pts)
        delta_min = round(d2d - min_seen, 2)
        prev_delta: float | None = None
        if len(pts) >= 2:
            prev_delta = round(d2d - float(pts[-2]["d2d_usd"]), 2)

        if len(pts) == 1:
            status = "Baseline (Day 1)"
            summary = f"Day 1 baseline (${min_seen:,.0f})"
        elif delta_min <= 10:
            if prev_delta is not None and prev_delta <= -25:
                status = f"New Low (Down ${abs(prev_delta):,.0f})"
                summary = f"New {len(pts)}d low! Down ${abs(prev_delta):,.0f} (range ${min_seen:,.0f}–${max_seen:,.0f})"
            else:
                status = "At Tracked Low"
                summary = f"At {len(pts)}d low (${min_seen:,.0f}; high ${max_seen:,.0f})"
        elif prev_delta is not None and prev_delta <= -25:
            status = f"Down ${abs(prev_delta):,.0f}"
            summary = f"Down ${abs(prev_delta):,.0f} today (${delta_min:,.0f} above {len(pts)}d low ${min_seen:,.0f})"
        elif prev_delta is not None and prev_delta >= 25:
            status = f"Up ${prev_delta:,.0f}"
            summary = f"Up ${prev_delta:,.0f} today (low ${min_seen:,.0f} / high ${max_seen:,.0f})"
        else:
            status = "Steady"
            summary = f"Steady over {len(pts)}d (low ${min_seen:,.0f} / high ${max_seen:,.0f})"

        itin.price_trend = {
            "status": status,
            "tracked_days": len(pts),
            "min_seen_usd": round(min_seen, 2),
            "max_seen_usd": round(max_seen, 2),
            "delta_from_min_usd": delta_min,
            "delta_from_prev_usd": prev_delta,
            "summary": summary,
            "points": pts[-14:],
        }

    return route_history
