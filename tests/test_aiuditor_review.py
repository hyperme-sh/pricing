"""AIuditor review cost calibration and quote inclusion."""

from __future__ import annotations

from decimal import Decimal

import pytest

from pricing_core.aiuditor_review import (
    calibrate_from_measured,
    cost_per_review_usd,
    effective_review_cents,
    estimate_calibration,
    gross_up_component_cents,
    model_costs_from_object,
)
from pricing_core.engine import EngineError, price_aiuditor_review_calibration, price_floor, price_realtime, price_tokens
from pricing_core.money import ceil_cents


def test_calibrate_from_measured_splits_cost_proportionally():
    out = calibrate_from_measured(
        customer_review_cost_usd=Decimal("10"),
        tokens_sold=100,
        hours_sold=Decimal("100"),
    )
    assert out["review_cost_token_share_usd"] == "5"
    assert out["review_cost_hour_share_usd"] == "5"
    assert out["review_per_1k_cents"] == 5000
    assert out["review_per_hour_cents"] == 5


def test_calibrate_accepts_fractional_hours():
    out = calibrate_from_measured(
        customer_review_cost_usd=Decimal("1"),
        tokens_sold=0,
        hours_sold=Decimal("0.25"),
    )
    assert out["hours_sold"] == "0.25"
    assert out["review_per_hour_cents"] == 400


def test_effective_review_cents_raises_override_only():
    assert effective_review_cents(None, 5) == 5
    assert effective_review_cents(3, 5) == 5
    assert effective_review_cents(8, 5) == 8


def test_estimate_uses_plane_shaped_model_costs():
    costs = model_costs_from_object(
        {"review-model": {"complete_flat_usd": "0.00042"}, "default": {"input_per_million": "1"}}
    )
    per = cost_per_review_usd(
        model_costs=costs, reviewer_model="review-model", input_tokens=100, output_tokens=20
    )
    assert per == Decimal("0.00042")
    out = estimate_calibration(
        model_costs=costs,
        reviewer_model="review-model",
        input_tokens_per_review=2200,
        output_tokens_per_review=150,
        inference_bodies=1000,
        review_fraction="1",
        tokens_sold=500_000,
        hours_sold=0,
    )
    assert out["method"] == "estimated"
    assert int(out["review_per_1k_cents"]) >= 0


def test_token_prices_add_grossed_up_review_component():
    base = price_tokens(
        {
            "base_cents": 200,
            "reserve_cents": 150,
            "take": "0.10",
            "input_tokens_per_second": "100",
            "output_tokens_per_second": "50",
            "u_batch": "1",
            "aiuditor_review_per_1k_cents": 10,
            "ruleset_version": "2026-09-25.2",
        }
    )
    plain = price_tokens(
        {
            "base_cents": 200,
            "reserve_cents": 150,
            "take": "0.10",
            "input_tokens_per_second": "100",
            "output_tokens_per_second": "50",
            "u_batch": "1",
            "ruleset_version": "2026-09-25.2",
        }
    )
    billed = gross_up_component_cents(10, Decimal("0.10"))
    assert base["aiuditor_review_per_1k_cents"] == 10
    assert base["aiuditor_review_per_1k_billed_cents"] == billed
    assert base["input_per_1k_cents"] == plain["input_per_1k_cents"] + billed
    assert base["output_per_1k_cents"] == plain["output_per_1k_cents"] + billed


def test_token_prices_do_not_double_count_hourly_review_in_reserve():
    common = {
        "loaded_kw": "1",
        "tariff_per_kwh": "0.1",
        "overhead": "0",
        "capex": "100",
        "take": "0.10",
        "boost": "1",
        "ruleset_version": "2026-09-25.2",
    }
    plain_floor = price_floor(common)
    review_floor = price_floor({**common, "aiuditor_review_per_hour_cents": 10})
    token_common = {
        "base_cents": 200,
        "take": "0.10",
        "aiuditor_review_per_1k_cents": 5,
        "input_tokens_per_second": "100",
        "output_tokens_per_second": "50",
        "ruleset_version": "2026-09-25.2",
    }
    from_plain = price_tokens({**token_common, "reserve_cents": plain_floor["reserve_cents"]})
    from_review_floor = price_tokens({**token_common, "reserve_cents": review_floor["reserve_cents"]})
    assert from_plain["input_per_1k_cents"] == from_review_floor["input_per_1k_cents"]


