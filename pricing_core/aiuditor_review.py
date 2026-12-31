"""AIuditor customer review cost in normal prices.

Plane meters ``aiuditor.review`` attempts (excluding platform-only and
``aiuditor.internal_evaluation``). Measured customer-review cost is split
across token and hourly sales by each type's share of reviewed volume, then
converted into per-1,000-token and per-hour cost cents for quotes.

Capacity planning uses the token budget in
``design/aiuditor-content-review.md`` (about 2,350 tokens per model review)
and operator model rates in the same shape as Plane ``AI_REVIEW_MODEL_COSTS_JSON``.

Measured split uses reviewed volume, not raw sales counts. Either supply
per-sales-type measured USD (``customer_review_cost_token_usd`` and
``customer_review_cost_hour_usd``) or per-sales-type review counts from the
Plane ``plane_ai_review_usage`` aggregate (``token_review_count``,
``hourly_review_count``). When only counts and a total are supplied:

    w_token = token_review_count
    w_hour  = hourly_review_count
    cost_token = customer_review_cost_usd × w_token / (w_token + w_hour)
    cost_hour  = customer_review_cost_usd × w_hour / (w_token + w_hour)

Per-1k and per-hour cent components ceil from ``cost_token / tokens_sold``
and ``cost_hour / hours_sold`` respectively. A single non-zero sales type
receives the full cost.
"""

from __future__ import annotations

from decimal import Decimal

from pricing_core.money import ceil_cents, dec_str, parse_decimal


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


def _split_measured_cost(
    cost: Decimal,
    *,
    token_review_count: int | None = None,
    hourly_review_count: int | None = None,
    cost_token_usd: Decimal | None = None,
    cost_hour_usd: Decimal | None = None,
) -> tuple[Decimal, Decimal]:
    """Allocate review cost by each sales type's share of reviewed volume."""
    if cost_token_usd is not None or cost_hour_usd is not None:
        if cost_token_usd is None or cost_hour_usd is None:
            raise ValueError(
                "customer_review_cost_token_usd and customer_review_cost_hour_usd must both be set"
            )
        if cost_token_usd < 0 or cost_hour_usd < 0:
            raise ValueError("per-sales-type review cost must be >= 0")
        total_typed = _quantize_cost_usd(cost_token_usd + cost_hour_usd)
        if total_typed != _quantize_cost_usd(cost) and cost > 0:
            raise ValueError("per-sales-type review costs must sum to customer_review_cost_usd")
        return _quantize_cost_usd(cost_token_usd), _quantize_cost_usd(cost_hour_usd)
    if token_review_count is None and hourly_review_count is None:
        raise ValueError("token_review_count or hourly_review_count is required")
    token_reviews = 0 if token_review_count is None else token_review_count
    hour_reviews = 0 if hourly_review_count is None else hourly_review_count
    if token_reviews < 0 or hour_reviews < 0:
        raise ValueError("review counts must be >= 0")
    if token_reviews == 0 and hour_reviews == 0:
        raise ValueError("token_review_count or hourly_review_count must be positive")
    weight_token = Decimal(token_reviews)
    weight_hour = Decimal(hour_reviews)
    if token_reviews > 0 and hour_reviews > 0:
        total = weight_token + weight_hour
        cost_token = _quantize_cost_usd(cost * weight_token / total)
        cost_hour = _quantize_cost_usd(cost * weight_hour / total)
        return cost_token, cost_hour
    if token_reviews > 0:
        return _quantize_cost_usd(cost), Decimal(0)
    return Decimal(0), _quantize_cost_usd(cost)


