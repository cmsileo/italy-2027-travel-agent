"""Daily AI Fare Analyst powered by Gemini 4 Hydrogen with Google Search grounding.

Reads live door-to-door deals + multi-day route history, checks for current US→Italy
airline sales/news via Google Search, and produces a plain-English Family Buy/Wait Briefing.
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

ANALYST_MODEL = "gemini-4-hydrogen"

BRIEFING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "headline_verdict": {
            "type": "string",
            "enum": ["STRONG BUY", "BUY NOW", "WAIT & WATCH", "WAIT"],
            "description": "Overall family action verdict for today.",
        },
        "executive_summary": {
            "type": "string",
            "description": "3-4 plain-English sentences for the parents summarizing whether to buy now or wait, why, and what price level to watch.",
        },
        "top_pick_rationale": {
            "type": "string",
            "description": "1-2 sentences on the best current hub/route trade-off for a family of 4 from Lancaster, PA (kids ages 6 & 9).",
        },
        "target_buy_window_note": {
            "type": "string",
            "description": "Concrete timing guidance based on days until June 6, 2027, historical US-to-Italy June fare curves, and 4-seat inventory.",
        },
        "market_signals": {
            "type": "array",
            "items": {"type": "string"},
            "description": "2-3 short bullets on current US-East-Coast to Italy airline sales, seasonal routes (PHL/EWR/BWI), or fare trends.",
        },
        "family_gotchas": {
            "type": "array",
            "items": {"type": "string"},
            "description": "2-3 practical family gotchas on the current leading options (e.g., Basic Economy seat fees for kids, TAP 8kg carry-on limit, tight layovers).",
        },
        "flagged_assessments": {
            "type": "array",
            "description": "Dedicated daily Buy/Wait and travel-option assessment for each scenario the family flagged/favorited. Empty array if none are flagged.",
            "items": {
                "type": "object",
                "properties": {
                    "scenario_label": {"type": "string"},
                    "verdict": {
                        "type": "string",
                        "enum": ["STRONG BUY", "BUY NOW", "WAIT & WATCH", "WAIT"],
                    },
                    "current_door_to_door_usd": {"type": "number"},
                    "when_to_buy_advice": {
                        "type": "string",
                        "description": "Concrete advice on when to buy this specific flagged flight, target price to pounce on, and Lancaster PA transport/kid-comfort trade-offs.",
                    },
                },
                "required": ["scenario_label", "verdict", "when_to_buy_advice"],
            },
        },
    },
    "required": [
        "headline_verdict",
        "executive_summary",
        "top_pick_rationale",
        "target_buy_window_note",
        "market_signals",
        "family_gotchas",
        "flagged_assessments",
    ],
}


def run_ai_fare_analyst(
    deals: dict[str, Any],
    route_history: dict[str, list[dict[str, Any]]],
    output_paths: list[Path] | None = None,
) -> dict[str, Any] | None:
    """Call Gemini 4 Hydrogen with Google Search grounding to generate a Family Buy/Wait Briefing."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[analyst] GEMINI_API_KEY not set; skipping AI Fare Analyst briefing.")
        return None

    try:
        from google import genai
    except ImportError:
        print("[analyst] google-genai SDK not installed; skipping AI Fare Analyst briefing.")
        return None

    itins = deals.get("itineraries", [])
    if not itins:
        return None

    today_str = date.today().isoformat()
    top_summary = []
    flagged_summary = []
    for item in itins:
        o = item["offer"]
        bt = item.get("buy_timing") or {}
        pt = item.get("price_trend") or {}
        entry = {
            "rank": item["rank"],
            "is_flagged": bool(item.get("is_flagged")),
            "route": f"{o['origin_airport']}->{o['arrive_italy_airport']} / {o['depart_italy_airport']}->{o['return_airport']}",
            "dates": f"{o['depart_date']} to {o['return_date']}",
            "airline": o["airline"],
            "stops": f"{o['outbound_stops']} out / {o['return_stops']} back",
            "layover_min": f"{o.get('min_layover_min', 0)}-{o.get('max_layover_min', 0)}m",
            "airfare_4pax_usd": o["airfare_total_usd"],
            "us_ground": f"{item['us_ground_mode']} (${item['us_ground_cost_usd']})",
            "italy_rail_usd": item["italy_rail_cost_usd"],
            "door_to_door_total_usd": item["door_to_door_total_usd"],
            "comfort_score": item["family_comfort_score"],
            "rule_verdict": item["recommendation"],
            "vs_past_junes": bt.get("vs_historical_label", ""),
            "tracked_history": pt.get("summary", ""),
        }
        if len(top_summary) < 10:
            top_summary.append(entry)
        if item.get("is_flagged"):
            flagged_summary.append(entry)

    # Compact recent route history (up to last 7 points per route)
    compact_hist = {k: v[-7:] for k, v in list(route_history.items())[:12]}

    flagged_prompt_block = (
        f"\n⭐ FLAGGED / FAVORITE SCENARIOS (The parents explicitly flagged these to watch closely — "
        f"YOU MUST provide a dedicated entry in `flagged_assessments` for EACH one addressing its exact "
        f"time-to-buy, target price, and Lancaster PA travel options):\n{json.dumps(flagged_summary, indent=2)}\n"
        if flagged_summary
        else "\nNo scenarios are currently flagged by the parents (return an empty `flagged_assessments` array).\n"
    )

    prompt = (
        f"Today is {today_str}. You are a dedicated Family Travel Fare Analyst advising two parents "
        f"living in Lancaster, PA traveling with two kids (ages 6 and 9) to Italy:\n"
        f"- Exact dates: Depart Sun Jun 6, 2027 (overnight) -> Arrive Venice Mon Jun 7 -> Florence Jun 10-15 -> Rome Jun 15-17 -> Fly home Thu Jun 17, 2027.\n"
        f"- Departure hubs compared: PHL (Amtrak Keystone + SEPTA or drive), MDT (45m drive), BWI (90m drive), EWR (higher effort, Amtrak or drive).\n"
        f"- Target door-to-door budget for all 4 travelers: ${deals['trip']['target_door_to_door_usd']:,} "
        f"(Strong Buy alert under ${deals['trip']['alert_door_to_door_usd']:,}).\n"
        f"{flagged_prompt_block}\n"
        f"Here are today's top live door-to-door itineraries:\n{json.dumps(top_summary, indent=2)}\n\n"
        f"Here is our tracked multi-day price history per route:\n{json.dumps(compact_hist, indent=2)}\n\n"
        f"Use Google Search if available to check for any current US-East-Coast (PHL/EWR/BWI) to Italy (Venice/Rome/Milan) "
        f"airline sales, seasonal June 2027 route announcements, or notable fare trends. Then produce a crisp, honest, actionable JSON briefing telling the parents "
        f"whether to BUY NOW or WAIT, what price/window to target, dedicated advice for any flagged scenarios, and any family gotchas."
    )

    client = genai.Client(api_key=api_key)
    attempts: list[tuple[str, bool]] = [
        ("gemini-4-hydrogen", True),
        ("gemini-4-hydrogen", False),
        ("gemini-3.5-flash-lite", False),
        ("gemini-3.1-flash-lite", False),
    ]

    parsed: dict[str, Any] | None = None
    used_model = ANALYST_MODEL
    used_search = False
    last_err: Exception | None = None

    for model_name, use_search in attempts:
        try:
            kwargs: dict[str, Any] = {
                "model": model_name,
                "input": prompt,
                "response_format": {
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": BRIEFING_SCHEMA,
                },
            }
            if use_search:
                kwargs["tools"] = [{"type": "google_search"}]
            interaction = client.interactions.create(**kwargs)
            parsed = json.loads(interaction.output_text)
            used_model = model_name
            used_search = use_search
            break
        except Exception as exc:
            last_err = exc
            print(
                f"[analyst] Attempt {model_name} (search={use_search}) failed: "
                f"{type(exc).__name__}: {str(exc)[:140]}"
            )
            continue

    if parsed is None:
        print(f"[analyst] All Gemini attempts failed; last error: {last_err}")
        return None

    briefing = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "model": used_model,
        "grounded_with_search": used_search,
        **parsed,
    }

    for path in output_paths or []:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(briefing, indent=2), encoding="utf-8")

    print(
        f"[analyst] Generated AI Family Briefing ({briefing['headline_verdict']}) via {used_model} (search={used_search})."
    )
    return briefing
