"""Regression test suite for Italy 2027 Travel Agent (engine, Google Doc builder, dashboard, and Worker config)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent.gdocs_sync import build_batch_ops
from agent.models import FlightOffer
from agent.providers import _ordered_search_tasks
from agent.scorer import attach_price_history, evaluate_offers


def test_wrangler_preserves_dashboard_vars() -> None:
    toml_text = (ROOT / "worker" / "wrangler.toml").read_text(encoding="utf-8")
    assert "keep_vars = true" in toml_text, "worker/wrangler.toml MUST set keep_vars = true!"
    assert "[vars]" not in toml_text, "Do not hardcode [vars] in wrangler.toml (overrides dashboard settings)!"
    print("✓ wrangler.toml preserves dashboard variables & secrets")


def test_worker_js_syntax() -> None:
    res = subprocess.run(["node", "--check", str(ROOT / "worker" / "src" / "index.js")], capture_output=True, text=True)
    assert res.returncode == 0, f"Worker JS syntax error: {res.stderr}"
    print("✓ worker/src/index.js syntax valid")


def test_flagged_priority_and_scoring() -> None:
    config = json.loads((ROOT / "config" / "trip.json").read_text(encoding="utf-8"))
    config["flagged_scenarios"] = [
        {
            "key": "PHL->VCE/FCO->PHL|2027-06-06|2027-06-17|American",
            "origin": "PHL",
            "arrive_italy": "VCE",
            "depart_italy": "FCO",
            "depart_date": "2027-06-06",
            "return_date": "2027-06-17",
            "airline": "American",
            "nonstop_only": True,
        }
    ]
    tasks = _ordered_search_tasks(config)
    assert tasks[0]["origin"] == "PHL" and tasks[0]["is_flagged_route"] is True, "Flagged route must be first!"
    assert tasks[0]["nonstop_only"] is True, "Flagged nonstop_only flag must be preserved!"

    sample_offer = FlightOffer(
        offer_id="test_1",
        provider="serpapi_google_flights",
        is_simulated=False,
        origin_airport="PHL",
        arrive_italy_airport="VCE",
        depart_italy_airport="FCO",
        return_airport="PHL",
        depart_date="2027-06-06",
        return_date="2027-06-17",
        date_label="Exact Itinerary",
        airline="American",
        is_open_jaw=True,
        outbound_stops=0,
        return_stops=0,
        outbound_duration_min=500,
        return_duration_min=580,
        max_layover_min=0,
        min_layover_min=0,
        airfare_total_usd=4100.0,
        booking_url="https://www.google.com/travel/flights?q=test",
    )
    itins = evaluate_offers([sample_offer], config)
    assert len(itins) == 1
    assert itins[0].is_flagged is True
    assert itins[0].buy_timing.get("best_buy_window"), "buy_timing missing best_buy_window"
    rh = attach_price_history(itins, {}, "2026-12-13")
    assert itins[0].price_trend.get("summary"), "price_trend missing summary"
    assert len(rh) == 1
    print("✓ Flagged priority queue, scoring, buy_timing, and price_trend verified")


def test_gdocs_ops_generation() -> None:
    deals = json.loads((ROOT / "data" / "deals.json").read_text(encoding="utf-8"))
    ops = build_batch_ops(deals, itinerary_doc_url="https://docs.google.com/document/d/example/edit")
    table_ops = [o for o in ops if o.get("op") == "insert-table"]
    assert table_ops, "Expected Top 10 table in Google Doc ops"
    assert table_ops[0].get("table_cell_urls"), "Google Doc table must include clickable flight links"
    print("✓ Google Doc batch generator verified")


def test_dashboard_html_integrity() -> None:
    html = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    required_ids = [
        "btnToggleNonstop",
        "btnToggleFlagged",
        "btnSaveFlagsQuick",
        "chatFab",
        "chatDrawer",
        "aiBriefingCard",
        "toggleFlagScenario",
        "https://italy-2027-travel-agent.cmsileo.workers.dev",
        "interactive-widget=resizes-content",
        "100dvh",
        "visualViewport",
        "openChatDrawer",
        "closeChatDrawer",
        "chat-open-mobile",
    ]
    for token in required_ids:
        assert token in html, f"Dashboard HTML missing required element/hook: {token}"

    # Verify inline JavaScript parses cleanly with Node
    import re, tempfile
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, flags=re.S)
    assert scripts, "Expected inline <script> block in dashboard/index.html"
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as tf:
        tf.write("\n".join(scripts))
        tmp_js = tf.name
    try:
        res = subprocess.run(["node", "--check", tmp_js], capture_output=True, text=True)
        assert res.returncode == 0, f"Dashboard inline JS syntax error: {res.stderr}"
    finally:
        Path(tmp_js).unlink(missing_ok=True)
    print("✓ Dashboard HTML integrity, mobile chat hooks & inline JS syntax verified")


if __name__ == "__main__":
    test_wrangler_preserves_dashboard_vars()
    test_worker_js_syntax()
    test_flagged_priority_and_scoring()
    test_gdocs_ops_generation()
    test_dashboard_html_integrity()
    print("\nALL REGRESSION TESTS PASSED ✓")
