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
Plane ``plane_ai_review_usage`` aggregate (``token_model_review_count``,
``hourly_model_review_count`` — model-reviewed attempts only). When only counts
and a total are supplied:

    w_token = token_model_review_count
    w_hour  = hourly_model_review_count
    cost_token = customer_review_cost_usd × w_token / (w_token + w_hour)
    cost_hour  = customer_review_cost_usd × w_hour / (w_token + w_hour)

Token-path measured calibration emits ``review_per_request_millicents`` as
half-even millicents of ``cost_token / token_model_review_count``. Per-hour cent
components ceil from ``cost_hour / hours_sold``. A single non-zero sales type
receives the full cost.

The flat charge applies only when a **model** review actually runs—not for
rules-only, ``deterministic_only``, cached, or replayed outcomes. Pricing
returns the unit millicent rate; the billing consumer adds it once per
model-reviewed request.

Published token quotes expose that rate at **cost** (not grossed up by take).
Hourly reserves may carry a separate ``review_per_hour_cents`` component when
calibrated; until then hourly review is zero.

Rulesets may still carry deprecated ``review_per_1k_*`` fields (always zero
for new publications). Use ``review_per_request_millicents`` (thousandths of
a cent per request).
"""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal

from pricing_core.money import ceil_cents, dec_str, half_even_cents, parse_decimal

DESIGN_REVIEW_CONTENT_TOKEN_CAP = 2000
"""Max request content tokens sent to the reviewer (design/aiuditor-content-review)."""

# Fallback when neither ai-service deploy config nor Plane JSON names a production model.
GPT_4O_MINI_LIST_RATES = {
    "input_per_million": Decimal("0.15"),
    "output_per_million": Decimal("0.60"),
    "complete_flat_usd": Decimal(0),
}
GPT_4O_MINI_PRICE_SOURCE = (
    "https://developers.openai.com/api/docs/models/gpt-4o-mini "
    "($0.15/1M input, $0.60/1M output; deprecated; retrieved 2026-12-30)"
)
GPT_4O_MINI_REPLACEMENT_MODEL = "gpt-6-luna"
GPT_4O_MINI_REPLACEMENT_SOURCE = (
    "https://developers.openai.com/api/docs/models/gpt-6-luna "
    "(OpenAI's efficient model for focused, high-volume tasks; retrieved 2026-12-30)"
)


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
    token_model_review_count: int | None = None,
    hourly_model_review_count: int | None = None,
    cost_token_usd: Decimal | None = None,
    cost_hour_usd: Decimal | None = None,
) -> tuple[Decimal, Decimal]:
    """Allocate review cost by each sales type's share of model-reviewed volume."""
    if cost_token_usd is not None or cost_hour_usd is not None:
        if cost_token_usd is None or cost_hour_usd is None:
            raise ValueError(
                "customer_review_cost_token_usd and customer_review_cost_hour_usd must both be set"
            )
        if cost_token_usd < 0 or cost_hour_usd < 0:
            raise ValueError("per-sales-type review cost must be >= 0")
        if cost == 0 and (cost_token_usd > 0 or cost_hour_usd > 0):
            raise ValueError(
                "customer_review_cost_usd is zero but per-sales-type review costs are non-zero"
            )
        total_typed = _quantize_cost_usd(cost_token_usd + cost_hour_usd)
        if total_typed != _quantize_cost_usd(cost) and cost > 0:
            raise ValueError("per-sales-type review costs must sum to customer_review_cost_usd")
        return _quantize_cost_usd(cost_token_usd), _quantize_cost_usd(cost_hour_usd)
    if token_model_review_count is None and hourly_model_review_count is None:
        raise ValueError("token_model_review_count or hourly_model_review_count is required")
    token_reviews = 0 if token_model_review_count is None else token_model_review_count
    hour_reviews = 0 if hourly_model_review_count is None else hourly_model_review_count
    if token_reviews < 0 or hour_reviews < 0:
        raise ValueError("model review counts must be >= 0")
    if token_reviews == 0 and hour_reviews == 0:
        raise ValueError("token_model_review_count or hourly_model_review_count must be positive")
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
    token_model_review_count: int | None = None,
    hourly_model_review_count: int | None = None,
    customer_review_cost_token_usd: Decimal | str | None = None,
    customer_review_cost_hour_usd: Decimal | str | None = None,
) -> dict[str, int | str]:
    """Turn measured ``aiuditor.review`` spend into per-request millicents and per-hour cents."""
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
        token_model_review_count=token_model_review_count,
        hourly_model_review_count=hourly_model_review_count,
        cost_token_usd=cost_token_usd,
        cost_hour_usd=cost_hour_usd,
    )
    review_per_request_millicents = 0
    review_per_hour_cents = 0
    token_reviews = 0 if token_model_review_count is None else token_model_review_count
    if cost_token > 0:
        if token_reviews <= 0:
            raise ValueError(
                "token-attributed review cost is positive but token_model_review_count is zero; "
                "count only Plane aiuditor.review rows where a model review ran (not "
                "deterministic_only, rules-only, cached, or replayed zero-cost outcomes)"
            )
        per_review_usd = _quantize_cost_usd(cost_token / Decimal(token_reviews))
        review_per_request_millicents = usd_to_millicents(per_review_usd)
    if cost_hour > 0 and hours <= 0:
        raise ValueError(
            "hour-attributed review cost is positive but hours_sold is zero; "
            "supply per-sales-type review costs or increase hours_sold"
        )
    if hours > 0:
        review_per_hour_cents = ceil_cents(cost_hour / hours)
    body: dict[str, int | str] = {
        "customer_review_cost_usd": _cost_str(cost),
        "tokens_sold": str(tokens_sold),
        "hours_sold": dec_str(hours),
        "review_cost_token_share_usd": _cost_str(cost_token),
        "review_cost_hour_share_usd": _cost_str(cost_hour),
        "review_per_1k_cents": 0,
        "review_per_1k_millicents": 0,
        "review_per_request_millicents": review_per_request_millicents,
        "review_per_hour_cents": review_per_hour_cents,
        "method": "measured",
    }
    if token_model_review_count is not None:
        body["token_model_review_count"] = str(token_model_review_count)
    if hourly_model_review_count is not None:
        body["hourly_model_review_count"] = str(hourly_model_review_count)
    return body


