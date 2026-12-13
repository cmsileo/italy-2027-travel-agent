"""Generate a styled Google Docs batch payload from deals.json and push it via `gdocs mutate batch`."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any


def _fmt_money(amount: float) -> str:
    return f"${round(amount):,}"


def _fmt_dur(minutes: int) -> str:
    h, m = divmod(int(minutes), 60)
    return f"{h}h {m:02d}m"


def _status_bg(rec: str) -> str:
    if rec in ("STRONG BUY", "BUY NOW", "BUY"):
        return "#d9ead3"
    if "WATCH" in rec:
        return "#fff2cc"
    return "#f4cccc"


def build_batch_ops(deals: dict[str, Any], itinerary_doc_url: str = "") -> list[dict[str, Any]]:
    """Build a polished gdocs batch JSON following styling best practices."""
    trip = deals["trip"]
    itins = deals.get("itineraries", [])
    is_sim = bool(deals.get("is_simulated", True))
    ages = " & ".join(str(a) for a in trip["travelers"].get("child_ages", []))

    ops: list[dict[str, Any]] = [
        {
            "op": "set-default-style",
            "font_family": "Roboto",
            "font_size": 11,
            "text_color": "#202124",
            "line_spacing": 115,
        },
        {
            "op": "heading",
            "text": "Italy 2027 — Flight & Deal Tracker",
            "level": "1",
            "font_family": "Roboto",
            "font_size": 26,
            "text_color": "#1f3b5c",
        },
    ]

    meta_runs: list[dict[str, Any]] = [
        {"text": "Origin: ", "bold": True},
        {"text": f"{trip['origin_city']} (PHL, MDT, BWI, EWR)  •  "},
        {"text": "Dates: ", "bold": True},
        {"text": "Sun Jun 6 – Thu Jun 17, 2027  •  "},
        {"text": "Travelers: ", "bold": True},
        {
            "text": f"{trip['travelers']['adults']} Adults + {trip['travelers']['children']} Kids (ages {ages})  •  "
        },
        {"text": "Updated: ", "bold": True},
        {"text": deals["generated_at"]},
    ]
    if itinerary_doc_url:
        meta_runs.extend(
            [
                {"text": "  •  "},
                {"text": "Italy 2027 Itinerary Doc", "url": itinerary_doc_url, "text_color": "#1a73e8"},
            ]
        )

    ops.append({"op": "rich-text", "font_size": 10, "text_color": "#5f6368", "runs": meta_runs})
    ops.append({"op": "horizontal-rule"})

    # Mode callout box
    if is_sim:
        ops.append(
            {
                "op": "rich-text",
                "paragraph_bg_color": "#fef7e0",
                "font_size": 10,
                "text_color": "#202124",
                "runs": [
                    {"text": "Baseline Demo Mode: ", "bold": True, "text_color": "#b37317"},
                    {
                        "text": "Showing realistic June 2027 door-to-door estimates (including Allison's PHL→VCE / FCO→PHL American Airlines nonstop benchmark). Add your SerpApi Google Flights key to switch this tracker to live daily airline pricing."
                    },
                ],
            }
        )
    else:
        ops.append(
            {
                "op": "rich-text",
                "paragraph_bg_color": "#e6f4ea",
                "font_size": 10,
                "text_color": "#137333",
                "runs": [
                    {"text": "Live Google Flights Monitoring Active: ", "bold": True},
                    {
                        "text": f"Prices below reflect live Google Flights fares for 2 adults + 2 kids ({deals['provider']})."
                    },
                ],
            }
        )

    # AI Fare Analyst Family Briefing (when generated via Gemini 4 Hydrogen)
    ai = deals.get("ai_briefing")
    if ai:
        ops.append(
            {
                "op": "heading",
                "text": f"AI Fare Analyst — Family Buy/Wait Briefing ({ai.get('headline_verdict', 'WATCH')})",
                "level": "2",
                "font_family": "Roboto",
                "font_size": 16,
                "text_color": "#1f3b5c",
                "space_above": 14,
                "space_below": 6,
            }
        )
        ops.append(
            {
                "op": "rich-text",
                "paragraph_bg_color": "#e6f4ea" if "BUY" in ai.get("headline_verdict", "") else "#fef7e0",
                "font_size": 10,
                "text_color": "#202124",
                "runs": [
                    {"text": f"Bottom Line ({ai.get('headline_verdict', '')}): ", "bold": True},
                    {"text": ai.get("executive_summary", "")},
                ],
            }
        )
        if ai.get("top_pick_rationale"):
            ops.append(
                {
                    "op": "rich-text",
                    "runs": [
                        {"text": "Best Current Trade-Off: ", "bold": True, "text_color": "#1f3b5c"},
                        {"text": ai["top_pick_rationale"]},
                    ],
                    "space_above": 4,
                    "space_below": 2,
                }
            )
        if ai.get("target_buy_window_note"):
            ops.append(
                {
                    "op": "rich-text",
                    "runs": [
                        {"text": "Target Purchase Timing: ", "bold": True, "text_color": "#1f3b5c"},
                        {"text": ai["target_buy_window_note"]},
                    ],
                    "space_above": 2,
                    "space_below": 4,
                }
            )
        for sig in (ai.get("market_signals") or [])[:3]:
            ops.append(
                {
                    "op": "rich-text",
                    "runs": [{"text": "Market Signal: ", "bold": True, "text_color": "#137333"}, {"text": sig}],
                    "bullet_preset": "BULLET_DISC_CIRCLE_SQUARE",
                    "space_above": 2,
                    "space_below": 2,
                }
            )
        for gotcha in (ai.get("family_gotchas") or [])[:3]:
            ops.append(
                {
                    "op": "rich-text",
                    "runs": [{"text": "Family Gotcha: ", "bold": True, "text_color": "#b85337"}, {"text": gotcha}],
                    "bullet_preset": "BULLET_DISC_CIRCLE_SQUARE",
                    "space_above": 2,
                    "space_below": 2,
                }
            )
        flagged_assess = ai.get("flagged_assessments") or []
        if flagged_assess:
            ops.append(
                {
                    "op": "rich-text",
                    "runs": [
                        {"text": "⭐ Flagged Scenarios — Daily Buy/Wait Assessment:", "bold": True, "text_color": "#1f3b5c"}
                    ],
                    "space_above": 6,
                    "space_below": 2,
                }
            )
            for fa in flagged_assess:
                price_part = (
                    f" ({_fmt_money(fa['current_door_to_door_usd'])} D2D)"
                    if fa.get("current_door_to_door_usd")
                    else ""
                )
                ops.append(
                    {
                        "op": "rich-text",
                        "runs": [
                            {"text": f"⭐ {fa.get('scenario_label', 'Flagged Option')}{price_part} — ", "bold": True},
                            {
                                "text": f"{fa.get('verdict', 'WATCH')}: ",
                                "bold": True,
                                "text_color": "#137333" if "BUY" in (fa.get("verdict") or "") else "#b85337",
                            },
                            {"text": fa.get("when_to_buy_advice", "")},
                        ],
                        "bullet_preset": "BULLET_DISC_CIRCLE_SQUARE",
                        "space_above": 2,
                        "space_below": 3,
                    }
                )

    # Executive summary prose
    ops.append(
        {
            "op": "heading",
            "text": "Family Summary & Current Recommendation",
            "level": "2",
            "font_family": "Roboto",
            "font_size": 16,
            "text_color": "#1f3b5c",
            "space_above": 16,
            "space_below": 6,
        }
    )

    if itins:
        best = itins[0]
        cheapest = min(itins, key=lambda x: x["door_to_door_total_usd"])
        easiest = max(itins, key=lambda x: x["family_comfort_score"])
        target_usd = trip["target_door_to_door_usd"]
        alert_usd = trip["alert_door_to_door_usd"]

        ops.append(
            {
                "op": "append",
                "text": (
                    f"This tracker compares every practical flight and ground-transport combination from "
                    f"Lancaster, PA into Venice (arriving Monday, June 7) and home from Rome (departing Thursday, June 17). "
                    f"Every total below reflects true door-to-door family cost for all four travelers — combining airfare, "
                    f"Lancaster Amtrak or drive-and-park expenses, Italian airport/high-speed rail transfers, and estimated "
                    f"checked bags — against your {_fmt_money(target_usd)} target budget (Strong Buy alert under {_fmt_money(alert_usd)})."
                ),
            }
        )

        def _hist_text(it: dict[str, Any]) -> str:
            pt = it.get("price_trend") or {}
            return pt.get("summary") or f"Day 1 baseline ({_fmt_money(it['door_to_door_total_usd'])})"

        ops.append(
            {
                "op": "rich-text",
                "runs": [
                    {"text": "Best Overall Value: ", "bold": True, "text_color": "#137333"},
                    {
                        "text": (
                            f"{best['offer']['origin_airport']}→{best['offer']['arrive_italy_airport']} / "
                            f"{best['offer']['depart_italy_airport']}→{best['offer']['return_airport']} on "
                            f"{best['offer']['airline']} ({best['offer']['depart_date']} to {best['offer']['return_date']}) — "
                            f"{_fmt_money(best['door_to_door_total_usd'])} door-to-door | "
                            f"History: {_hist_text(best)} | Action: {best['recommendation']} — "
                        )
                    },
                    {"text": "View Flights ↗", "url": best["offer"]["booking_url"], "text_color": "#1a73e8"},
                ],
                "bullet_preset": "BULLET_DISC_CIRCLE_SQUARE",
                "space_above": 6,
                "space_below": 2,
            }
        )
        ops.append(
            {
                "op": "rich-text",
                "runs": [
                    {"text": "Lowest Door-to-Door Cost: ", "bold": True, "text_color": "#1f3b5c"},
                    {
                        "text": (
                            f"{cheapest['offer']['origin_airport']}→{cheapest['offer']['arrive_italy_airport']} / "
                            f"{cheapest['offer']['depart_italy_airport']}→{cheapest['offer']['return_airport']} on "
                            f"{cheapest['offer']['airline']} — {_fmt_money(cheapest['door_to_door_total_usd'])} "
                            f"({_fmt_money(cheapest['per_person_avg_usd'])}/person) | "
                            f"History: {_hist_text(cheapest)} | Action: {cheapest['recommendation']} — "
                        )
                    },
                    {"text": "View Flights ↗", "url": cheapest["offer"]["booking_url"], "text_color": "#1a73e8"},
                ],
                "bullet_preset": "BULLET_DISC_CIRCLE_SQUARE",
                "space_above": 2,
                "space_below": 2,
            }
        )
        ops.append(
            {
                "op": "rich-text",
                "runs": [
                    {"text": "Easiest with Kids (Ages 6 & 9): ", "bold": True, "text_color": "#b85337"},
                    {
                        "text": (
                            f"{easiest['offer']['origin_airport']}→{easiest['offer']['arrive_italy_airport']} / "
                            f"{easiest['offer']['depart_italy_airport']}→{easiest['offer']['return_airport']} via "
                            f"{easiest['us_ground_label']} — Comfort {easiest['family_comfort_score']}/100 "
                            f"({_fmt_money(easiest['door_to_door_total_usd'])} total) | "
                            f"History: {_hist_text(easiest)} | Action: {easiest['recommendation']} — "
                        )
                    },
                    {"text": "View Flights ↗", "url": easiest["offer"]["booking_url"], "text_color": "#1a73e8"},
                ],
                "bullet_preset": "BULLET_DISC_CIRCLE_SQUARE",
                "space_above": 2,
                "space_below": 8,
            }
        )

        bt0 = best.get("buy_timing") or {}
        if bt0:
            ops.append(
                {
                    "op": "rich-text",
                    "paragraph_bg_color": "#e8f0fe",
                    "font_size": 10,
                    "text_color": "#202124",
                    "space_above": 6,
                    "space_below": 6,
                    "runs": [
                        {"text": "Historical June 2027 Booking Window Strategy: ", "bold": True, "text_color": "#1f3b5c"},
                        {
                            "text": (
                                f"You are currently {bt0.get('days_until_departure', '—')} days before Sun Jun 6, 2027. "
                                f"Based on historical US-East-Coast → Italy June fare curves (and needing 4 seats together), "
                                f"the prime purchase window is {bt0.get('best_buy_window', 'Feb 1 – Mar 23, 2027')}. "
                                f"Flight date factors: {bt0.get('flight_date_seasonality', 'Early June depart + Thu return')}. "
                                f"Wait on overpriced winter fares unless a route drops below historical June lows (typically ~$2,700–$3,000 airfare for 4 on 1-stop, ~$3,500–$3,800 on nonstop)."
                            )
                        },
                    ],
                }
            )

    # Top 10 table
    ops.append(
        {
            "op": "heading",
            "text": "Top 10 Door-to-Door Combinations (Click Any Flight Link to Inspect)",
            "level": "2",
            "font_family": "Roboto",
            "font_size": 16,
            "text_color": "#1f3b5c",
            "space_above": 16,
            "space_below": 6,
        }
    )
    ops.append(
        {
            "op": "append",
            "text": (
                "Every scenario below includes a direct Google Flights link, tracked price history vs. historical June benchmarks, "
                "and a clear Buy Now vs. Wait recommendation tailored to June 6–17, 2027."
            ),
        }
    )

    table_rows = [
        ["#", "Route", "Airline", "Stops & Layover", "Total D2D", "History & vs. Past Junes", "Buy / Wait", "Flights"]
    ]
    cell_colors: list[list[str]] = [[""] * 8]
    cell_urls: list[list[str]] = [[""] * 8]
    for item in itins[:10]:
        o = item["offer"]
        route = (
            f"{o['origin_airport']}→{o['arrive_italy_airport']} / {o['depart_italy_airport']}→{o['return_airport']}"
            if o["is_open_jaw"]
            else f"{o['origin_airport']}↔{o['arrive_italy_airport']}"
        )
        if o["outbound_stops"] == 0 and o["return_stops"] == 0:
            stops_lbl = "Nonstop"
        else:
            min_l = int(o.get("min_layover_min") or 0)
            max_l = int(o.get("max_layover_min") or 0)
            if min_l > 0 and max_l > 0 and min_l != max_l:
                stops_lbl = f"{o['outbound_stops']} stop ({_fmt_dur(min_l)}–{_fmt_dur(max_l)})"
            elif max_l or min_l:
                stops_lbl = f"{o['outbound_stops']} stop ({_fmt_dur(max_l or min_l)})"
            else:
                stops_lbl = f"{o['outbound_stops']} stop"

        pt = item.get("price_trend") or {}
        bt = item.get("buy_timing") or {}
        hist_part = pt.get("summary") or f"Day 1 ({_fmt_money(item['door_to_door_total_usd'])})"
        vs_hist = bt.get("vs_historical_label", "")
        hist_lbl = f"{hist_part}; {vs_hist}" if vs_hist else hist_part

        table_rows.append(
            [
                f"#{item['rank']}",
                route,
                o["airline"],
                stops_lbl,
                _fmt_money(item["door_to_door_total_usd"]),
                hist_lbl,
                item["recommendation"],
                "View Flights ↗",
            ]
        )
        cell_colors.append([""] * 6 + [_status_bg(item["recommendation"]), ""])
        cell_urls.append(["", o["booking_url"], "", "", "", "", "", o["booking_url"]])

    ops.append(
        {
            "op": "insert-table",
            "table_data": table_rows,
            "table_header_bg_color": "#1f3b5c",
            "table_header_text_color": "#ffffff",
            "table_header_bold": True,
            "table_font_family": "Roboto",
            "table_font_size": 9,
            "table_cell_colors": cell_colors,
            "table_cell_urls": cell_urls,
            "table_border_color": "#dadce0",
            "table_border_width": 0.5,
        }
    )

    # Departure hub breakdown
    ops.append(
        {
            "op": "heading",
            "text": "Departure Hub Breakdown (from Lancaster, PA)",
            "level": "2",
            "font_family": "Roboto",
            "font_size": 16,
            "text_color": "#1f3b5c",
            "space_above": 18,
            "space_below": 6,
        }
    )
    ops.append(
        {
            "op": "append",
            "text": (
                "Each hub below shows the top current scenario with full door-to-door breakdown, "
                "price history, Buy/Wait guidance, and a direct Google Flights link."
            ),
        }
    )

    hub_labels = {
        "PHL": "Philadelphia (PHL) — Amtrak Keystone + SEPTA or Drive",
        "MDT": "Harrisburg (MDT) — 45-Min Drive + Long-Term Parking",
        "BWI": "Baltimore (BWI) — 90-Min Drive + $12/day Parking",
        "EWR": "Newark (EWR) — Higher Effort Hub (Most Nonstops)",
    }
    for code, title in hub_labels.items():
        matches = [i for i in itins if i["offer"]["origin_airport"] == code]
        if not matches:
            continue
        top = matches[0]
        o = top["offer"]
        pt = top.get("price_trend") or {}
        hist_lbl = pt.get("summary") or f"Day 1 baseline ({_fmt_money(top['door_to_door_total_usd'])})"
        ops.append(
            {
                "op": "rich-text",
                "runs": [
                    {"text": f"{title}: ", "bold": True, "text_color": "#1f3b5c"},
                    {
                        "text": (
                            f"{o['airline']} ({o['origin_airport']}→{o['arrive_italy_airport']} / "
                            f"{o['depart_italy_airport']}→{o['return_airport']}, {o['depart_date']} to {o['return_date']}) — "
                            f"Airfare {_fmt_money(o['airfare_total_usd'])} + Ground {_fmt_money(top['us_ground_cost_usd'])} + "
                            f"Italy Rail {_fmt_money(top['italy_rail_cost_usd'])} + Bags {_fmt_money(top['estimated_bag_fee_usd'])} = "
                            f"{_fmt_money(top['door_to_door_total_usd'])} total | "
                            f"Price History: {hist_lbl} | "
                        )
                    },
                    {
                        "text": f"Recommendation: {top['recommendation']} ",
                        "bold": True,
                        "text_color": "#137333" if "BUY" in top["recommendation"] else "#b85337",
                    },
                    {"text": f"({top['recommendation_reason']}) — "},
                    {"text": "Check Flights on Google Flights ↗", "url": o["booking_url"], "text_color": "#1a73e8"},
                ],
                "bullet_preset": "BULLET_DISC_CIRCLE_SQUARE",
                "space_above": 4,
                "space_below": 4,
            }
        )

    ops.append({"op": "horizontal-rule"})
    ops.append(
        {
            "op": "append",
            "text": "Italy 2027 Family Travel Agent • Automated Door-to-Door Flight & Transport Monitor",
            "alignment": "CENTER",
            "font_size": 8,
            "text_color": "#9aa0a6",
            "italic": True,
        }
    )
    return ops


def push_to_google_doc(doc_id: str, deals: dict[str, Any], itinerary_doc_url: str = "") -> bool:
    """Replace the tracker Google Doc body with the freshly styled batch payload."""
    if not doc_id:
        return False
    gdocs_bin = shutil.which("gdocs")
    if not gdocs_bin:
        print("[gdocs] `gdocs` CLI not found in PATH; skipping Google Doc sync.")
        return False

    ops = build_batch_ops(deals, itinerary_doc_url=itinerary_doc_url)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tmp:
        json.dump(ops, tmp, indent=2)
        tmp_path = Path(tmp.name)

    try:
        subprocess.run(
            [gdocs_bin, "mutate", "batch", doc_id, "--replace-all", "-f", str(tmp_path)],
            check=True,
            capture_output=True,
            text=True,
        )
        print(f"[gdocs] Updated Google Doc {doc_id} with styled report.")
        return True
    except subprocess.CalledProcessError as exc:
        print(f"[gdocs] Warning: failed to update Google Doc ({exc.stderr.strip()}).")
        return False
    finally:
        tmp_path.unlink(missing_ok=True)
