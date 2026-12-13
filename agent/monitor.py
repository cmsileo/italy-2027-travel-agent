"""Main monitoring CLI: fetches offers, scores door-to-door itineraries, updates JSON/Markdown, and optionally syncs to Google Docs."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent.models import EvaluatedItinerary
from agent.providers import get_provider
from agent.scorer import attach_price_history, evaluate_offers

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT_DIR / "config" / "trip.json"
DATA_DIR = ROOT_DIR / "data"
DASHBOARD_DATA_DIR = ROOT_DIR / "dashboard" / "data"


def _fmt_duration(minutes: int) -> str:
    h, m = divmod(int(minutes), 60)
    return f"{h}h {m:02d}m"


def generate_markdown_report(
    config: dict[str, Any],
    itineraries: list[EvaluatedItinerary],
    provider_name: str,
    is_simulated: bool,
    run_timestamp: str,
) -> str:
    """Render a clean family-friendly Markdown digest for Google Docs or email."""
    travelers = config["travelers"]
    adults = travelers["adults"]
    children = travelers["children"]
    ages = ", ".join(str(a) for a in travelers.get("child_ages", []))
    target_usd = config["preferences"]["target_door_to_door_usd"]
    alert_usd = config["preferences"]["alert_door_to_door_usd"]

    mode_banner = (
        "> **Mode: Baseline Simulator (Demo Data)** — Add a free Amadeus or SerpApi key "
        "to switch to live daily airline pricing.\n"
        if is_simulated
        else f"> **Mode: Live Pricing ({provider_name})**\n"
    )

    lines: list[str] = [
        f"# {config['trip_name']} — Flight & Transport Monitor",
        "",
        f"**Last Updated:** {run_timestamp}  ",
        f"**Origin:** {config['origin']['city']} (comparing PHL, MDT, BWI, EWR)  ",
        f"**Travelers:** {adults} Adults + {children} Kids (ages {ages})  ",
        f"**Budget Target:** ${target_usd:,.0f} total door-to-door (Alert under ${alert_usd:,.0f})",
        "",
        mode_banner,
    ]

    if not itineraries:
        lines.append("No matching itineraries found for the current filters.")
        return "\n".join(lines)

    best_overall = itineraries[0]
    cheapest = min(itineraries, key=lambda x: x.door_to_door_total_usd)
    most_comfortable = max(itineraries, key=lambda x: x.family_comfort_score)

    lines.extend(
        [
            "## Quick Summary for the Family",
            "",
            f"- **Best Overall Value:** [{best_overall.offer.origin_airport} → {best_overall.offer.arrive_italy_airport}"
            + (
                f" / {best_overall.offer.depart_italy_airport} → {best_overall.offer.return_airport}"
                if best_overall.offer.is_open_jaw
                else ""
            )
            + f"]({best_overall.offer.booking_url}) on **{best_overall.offer.airline}** ({best_overall.offer.depart_date} to {best_overall.offer.return_date}) — "
            f"**${best_overall.door_to_door_total_usd:,.0f}** door-to-door "
            f"({best_overall.price_trend.get('summary', 'Day 1 baseline')}) — **{best_overall.recommendation}**",
            f"- **Lowest Door-to-Door Cost:** [{cheapest.offer.origin_airport} → {cheapest.offer.arrive_italy_airport}]({cheapest.offer.booking_url}) "
            f"on **{cheapest.offer.airline}** — **${cheapest.door_to_door_total_usd:,.0f}** (${cheapest.per_person_avg_usd:,.0f}/person) — **{cheapest.recommendation}**",
            f"- **Easiest with Kids (Ages {ages}):** [{most_comfortable.offer.origin_airport} → {most_comfortable.offer.arrive_italy_airport}]({most_comfortable.offer.booking_url}) "
            f"via {most_comfortable.us_ground_label} — Comfort **{most_comfortable.family_comfort_score}/100** "
            f"(${most_comfortable.door_to_door_total_usd:,.0f}) — **{most_comfortable.recommendation}**",
            "",
            "## Top 10 Door-to-Door Options (Ranked by Value + Family Comfort)",
            "",
            "| Rank | Route (Flights Link) | Dates | Airline | Stops | Total Door-to-Door | Price History | Buy / Wait |",
            "|---:|---|---|---|---|---:|---|---|",
        ]
    )

    for itin in itineraries[:10]:
        o = itin.offer
        route = (
            f"{o.origin_airport}→{o.arrive_italy_airport} / {o.depart_italy_airport}→{o.return_airport}"
            if o.is_open_jaw
            else f"{o.origin_airport}↔{o.arrive_italy_airport}"
        )
        stops = "Nonstop" if (o.outbound_stops == 0 and o.return_stops == 0) else f"{o.outbound_stops} stop"
        hist_summary = itin.price_trend.get("summary", "Day 1 baseline")
        lines.append(
            f"| #{itin.rank} | [**{route}**]({o.booking_url}) | {o.depart_date} – {o.return_date} | {o.airline} | "
            f"{stops} | **${itin.door_to_door_total_usd:,.0f}** | "
            f"{hist_summary} | **{itin.recommendation}** |"
        )

    lines.extend(
        [
            "",
            "## Best Option by Departure Hub (from Lancaster, PA)",
            "",
        ]
    )

    seen_hubs: set[str] = set()
    for hub_cfg in config["origin"]["hubs"]:
        code = hub_cfg["code"]
        hub_matches = [i for i in itineraries if i.offer.origin_airport == code]
        if not hub_matches or code in seen_hubs:
            continue
        seen_hubs.add(code)
        top = hub_matches[0]
        o = top.offer
        lines.extend(
            [
                f"### {hub_cfg['name']}",
                f"- **Best Pick:** {o.airline} ({o.origin_airport} → {o.arrive_italy_airport}"
                + (f", return {o.depart_italy_airport}" if o.is_open_jaw else "")
                + f") | {o.depart_date} to {o.return_date}",
                f"- **Door-to-Door Breakdown:** Airfare ${o.airfare_total_usd:,.0f} + "
                f"Lancaster Ground ${top.us_ground_cost_usd:,.0f} ({top.us_ground_label}) + "
                f"Italy Rail ${top.italy_rail_cost_usd:,.0f} + "
                f"Est. Bags ${top.estimated_bag_fee_usd:,.0f} = **${top.door_to_door_total_usd:,.0f}**",
                f"- **Travel Time (Door-to-Door):** Outbound {_fmt_duration(top.outbound_door_to_door_min)} | "
                f"Return {_fmt_duration(top.return_door_to_door_min)}",
                f"- **Guidance:** {top.recommendation} — {top.recommendation_reason}",
                "",
            ]
        )

    return "\n".join(lines)


def update_history(
    history_path: Path,
    itineraries: list[EvaluatedItinerary],
    run_date: str,
    is_simulated: bool,
) -> list[dict[str, Any]]:
    """Append daily best door-to-door price per hub to history.json."""
    history: list[dict[str, Any]] = []
    if history_path.exists():
        try:
            history = json.loads(history_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            history = []

    if not itineraries:
        return history

    by_hub: dict[str, float] = {}
    for itin in itineraries:
        hub = itin.offer.origin_airport
        if hub not in by_hub or itin.door_to_door_total_usd < by_hub[hub]:
            by_hub[hub] = itin.door_to_door_total_usd

    entry = {
        "date": run_date,
        "is_simulated": is_simulated,
        "best_overall_usd": itineraries[0].door_to_door_total_usd,
        "lowest_total_usd": min(i.door_to_door_total_usd for i in itineraries),
        "by_hub": by_hub,
    }

    # Replace existing entry for the same date if re-run on the same day
    history = [h for h in history if h.get("date") != run_date]
    history.append(entry)
    history.sort(key=lambda h: h["date"])
    # Keep last 180 days
    history = history[-180:]
    history_path.write_text(json.dumps(history, indent=2), encoding="utf-8")
    return history


from agent.gdocs_sync import push_to_google_doc
from agent.reliability import compare_serpapi_vs_scraper


def run_monitor(
    config_path: Path = DEFAULT_CONFIG_PATH,
    mode: str | None = None,
) -> dict[str, Any]:
    config = json.loads(config_path.read_text(encoding="utf-8"))
    provider = get_provider(config, mode=mode)
    now = datetime.now(timezone.utc)
    run_timestamp = now.strftime("%Y-%m-%d %H:%M UTC")
    run_date = now.strftime("%Y-%m-%d")

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    DASHBOARD_DATA_DIR.mkdir(parents=True, exist_ok=True)

    # Analyst-only mode: run Gemini 4 AI Fare Analyst on existing deals.json (0 SerpApi credits!)
    if mode == "analyst":
        from agent.analyst import run_ai_fare_analyst

        deals_file = DATA_DIR / "deals.json"
        if not deals_file.exists():
            print("[analyst] No deals.json found; nothing to analyze.")
            return {}
        deals_payload = json.loads(deals_file.read_text(encoding="utf-8"))
        rh_path = DATA_DIR / "route_history.json"
        rh = json.loads(rh_path.read_text(encoding="utf-8")) if rh_path.exists() else {}
        ai_briefing = run_ai_fare_analyst(
            deals_payload,
            rh,
            output_paths=[DATA_DIR / "ai_briefing.json", DASHBOARD_DATA_DIR / "ai_briefing.json"],
        )
        if ai_briefing:
            deals_payload["ai_briefing"] = ai_briefing
            deals_file.write_text(json.dumps(deals_payload, indent=2), encoding="utf-8")
            (DASHBOARD_DATA_DIR / "deals.json").write_text(
                json.dumps(deals_payload, indent=2), encoding="utf-8"
            )
            doc_id = os.environ.get("GOOGLE_DOC_ID") or config.get("integrations", {}).get("google_doc_id", "")
            itinerary_url = os.environ.get("ITINERARY_DOC_URL", "")
            if doc_id:
                push_to_google_doc(doc_id, deals_payload, itinerary_doc_url=itinerary_url)
        return deals_payload

    print(f"[monitor] Running with provider: {provider.name}")
    offers = provider.search(config)
    itineraries = evaluate_offers(offers, config)
    is_simulated = all(i.offer.is_simulated for i in itineraries) if itineraries else True

    # Load per-route price history
    route_hist_path = DATA_DIR / "route_history.json"
    route_history: dict[str, list[dict[str, Any]]] = {}
    if route_hist_path.exists():
        try:
            route_history = json.loads(route_hist_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            route_history = {}

    if itineraries and not is_simulated:
        route_history = attach_price_history(itineraries, route_history, run_date)
        route_hist_path.write_text(json.dumps(route_history, indent=2), encoding="utf-8")
    elif itineraries:
        # Attach read-only trend for simulated runs without polluting live route_history.json
        attach_price_history(itineraries, dict(route_history), run_date)

    # Free Python scraper mode: write dedicated scraper_latest.json without overwriting SerpApi deals.json
    if provider.name in ("python_fast_flights", "python_playwright_flights"):
        scraper_payload = {
            "generated_at": run_timestamp,
            "provider": provider.name,
            "scraper_stats": getattr(provider, "stats", {}),
            "summary": {
                "total_options_evaluated": len(itineraries),
                "best_overall_usd": itineraries[0].door_to_door_total_usd if itineraries else None,
                "lowest_total_usd": (
                    min(i.door_to_door_total_usd for i in itineraries) if itineraries else None
                ),
            },
            "itineraries": [i.to_dict() for i in itineraries],
        }
        (DATA_DIR / "scraper_latest.json").write_text(
            json.dumps(scraper_payload, indent=2), encoding="utf-8"
        )
        (DASHBOARD_DATA_DIR / "scraper_latest.json").write_text(
            json.dumps(scraper_payload, indent=2), encoding="utf-8"
        )
        # Also refresh reliability comparison if we already have a SerpApi deals.json snapshot
        deals_file = DATA_DIR / "deals.json"
        if deals_file.exists():
            try:
                existing_deals = json.loads(deals_file.read_text(encoding="utf-8"))
                if not existing_deals.get("is_simulated") and existing_deals.get("itineraries"):
                    from agent.models import FlightOffer

                    serp_itins = [
                        EvaluatedItinerary(
                            **{**item, "offer": FlightOffer(**item["offer"])}
                        )
                        for item in existing_deals["itineraries"]
                    ]
                    rel = compare_serpapi_vs_scraper(
                        serp_itins, scraper_payload, DATA_DIR / "reliability.json"
                    )
                    (DASHBOARD_DATA_DIR / "reliability.json").write_text(
                        json.dumps(rel, indent=2), encoding="utf-8"
                    )
            except Exception as exc:
                print(f"[reliability] Skipping scraper-side comparison: {exc}")

        best_val = scraper_payload["summary"]["best_overall_usd"]
        best_str = f"${best_val:,.0f}" if best_val is not None else "N/A"
        print(
            f"[scraper] Saved {len(itineraries)} door-to-door itineraries to scraper_latest.json. "
            f"Best overall: {best_str}"
        )
        return scraper_payload

    history = update_history(DATA_DIR / "history.json", itineraries, run_date, is_simulated)
    report_md = generate_markdown_report(config, itineraries, provider.name, is_simulated, run_timestamp)

    deals_payload = {
        "generated_at": run_timestamp,
        "provider": provider.name,
        "is_simulated": is_simulated,
        "trip": {
            "trip_name": config["trip_name"],
            "status": config.get("status", "active"),
            "origin_city": config["origin"]["city"],
            "travelers": config["travelers"],
            "target_door_to_door_usd": config["preferences"]["target_door_to_door_usd"],
            "alert_door_to_door_usd": config["preferences"]["alert_door_to_door_usd"],
            "dates": config["dates"],
            "destinations": config["destinations"],
        },
        "summary": {
            "total_options_evaluated": len(itineraries),
            "best_overall_usd": itineraries[0].door_to_door_total_usd if itineraries else None,
            "lowest_total_usd": (
                min(i.door_to_door_total_usd for i in itineraries) if itineraries else None
            ),
            "best_recommendation": itineraries[0].recommendation if itineraries else "NONE",
            "alert_triggered": bool(
                itineraries
                and min(i.door_to_door_total_usd for i in itineraries)
                <= config["preferences"]["alert_door_to_door_usd"]
            ),
        },
        "itineraries": [i.to_dict() for i in itineraries],
        "history": history,
    }

    if not itineraries and (DATA_DIR / "deals.json").exists():
        print("[monitor] Warning: 0 itineraries returned; preserving existing deals.json.")
        return json.loads((DATA_DIR / "deals.json").read_text(encoding="utf-8"))

    # Write outputs to both data/ and dashboard/data/ (for GitHub Pages static hosting)
    (DATA_DIR / "deals.json").write_text(json.dumps(deals_payload, indent=2), encoding="utf-8")
    (DATA_DIR / "latest_report.md").write_text(report_md, encoding="utf-8")
    (DASHBOARD_DATA_DIR / "deals.json").write_text(json.dumps(deals_payload, indent=2), encoding="utf-8")
    (DASHBOARD_DATA_DIR / "trip.json").write_text(json.dumps(config, indent=2), encoding="utf-8")

    # Compare live SerpApi results against latest Python scraper snapshot for reliability tracking
    if not is_simulated:
        scraper_file = DATA_DIR / "scraper_latest.json"
        scraper_payload = (
            json.loads(scraper_file.read_text(encoding="utf-8"))
            if scraper_file.exists()
            else None
        )
        rel = compare_serpapi_vs_scraper(itineraries, scraper_payload, DATA_DIR / "reliability.json")
        (DASHBOARD_DATA_DIR / "reliability.json").write_text(
            json.dumps(rel, indent=2), encoding="utf-8"
        )
        s = rel["summary"]
        print(
            f"[reliability] SerpApi vs Python scraper: {s['matched_routes']}/{s['serpapi_routes']} "
            f"routes matched ({s['coverage_pct']}%), avg diff: {s['avg_abs_diff_usd']}"
        )

    # Run Daily AI Fare Analyst (Gemini 4 Hydrogen + Google Search grounding) if GEMINI_API_KEY is set
    if not is_simulated:
        from agent.analyst import run_ai_fare_analyst

        ai_briefing = run_ai_fare_analyst(
            deals_payload,
            route_history,
            output_paths=[DATA_DIR / "ai_briefing.json", DASHBOARD_DATA_DIR / "ai_briefing.json"],
        )
        if ai_briefing:
            deals_payload["ai_briefing"] = ai_briefing
            (DATA_DIR / "deals.json").write_text(json.dumps(deals_payload, indent=2), encoding="utf-8")
            (DASHBOARD_DATA_DIR / "deals.json").write_text(json.dumps(deals_payload, indent=2), encoding="utf-8")

    # Optional styled Google Doc sync
    doc_id = os.environ.get("GOOGLE_DOC_ID") or config.get("integrations", {}).get("google_doc_id", "")
    itinerary_url = os.environ.get("ITINERARY_DOC_URL", "")
    if doc_id:
        push_to_google_doc(doc_id, deals_payload, itinerary_doc_url=itinerary_url)

    best_val = deals_payload["summary"]["best_overall_usd"]
    best_str = f"${best_val:,.0f}" if best_val is not None else "N/A"
    print(
        f"[monitor] Done! Evaluated {len(itineraries)} door-to-door itineraries. "
        f"Best overall: {best_str}"
    )
    return deals_payload


def main() -> None:
    parser = argparse.ArgumentParser(description="Italy Family Travel Agent Monitor")
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="Path to trip.json configuration file",
    )
    parser.add_argument(
        "--mode",
        type=str,
        default=None,
        choices=["auto", "serpapi", "amadeus", "scraper", "simulated", "analyst"],
        help="Override flight search provider mode",
    )
    args = parser.parse_args()
    run_monitor(args.config, mode=args.mode)


if __name__ == "__main__":
    main()
