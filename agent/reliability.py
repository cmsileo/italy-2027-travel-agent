"""Reliability comparator: benchmarks free Python scraper (fast-flights) against SerpApi Google Flights."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent.models import EvaluatedItinerary


def _route_key(offer: dict[str, Any]) -> str:
    return (
        f"{offer['origin_airport']}→{offer['arrive_italy_airport']}/"
        f"{offer['depart_italy_airport']}→{offer['return_airport']} "
        f"({offer['depart_date']}..{offer['return_date']})"
    )


def _lowest_by_route(itineraries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    best: dict[str, dict[str, Any]] = {}
    for item in itineraries:
        offer = item["offer"]
        key = _route_key(offer)
        airfare = float(offer["airfare_total_usd"])
        if key not in best or airfare < float(best[key]["offer"]["airfare_total_usd"]):
            best[key] = item
    return best


def compare_serpapi_vs_scraper(
    serpapi_itineraries: list[EvaluatedItinerary],
    scraper_payload: dict[str, Any] | None,
    reliability_path: Path,
) -> dict[str, Any]:
    """Compare live SerpApi results against the most recent Python scraper snapshot."""
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    run_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    existing: dict[str, Any] = {"history": []}
    if reliability_path.exists():
        try:
            existing = json.loads(reliability_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            existing = {"history": []}

    serp_dicts = [i.to_dict() for i in serpapi_itineraries]
    serp_by_route = _lowest_by_route(serp_dicts)

    scraper_itins = (scraper_payload or {}).get("itineraries", [])
    scraper_by_route = _lowest_by_route(scraper_itins)
    scraper_ts = (scraper_payload or {}).get("generated_at", "Not run yet")
    scraper_stats = (scraper_payload or {}).get("scraper_stats", {})

    all_routes = sorted(set(serp_by_route.keys()) | set(scraper_by_route.keys()))
    rows: list[dict[str, Any]] = []
    abs_diffs: list[float] = []
    pct_diffs: list[float] = []
    matched_count = 0
    exact_or_close_count = 0

    for key in all_routes:
        s_item = serp_by_route.get(key)
        p_item = scraper_by_route.get(key)

        s_price = float(s_item["offer"]["airfare_total_usd"]) if s_item else None
        p_price = float(p_item["offer"]["airfare_total_usd"]) if p_item else None
        s_airline = s_item["offer"]["airline"] if s_item else None
        p_airline = p_item["offer"]["airline"] if p_item else None

        diff_usd: float | None = None
        diff_pct: float | None = None

        if s_price is not None and p_price is not None:
            matched_count += 1
            diff_usd = round(p_price - s_price, 2)
            diff_pct = round((diff_usd / max(s_price, 1.0)) * 100.0, 1)
            abs_diffs.append(abs(diff_usd))
            pct_diffs.append(abs(diff_pct))
            if abs(diff_usd) <= 15:
                verdict = "Exact Match"
                exact_or_close_count += 1
            elif abs(diff_pct) <= 4.0:
                verdict = "Close (<4%)"
                exact_or_close_count += 1
            else:
                verdict = "Price Drift"
        elif s_price is not None and p_price is None:
            verdict = "Scraper Missed"
        else:
            verdict = "Scraper Only"

        rows.append(
            {
                "route": key,
                "serpapi_airfare_usd": s_price,
                "serpapi_airline": s_airline,
                "scraper_airfare_usd": p_price,
                "scraper_airline": p_airline,
                "diff_usd": diff_usd,
                "diff_pct": diff_pct,
                "verdict": verdict,
            }
        )

    serp_route_count = len(serp_by_route)
    coverage_pct = round((matched_count / serp_route_count) * 100.0, 1) if serp_route_count else 0.0
    accuracy_pct = (
        round((exact_or_close_count / matched_count) * 100.0, 1) if matched_count else 0.0
    )
    avg_abs_diff = round(sum(abs_diffs) / len(abs_diffs), 2) if abs_diffs else None
    avg_pct_diff = round(sum(pct_diffs) / len(pct_diffs), 1) if pct_diffs else None

    summary = {
        "compared_at": now_str,
        "scraper_snapshot_at": scraper_ts,
        "serpapi_routes": serp_route_count,
        "scraper_routes": len(scraper_by_route),
        "matched_routes": matched_count,
        "coverage_pct": coverage_pct,
        "within_4pct_accuracy_pct": accuracy_pct,
        "avg_abs_diff_usd": avg_abs_diff,
        "avg_abs_diff_pct": avg_pct_diff,
        "scraper_fetch_success_rate_pct": scraper_stats.get("success_rate_pct"),
    }

    history = [h for h in existing.get("history", []) if h.get("date") != run_date]
    history.append(
        {
            "date": run_date,
            "compared_at": now_str,
            "matched_routes": matched_count,
            "serpapi_routes": serp_route_count,
            "coverage_pct": coverage_pct,
            "within_4pct_accuracy_pct": accuracy_pct,
            "avg_abs_diff_usd": avg_abs_diff,
            "avg_abs_diff_pct": avg_pct_diff,
        }
    )
    history.sort(key=lambda h: h["date"])
    history = history[-90:]

    report = {
        "summary": summary,
        "routes": rows,
        "history": history,
    }
    reliability_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report
