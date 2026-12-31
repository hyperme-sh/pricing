"""AIuditor review cost calibration and quote inclusion."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from pricing_core.aiuditor_review import (
    GPT_4O_MINI_LIST_RATES,
    calibrate_from_measured,
    cost_per_review_usd,
    effective_review_cents,
    estimate_calibration,
    parse_review_fraction,
    gross_up_component_cents,
    review_pass_through_cents,
    model_costs_from_object,
    usd_to_millicents,
)
from pricing_core.engine import EngineError, price_aiuditor_review_calibration, price_floor, price_realtime, price_tokens
from pricing_core.money import ceil_cents
from pricing_core.ruleset import load_ruleset, with_aiuditor_from_active


def test_calibrate_from_measured_splits_cost_by_review_counts():
    out = calibrate_from_measured(
        customer_review_cost_usd=Decimal("10"),
        tokens_sold=100,
        hours_sold=Decimal("100"),
        token_model_review_count=100,
        hourly_model_review_count=100,
    )
    assert out["review_cost_token_share_usd"] == "5"
    assert out["review_cost_hour_share_usd"] == "5"
    assert out["review_per_1k_cents"] == 0
    assert out["review_per_request_millicents"] == 5000
    assert out["review_per_hour_cents"] == 5


def test_measured_per_request_uses_model_review_count_not_all_plane_attempts():
    """Plane usage rows include deterministic_only; divisor uses model-reviewed count only."""
    plane_attempts = (
        {"outcome": "model_review", "cost_usd": Decimal("0.00042")},
        {"outcome": "deterministic_only", "cost_usd": Decimal(0)},
    )
    total_cost = sum(row["cost_usd"] for row in plane_attempts)
    model_review_count = sum(
        1 for row in plane_attempts if row["outcome"] == "model_review" and row["cost_usd"] > 0
    )
    assert len(plane_attempts) == 2
    assert model_review_count == 1
    out = calibrate_from_measured(
        customer_review_cost_usd=total_cost,
        tokens_sold=0,
        hours_sold=Decimal(0),
        token_model_review_count=model_review_count,
    )
    assert out["review_per_request_millicents"] == 42
    naive_milli = usd_to_millicents(total_cost / Decimal(len(plane_attempts)))
    assert naive_milli == 21


def test_calibrate_measured_emits_per_request_millicents_from_review_count():
    """$10 over 100 model-reviewed requests → 10_000 millicents per request."""
    out = calibrate_from_measured(
        customer_review_cost_usd=Decimal("10"),
        tokens_sold=0,
        hours_sold=Decimal(0),
        token_model_review_count=100,
    )
    assert out["review_per_request_millicents"] == 10_000
    assert out["review_per_hour_cents"] == 0


def test_calibrate_review_volume_weighting_realistic():
    """Raw sales counts must not dominate when token sales dwarf hourly sales."""
    out = calibrate_from_measured(
        customer_review_cost_usd=Decimal("100"),
        tokens_sold=1_000_000,
        hours_sold=Decimal("100"),
        token_model_review_count=10_000,
        hourly_model_review_count=100,
    )
    assert Decimal(out["review_cost_hour_share_usd"]) > Decimal("0.5")
    assert out["review_per_hour_cents"] >= 1


def test_calibrate_accepts_fractional_hours():
    out = calibrate_from_measured(
        customer_review_cost_usd=Decimal("1"),
        tokens_sold=0,
        hours_sold=Decimal("0.25"),
        hourly_model_review_count=3,
    )
    assert out["hours_sold"] == "0.25"
    assert out["review_per_hour_cents"] == 400


def test_effective_review_cents_raises_override_only():
    assert effective_review_cents(None, 5) == 5
    assert effective_review_cents(3, 5) == 5
    assert effective_review_cents(8, 5) == 8


def test_estimate_honors_complete_flat_usd():
    costs = model_costs_from_object(
        {"flat-model": {"complete_flat_usd": "0.00042", "input_per_million": "0", "output_per_million": "0"}}
    )
    out = estimate_calibration(
        model_costs=costs,
        reviewer_model="flat-model",
        tokens_per_review_input=2200,
        tokens_per_review_output=150,
    )
    assert out["review_per_request_millicents"] == 42
    assert out["cost_per_review_usd"] == "0.00042"


def test_parse_review_fraction_rejects_extreme_exponent():
    with pytest.raises(ValueError, match="exponent below"):
        parse_review_fraction("1e-20")
    with pytest.raises(ValueError, match="exponent below"):
        price_aiuditor_review_calibration(
            {"method": "estimated", "review_fraction": "1e-20"}
        )


def test_estimate_review_fraction_does_not_scale_per_request_rate():
    out = estimate_calibration(
        model_costs={"gpt-4o-mini": dict(GPT_4O_MINI_LIST_RATES)},
        reviewer_model="gpt-4o-mini",
        tokens_per_review_input=2200,
        tokens_per_review_output=150,
        review_fraction="0.5",
    )
    assert out["review_per_request_millicents"] == 42
    assert out["review_fraction"] == "0.5"


def test_estimate_uses_per_review_formula_not_invented_volumes():
    costs = model_costs_from_object(
        {
            "review-model": {
                "input_per_million": "0.15",
                "output_per_million": "0.60",
                "complete_flat_usd": "0",
            }
        }
    )
    per = cost_per_review_usd(
        model_costs=costs,
        reviewer_model="review-model",
        input_tokens=2200,
        output_tokens=150,
        use_complete_flat=False,
    )
    assert per == Decimal("0.00042")
    out = estimate_calibration(
        model_costs=costs,
        reviewer_model="review-model",
        tokens_per_review_input=2200,
        tokens_per_review_output=150,
        request_tokens_per_body=2000,
        review_fraction="1",
    )
    assert out["method"] == "estimated"
    assert out["review_per_request_millicents"] == 42
    assert out["review_per_1k_millicents"] == 0
    assert out["review_per_1k_cents"] == 0
    assert out["review_per_hour_cents"] == 0


def test_review_pass_through_ignores_take_but_grosses_processor():
    assert review_pass_through_cents(10, processor_pct=Decimal(0)) == 10
    assert review_pass_through_cents(10, processor_pct=Decimal("0.10")) == gross_up_component_cents(
        10, Decimal(0), processor_pct=Decimal("0.10")
    )


def test_token_prices_expose_flat_review_at_cost_not_in_per_1k():
    base = price_tokens(
        {
            "base_cents": 200,
            "reserve_cents": 150,
            "take": "0.10",
            "input_tokens_per_second": "100",
            "output_tokens_per_second": "50",
            "u_batch": "1",
            "aiuditor_review_per_request_millicents": 420,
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
    assert base["aiuditor_review_per_request_millicents"] == 420
    assert base["aiuditor_review_per_request_billed_millicents"] == 420
    assert base["input_per_1k_cents"] == plain["input_per_1k_cents"]
    assert base["output_per_1k_cents"] == plain["output_per_1k_cents"]


def test_token_inference_excludes_billed_hourly_review_when_reserve_is_marked_inclusive():
    token_args = {
        "take": "0",
        "input_tokens_per_second": "1000",
        "output_tokens_per_second": "1000",
        "u_batch": "1",
        "aiuditor_review_per_hour_cents": 100,
        "aiuditor_review_per_request_millicents": 5000,
        "ruleset_version": "2026-09-25.2",
    }
    inclusive = price_tokens(
        {
            **token_args,
            "base_cents": 360,
            "reserve_cents": 360,
            "reserve_includes_aiuditor_review": True,
        }
    )
    exclusive_reference = price_tokens(
        {
            **token_args,
            "base_cents": 260,
            "reserve_cents": 260,
            "reserve_includes_aiuditor_review": False,
        }
    )
    omitted_flag = price_tokens(
        {
            **token_args,
            "base_cents": 360,
            "reserve_cents": 360,
        }
    )
    assert inclusive["reference_cents"] == 260
    assert inclusive["billed_hour_cents"] == exclusive_reference["billed_hour_cents"]
    assert inclusive["input_per_1k_cents"] == exclusive_reference["input_per_1k_cents"]
    assert omitted_flag["reference_cents"] == 360
    assert omitted_flag["billed_hour_cents"] > inclusive["billed_hour_cents"]


def test_token_prices_from_floor_reserve_use_inclusive_marker():
    floor = price_floor(
        {
            "loaded_kw": "1",
            "tariff_per_kwh": "0.1",
            "overhead": "0",
            "capex": "100",
            "take": "0",
            "boost": "1",
            "aiuditor_review_per_hour_cents": 100,
            "ruleset_version": "2026-09-25.2",
        }
    )
    assert floor["reserve_includes_aiuditor_review"] is True
    from_floor = price_tokens(
        {
            "base_cents": floor["reserve_cents"],
            "reserve_cents": floor["reserve_cents"],
            "reserve_includes_aiuditor_review": floor["reserve_includes_aiuditor_review"],
            "take": "0",
            "aiuditor_review_per_hour_cents": 100,
            "aiuditor_review_per_request_millicents": 5000,
            "input_tokens_per_second": "1000",
            "output_tokens_per_second": "1000",
            "ruleset_version": "2026-09-25.2",
        }
    )
    assert from_floor["reference_cents"] == floor["reserve_cents"] - floor["aiuditor_review_per_hour_billed_cents"]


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
    assert floor["reserve_cents"] == plain["reserve_cents"] + 5


def test_calibration_api_measured_zero_sold_emits_per_request_millicents():
    body = price_aiuditor_review_calibration(
        {
            "method": "measured",
            "customer_review_cost_usd": "10",
            "tokens_sold": 0,
            "hours_sold": "0",
            "token_model_review_count": 100,
        }
    )
    assert body["review_per_request_millicents"] == 10_000


def test_calibration_api_measured_with_fractional_hours():
    body = price_aiuditor_review_calibration(
        {
            "method": "measured",
            "customer_review_cost_usd": "2",
            "tokens_sold": 0,
            "hours_sold": "1.5",
            "hourly_model_review_count": 4,
        }
    )
    assert body["review_per_hour_cents"] == ceil_cents(Decimal("2") / Decimal("1.5"))


def test_pinned_ruleset_upgrades_aiuditor_section_after_effective():
    pinned = load_ruleset("2026-09-25.2")
    assert "aiuditor" not in pinned.raw
    before = with_aiuditor_from_active(pinned, datetime(2026, 10, 1, tzinfo=timezone.utc))
    assert "aiuditor" not in before.raw
    after = with_aiuditor_from_active(pinned, datetime(2027, 6, 1, tzinfo=timezone.utc))
    assert isinstance(after.raw.get("aiuditor"), dict)


def test_pinned_zero_aiuditor_ruleset_upgrades_to_active_estimate():
    pinned = load_ruleset("2026-12-31.1")
    after = with_aiuditor_from_active(pinned, datetime(2027, 6, 1, tzinfo=timezone.utc))
    assert after.raw["aiuditor"]["review_per_request_millicents"] == 42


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


def test_calibrate_rejects_nonzero_per_type_costs_when_total_is_zero():
    with pytest.raises(ValueError, match="customer_review_cost_usd is zero"):
        calibrate_from_measured(
            customer_review_cost_usd=Decimal(0),
            tokens_sold=100,
            hours_sold=Decimal("1"),
            customer_review_cost_token_usd=Decimal("1"),
            customer_review_cost_hour_usd=Decimal(0),
        )


def test_calibrate_rejects_positive_token_cost_with_zero_token_model_review_count():
    with pytest.raises(ValueError, match="token_model_review_count is zero"):
        calibrate_from_measured(
            customer_review_cost_usd=Decimal("10"),
            tokens_sold=100,
            hours_sold=Decimal(0),
            customer_review_cost_token_usd=Decimal("10"),
            customer_review_cost_hour_usd=Decimal(0),
            token_model_review_count=0,
        )


def test_round_reserve_only_pool_applies_review_without_take():
    round_body = price_realtime(
        {
            "round_id": "r-reserve-only-review",
            "ruleset_version": "2026-09-25.2",
            "pools": [
                {
                    "pool_id": "h100@default",
                    "class_id": "h100",
                    "region": "default",
                    "supply_hours": "1",
                    "n_hosts": 3,
                    "reserve_cents": 120,
                    "aiuditor_review_per_hour_cents": 5,
                    "prev_base_cents": 120,
                    "trailing_util_24h": "0.2",
                }
            ],
            "orders": [],
        }
    )
    assert round_body["pools"][0]["reserve_cents"] == 125
    assert round_body["pools"][0]["reserve_includes_aiuditor_review"] is True


def test_calibration_api_rejects_empty_denominators():
    with pytest.raises(EngineError):
        price_aiuditor_review_calibration(
            {
                "method": "measured",
                "tokens_sold": 0,
                "hours_sold": "0",
                "customer_review_cost_usd": "1",
                "hourly_model_review_count": 1,
            }
        )