def calibrate_from_measured(
    *,
    customer_review_cost_usd: Decimal | str,
    tokens_sold: int,
    hours_sold: Decimal | str | int,
    token_review_count: int | None = None,
    hourly_review_count: int | None = None,
    customer_review_cost_token_usd: Decimal | str | None = None,
    customer_review_cost_hour_usd: Decimal | str | None = None,
) -> dict[str, int | str]:
    """Turn measured ``aiuditor.review`` spend into per-1k and per-hour cost cents."""
    cost = parse_decimal(customer_review_cost_usd)
    if cost < 0:
        raise ValueError("customer_review_cost_usd must be >= 0")
    hours = parse_decimal(hours_sold)
    cost_token_usd = (
        None if customer_review_cost_token_usd is None else parse_decimal(customer_review_cost_token_usd)
    )
    cost_hour_usd = (
        None if customer_review_cost_hour_usd is None else parse_decimal(customer_review_cost_hour_usd)
    )
    cost_token, cost_hour = _split_measured_cost(
        cost,
        token_review_count=token_review_count,
        hourly_review_count=hourly_review_count,
        cost_token_usd=cost_token_usd,
        cost_hour_usd=cost_hour_usd,
    )
    review_per_1k_cents = 0
    review_per_hour_cents = 0
    if tokens_sold > 0:
        dollars_per_1k = (cost_token / Decimal(tokens_sold)) * Decimal(1000)
        review_per_1k_cents = ceil_cents(dollars_per_1k)
    if hours > 0:
        review_per_hour_cents = ceil_cents(cost_hour / hours)
    body: dict[str, int | str] = {
        "customer_review_cost_usd": _cost_str(cost),
        "tokens_sold": str(tokens_sold),
        "hours_sold": dec_str(hours),
        "review_cost_token_share_usd": _cost_str(cost_token),
        "review_cost_hour_share_usd": _cost_str(cost_hour),
        "review_per_1k_cents": review_per_1k_cents,
        "review_per_hour_cents": review_per_hour_cents,
        "method": "measured",
    }
    if token_review_count is not None:
        body["token_review_count"] = str(token_review_count)
    if hourly_review_count is not None:
        body["hourly_review_count"] = str(hourly_review_count)
    return body


def estimate_calibration(
    *,
    model_costs: dict[str, dict[str, Decimal]],
    reviewer_model: str,
    input_tokens_per_review: int,
    output_tokens_per_review: int,
    inference_bodies: int,
    review_fraction: Decimal | str,
    tokens_sold: int,
    hours_sold: Decimal | str | int,
) -> dict[str, int | str]:
    """Plan review cost before measured volume, using design-sized reviews per body."""
    fraction = parse_decimal(review_fraction)
    if not (Decimal(0) <= fraction <= 1):
        raise ValueError("review_fraction must be in [0, 1]")
    if inference_bodies < 0:
        raise ValueError("inference_bodies must be >= 0")
    hours = parse_decimal(hours_sold)
    if tokens_sold == 0 and hours == 0:
        raise ValueError("tokens_sold or hours_sold must be positive")
    per_review = cost_per_review_usd(
        model_costs=model_costs,
        reviewer_model=reviewer_model,
        input_tokens=input_tokens_per_review,
        output_tokens=output_tokens_per_review,
    )
    reviewed_bodies = Decimal(inference_bodies) * fraction
    total = _quantize_cost_usd(per_review * reviewed_bodies)
    reviewed_int = max(int(reviewed_bodies), 1)
    if tokens_sold > 0 and hours > 0:
        token_reviews = max(reviewed_int // 2, 1)
        hourly_reviews = max(reviewed_int - token_reviews, 1)
    elif tokens_sold > 0:
        token_reviews, hourly_reviews = reviewed_int, 0
    else:
        token_reviews, hourly_reviews = 0, reviewed_int
    calibrated = calibrate_from_measured(
        customer_review_cost_usd=total,
        tokens_sold=tokens_sold,
        hours_sold=hours,
        token_review_count=token_reviews,
        hourly_review_count=hourly_reviews,
    )
    calibrated["method"] = "estimated"
    calibrated["cost_per_review_usd"] = _cost_str(per_review)
    calibrated["reviewed_bodies"] = _plain(reviewed_bodies)
    calibrated["review_fraction"] = _plain(fraction)
    calibrated["reviewer_model"] = reviewer_model
    return calibrated


def review_pass_through_cents(
    cost_cents: int,
    *,
    processor_pct: Decimal = Decimal(0),
) -> int:
    """Pass review cost through at cost; gross up only processor fees when they apply."""
    if cost_cents < 0:
        raise ValueError("cost_cents must be >= 0")
    if not (Decimal(0) <= processor_pct < 1):
        raise ValueError("processor_pct must be in [0, 1)")
    if cost_cents == 0:
        return 0
    if processor_pct == 0:
        return cost_cents
    dollars = Decimal(cost_cents) / Decimal(100)
    return ceil_cents(dollars / (Decimal(1) - processor_pct))


def gross_up_component_cents(
    cost_cents: int,
    take: Decimal,
    *,
    processor_pct: Decimal = Decimal(0),
) -> int:
    """Ceiling gross-up so a fee-bearing component survives take and processor fees.

    AIuditor review uses :func:`review_pass_through_cents` instead; inference prices
    still use this helper with ``take``.
    """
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


def effective_review_cents(override: int | None, ruleset_cents: int) -> int:
    """Per-pool or per-quote overrides may raise, never lower, the ruleset component."""
    if override is None:
        return ruleset_cents
    if isinstance(override, bool) or not isinstance(override, int) or override < 0:
        raise ValueError("review override must be a non-negative integer number of cents")
    return max(ruleset_cents, override)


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