def test_floor_reserve_includes_review_hour_component():
    floor = price_floor(
        {
            "loaded_kw": "1",
            "tariff_per_kwh": "0.1",
            "overhead": "0",
            "capex": "5000",
            "take": "0.12",
            "boost": "1",
            "aiuditor_review_per_hour_cents": 5,
            "ruleset_version": "2026-09-25.2",
        }
    )
    plain = price_floor(
        {
            "loaded_kw": "1",
            "tariff_per_kwh": "0.1",
            "overhead": "0",
            "capex": "5000",
            "take": "0.12",
            "boost": "1",
            "ruleset_version": "2026-09-25.2",
        }
    )
    billed = gross_up_component_cents(5, Decimal("0.12"))
    assert floor["reserve_cents"] == plain["reserve_cents"] + billed


def test_calibration_api_measured_with_fractional_hours():
    body = price_aiuditor_review_calibration(
        {
            "method": "measured",
            "customer_review_cost_usd": "2",
            "tokens_sold": 0,
            "hours_sold": "1.5",
        }
    )
    assert body["review_per_hour_cents"] == ceil_cents(Decimal("2") / Decimal("1.5"))


def test_round_applies_review_to_legacy_request_reserve():
    floor = price_floor(
        {
            "loaded_kw": "1",
            "tariff_per_kwh": "0.1",
            "overhead": "0",
            "capex": "5000",
            "take": "0.12",
            "boost": "1",
            "aiuditor_review_per_hour_cents": 5,
            "ruleset_version": "2026-09-25.2",
        }
    )
    plain_reserve = floor["reserve_cents"] - floor["aiuditor_review_per_hour_billed_cents"]
    round_body = price_realtime(
        {
            "round_id": "r-review-legacy",
            "ruleset_version": "2026-09-25.2",
            "pools": [
                {
                    "pool_id": "h100@default",
                    "class_id": "h100",
                    "region": "default",
                    "supply_hours": "1",
                    "n_hosts": 3,
                    "take": "0.12",
                    "reserve_cents": plain_reserve,
                    "aiuditor_review_per_hour_cents": 5,
                    "prev_base_cents": plain_reserve,
                    "trailing_util_24h": "0.2",
                }
            ],
            "orders": [],
        }
    )
    assert round_body["pools"][0]["reserve_cents"] == floor["reserve_cents"]


def test_round_does_not_add_review_to_inclusive_request_reserve():
    floor = price_floor(
        {
            "loaded_kw": "1",
            "tariff_per_kwh": "0.1",
            "overhead": "0",
            "capex": "5000",
            "take": "0.12",
            "boost": "1",
            "aiuditor_review_per_hour_cents": 5,
            "ruleset_version": "2026-09-25.2",
        }
    )
    round_body = price_realtime(
        {
            "round_id": "r-review",
            "ruleset_version": "2026-09-25.2",
            "pools": [
                {
                    "pool_id": "h100@default",
                    "class_id": "h100",
                    "region": "default",
                    "supply_hours": "1",
                    "n_hosts": 3,
                    "take": "0.12",
                    "reserve_cents": floor["reserve_cents"],
                    "aiuditor_review_per_hour_cents": 5,
                    "reserve_includes_aiuditor_review": True,
                    "prev_base_cents": floor["reserve_cents"],
                    "trailing_util_24h": "0.2",
                }
            ],
            "orders": [],
        }
    )
    assert round_body["pools"][0]["reserve_cents"] == floor["reserve_cents"]


def test_calibration_api_rejects_empty_denominators():
    with pytest.raises(EngineError):
        price_aiuditor_review_calibration(
            {"method": "measured", "tokens_sold": 0, "hours_sold": "0", "customer_review_cost_usd": "1"}
        )