REVIEW_FRACTION_MIN_EXPONENT = -6


def parse_review_fraction(value: Decimal | str) -> Decimal:
    """Parse a bounded [0, 1] review_fraction for estimated calibration echo."""
    fraction = parse_decimal(value)
    if not fraction.is_finite():
        raise ValueError("review_fraction must be a finite decimal")
    if not (Decimal(0) <= fraction <= 1):
        raise ValueError("review_fraction must be in [0, 1]")
    if fraction != 0 and fraction.as_tuple().exponent < REVIEW_FRACTION_MIN_EXPONENT:
        raise ValueError(
            "review_fraction must have at most 6 decimal places and must not use an exponent below 10^-6"
        )
    return fraction


def usd_to_millicents(usd: Decimal) -> int:
    """Thousandths of a cent for a USD amount (half-even)."""
    if usd < 0:
        raise ValueError("usd must be non-negative")
    return int((usd * Decimal(100_000)).to_integral_value(rounding=ROUND_HALF_EVEN))


def millicents_to_half_even_cents(millicents: int) -> int:
    if millicents < 0:
        raise ValueError("millicents must be non-negative")
    return half_even_cents(Decimal(millicents) / Decimal(100_000))


def estimate_calibration(
    *,
    model_costs: dict[str, dict[str, Decimal]],
    reviewer_model: str,
    tokens_per_review_input: int,
    tokens_per_review_output: int,
    request_tokens_per_body: int = DESIGN_REVIEW_CONTENT_TOKEN_CAP,
    review_fraction: Decimal | str = Decimal(1),
    content_token_cap: int = DESIGN_REVIEW_CONTENT_TOKEN_CAP,
    model_cost_source: str | None = None,
) -> dict[str, int | str]:
    """Plan flat per-request review millicents from one model review per body.

    ``review_fraction`` is echoed for aggregate volume projections only; the
    published unit rate is the full cost of one model review.
    """
    fraction = parse_review_fraction(review_fraction)
    per_review = cost_per_review_usd(
        model_costs=model_costs,
        reviewer_model=reviewer_model,
        input_tokens=tokens_per_review_input,
        output_tokens=tokens_per_review_output,
        use_complete_flat=True,
    )
    request_milli = usd_to_millicents(per_review)
    return {
        "method": "estimated",
        "reviewer_model": reviewer_model,
        "review_per_request_millicents": request_milli,
        "review_per_1k_millicents": 0,
        "review_per_1k_cents": 0,
        "review_per_hour_cents": 0,
        "cost_per_review_usd": _cost_str(per_review),
        "request_tokens_per_body": str(request_tokens_per_body),
        "content_token_cap": str(content_token_cap),
        "tokens_per_review_input": str(tokens_per_review_input),
        "tokens_per_review_output": str(tokens_per_review_output),
        "review_fraction": _plain(fraction),
        "model_cost_source": model_cost_source or "",
        "hourly_calibration": "pending",
    }


