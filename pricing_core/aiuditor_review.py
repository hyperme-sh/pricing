"""AIuditor customer review cost in normal prices.

Plane meters ``aiuditor.review`` attempts (excluding platform-only and
``aiuditor.internal_evaluation``). Pricing divides measured customer-review
cost by tokens sold and by hours sold and bakes the resulting variable
component into per-1,000-token and hourly quotes.

Capacity planning uses the token budget in
``design/aiuditor-content-review.md`` (about 2,350 tokens per model review)
and operator model rates in the same shape as Plane ``AI_REVIEW_MODEL_COSTS_JSON``.
"""

from __future__ import annotations

from decimal import Decimal

from pricing_core.money import ceil_cents, parse_decimal


def _quantize_cost_usd(value: Decimal) -> Decimal:
    q = Decimal("0.0000000001")
    return value.quantize(q)


def model_costs_from_object(raw: object) -> dict[str, dict[str, Decimal]]:
    """Parse ``AI_REVIEW_MODEL_COSTS_JSON``-shaped model rates."""
    if not isinstance(raw, dict):
        raise ValueError("model_costs must be a JSON object")
    rates: dict[str, dict[str, Decimal]] = {}
    for name, spec in raw.items():
        if not isinstance(spec, dict):
            raise ValueError("each model cost entry must be an object")
        rates[str(name)] = {
            "input_per_million": _non_negative_rate(spec, "input_per_million"),
            "output_per_million": _non_negative_rate(spec, "output_per_million"),
            "complete_flat_usd": _non_negative_rate(spec, "complete_flat_usd"),
        }
    return rates


def _non_negative_rate(spec: dict, key: str) -> Decimal:
    raw = spec.get(key, 0)
    try:
        value = parse_decimal(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"model rate {key!r} is invalid") from exc
    if not value.is_finite() or value < 0:
        raise ValueError(f"model rate {key!r} must be a non-negative finite decimal")
    return value


def resolve_model_rates(rates: dict[str, dict[str, Decimal]], model: str) -> dict[str, Decimal]:
    spec = rates.get(model)
    if spec is None:
        spec = rates.get("default")
    if spec is None:
        raise ValueError(f"model {model!r} has no rate and no default entry")
    return spec


def cost_per_review_usd(
    *,
    model_costs: dict[str, dict[str, Decimal]],
    reviewer_model: str,
    input_tokens: int,
    output_tokens: int,
    use_complete_flat: bool = True,
) -> Decimal:
    """Mirror Plane ``compute_attempt_cost`` for planning estimates."""
    if input_tokens < 0 or output_tokens < 0:
        raise ValueError("token counts must be non-negative")
    spec = resolve_model_rates(model_costs, reviewer_model)
    if use_complete_flat and spec["complete_flat_usd"] > 0:
        return _quantize_cost_usd(spec["complete_flat_usd"])
    million = Decimal(1_000_000)
    value = (
        Decimal(input_tokens) * spec["input_per_million"] / million
        + Decimal(output_tokens) * spec["output_per_million"] / million
    )
    return _quantize_cost_usd(value)


def calibrate_from_measured(
    *,
    customer_review_cost_usd: Decimal | str,
    tokens_sold: int,
    hours_sold: int,
) -> dict[str, int | str]:
    """Turn measured ``aiuditor.review`` spend into per-1k and per-hour cost cents."""
    cost = parse_decimal(customer_review_cost_usd)
    if cost < 0:
        raise ValueError("customer_review_cost_usd must be >= 0")
    if tokens_sold == 0 and hours_sold == 0:
        raise ValueError("tokens_sold or hours_sold must be positive")
    review_per_1k_cents = 0
    review_per_hour_cents = 0
    if tokens_sold > 0:
        dollars_per_1k = (cost / Decimal(tokens_sold)) * Decimal(1000)
        review_per_1k_cents = ceil_cents(dollars_per_1k)
    if hours_sold > 0:
        review_per_hour_cents = ceil_cents(cost / Decimal(hours_sold))
    return {
        "customer_review_cost_usd": _cost_str(cost),
        "tokens_sold": str(tokens_sold),
        "hours_sold": str(hours_sold),
        "review_per_1k_cents": review_per_1k_cents,
        "review_per_hour_cents": review_per_hour_cents,
        "method": "measured",
    }


def estimate_calibration(
    *,
    model_costs: dict[str, dict[str, Decimal]],
    reviewer_model: str,
    input_tokens_per_review: int,
    output_tokens_per_review: int,
    inference_bodies: int,
    review_fraction: Decimal | str,
    tokens_sold: int,
    hours_sold: int,
) -> dict[str, int | str]:
    """Plan review cost before measured volume, using design-sized reviews per body."""
    fraction = parse_decimal(review_fraction)
    if not (Decimal(0) <= fraction <= 1):
        raise ValueError("review_fraction must be in [0, 1]")
    if inference_bodies < 0:
        raise ValueError("inference_bodies must be >= 0")
    if tokens_sold == 0 and hours_sold == 0:
        raise ValueError("tokens_sold or hours_sold must be positive")
    per_review = cost_per_review_usd(
        model_costs=model_costs,
        reviewer_model=reviewer_model,
        input_tokens=input_tokens_per_review,
        output_tokens=output_tokens_per_review,
    )
    reviewed_bodies = Decimal(inference_bodies) * fraction
    total = _quantize_cost_usd(per_review * reviewed_bodies)
    calibrated = calibrate_from_measured(
        customer_review_cost_usd=total,
        tokens_sold=tokens_sold,
        hours_sold=hours_sold,
    )
    calibrated["method"] = "estimated"
    calibrated["cost_per_review_usd"] = _cost_str(per_review)
    calibrated["reviewed_bodies"] = _plain(reviewed_bodies)
    calibrated["review_fraction"] = _plain(fraction)
    calibrated["reviewer_model"] = reviewer_model
    return calibrated


def gross_up_component_cents(
    cost_cents: int,
    take: Decimal,
    *,
    processor_pct: Decimal = Decimal(0),
) -> int:
    """Ceiling gross-up so the component survives take and optional processor fees."""
    if cost_cents < 0:
        raise ValueError("cost_cents must be >= 0")
    if not (Decimal(0) <= take < 1):
        raise ValueError("take must be in [0, 1)")
    if not (Decimal(0) <= processor_pct < 1):
        raise ValueError("processor_pct must be in [0, 1)")
    denominator = Decimal(1) - take - processor_pct
    if denominator <= 0:
        raise ValueError("take plus processor_pct must be below 1")
    if cost_cents == 0:
        return 0
    dollars = Decimal(cost_cents) / Decimal(100)
    return ceil_cents(dollars / denominator)


def review_components_from_ruleset(raw: dict) -> tuple[int, int]:
    """Read published review cost cents from a ruleset (zero when absent)."""
    section = raw.get("aiuditor")
    if not isinstance(section, dict):
        return 0, 0
    per_1k = section.get("review_per_1k_cents", 0)
    per_hour = section.get("review_per_hour_cents", 0)
    return _as_cents(per_1k, "aiuditor.review_per_1k_cents"), _as_cents(
        per_hour, "aiuditor.review_per_hour_cents"
    )


def _as_cents(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} must be a non-negative integer number of cents")
    return value


def _cost_str(value: Decimal) -> str:
    return format(_quantize_cost_usd(value).normalize(), "f")


def _plain(number: Decimal) -> str:
    text = format(number.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"