def gpt_4o_mini_estimate(
    *,
    tokens_per_review_input: int = 2200,
    tokens_per_review_output: int = 150,
    review_fraction: Decimal | str = Decimal(1),
) -> dict[str, int | str]:
    """Published-planning estimate when deploy config does not name a production reviewer model."""
    return estimate_calibration(
        model_costs={"gpt-4o-mini": dict(GPT_4O_MINI_LIST_RATES)},
        reviewer_model="gpt-4o-mini",
        tokens_per_review_input=tokens_per_review_input,
        tokens_per_review_output=tokens_per_review_output,
        review_fraction=review_fraction,
        model_cost_source=GPT_4O_MINI_PRICE_SOURCE,
    )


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


def review_pass_through_millicents(
    cost_millicents: int,
    *,
    processor_pct: Decimal = Decimal(0),
) -> int:
    if cost_millicents < 0:
        raise ValueError("cost_millicents must be >= 0")
    if cost_millicents == 0:
        return 0
    if processor_pct == 0:
        return cost_millicents
    dollars = Decimal(cost_millicents) / Decimal(100_000)
    billed = dollars / (Decimal(1) - processor_pct)
    return int((billed * Decimal(100_000)).to_integral_value(rounding=ROUND_HALF_EVEN))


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


def review_components_from_ruleset(raw: dict) -> tuple[int, int, int, int]:
    """Read published review components from a ruleset (zeros when absent)."""
    section = raw.get("aiuditor")
    if not isinstance(section, dict):
        return 0, 0, 0, 0
    per_1k = section.get("review_per_1k_cents", 0)
    per_hour = section.get("review_per_hour_cents", 0)
    per_1k_milli = section.get("review_per_1k_millicents", 0)
    per_request_milli = section.get("review_per_request_millicents", 0)
    return (
        _as_cents(per_1k, "aiuditor.review_per_1k_cents"),
        _as_millicents(per_1k_milli, "aiuditor.review_per_1k_millicents"),
        _as_cents(per_hour, "aiuditor.review_per_hour_cents"),
        _as_millicents(per_request_milli, "aiuditor.review_per_request_millicents"),
    )


def effective_review_per_request_millicents(override: int | None, ruleset_millicents: int) -> int:
    if override is None:
        return ruleset_millicents
    if isinstance(override, bool) or not isinstance(override, int) or override < 0:
        raise ValueError("review override must be a non-negative integer millicents")
    return max(ruleset_millicents, override)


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


def _as_millicents(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} must be a non-negative integer")
    return value


def aiuditor_section_effective_for_quotes(section: dict, _active_section: dict) -> bool:
    """Whether a pinned ``aiuditor`` block still carries review amounts for current quotes."""
    if not isinstance(section, dict):
        return False
    cents = int(section.get("review_per_1k_cents", 0) or 0)
    milli = int(section.get("review_per_1k_millicents", 0) or 0)
    req_milli = int(section.get("review_per_request_millicents", 0) or 0)
    hour = int(section.get("review_per_hour_cents", 0) or 0)
    if cents > 0 or milli > 0 or req_milli > 0 or hour > 0:
        return True
    calibration = section.get("calibration")
    return isinstance(calibration, dict) and calibration.get("method") == "measured"


def _cost_str(value: Decimal) -> str:
    return format(_quantize_cost_usd(value).normalize(), "f")


def _plain(number: Decimal) -> str:
    text = format(number.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"