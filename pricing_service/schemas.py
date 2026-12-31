"""Request and response models for the pricing HTTP API.

Decimal inputs are strings so a JSON number cannot become a binary float
before the core parses it. Money at the boundary is integer cents.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_AIUDITOR_REVIEW_PER_REQUEST_MILLICENTS_DESC = (
    "Unit price in thousandths of a cent for one model-reviewed request at cost (not grossed up "
    "by take). Applies only when a model review actually runs—not for rules-only, "
    "deterministic_only, cached, or replayed outcomes. Pricing returns this rate; the billing "
    "consumer adds it once per model-reviewed request."
)
_PLANE_MODEL_REVIEW_COUNT_DESC = (
    "Count of Plane aiuditor.review usage rows where a model review ran with positive customer "
    "cost for this sales type. Excludes deterministic_only, rules-only, cached, and replayed "
    "outcomes that did not invoke a billed model review."
)

_AIUDITOR_REVIEW_PER_REQUEST_BILLED_MILLICENTS_DESC = (
    "Billed unit price in thousandths of a cent per model-reviewed request. Equals "
    "aiuditor_review_per_request_millicents (pass-through at cost; no processor fee on per-request "
    "review). Processor fees apply only to hourly AIuditor reserves when configured. Same "
    "applicability: model review only; billing consumer adds once per qualifying request."
)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BoostIn(_Model):
    applied: str = "1.3"
    direction: Literal[-1, 0, 1] = 0
    prev_trail: str | None = None


class BoostOut(_Model):
    applied: str
    direction: int
    prev_trail: str | None = None


class RungIn(_Model):
    pool_id: str
    max_cents: int = Field(ge=0)
    willingness_cents: int | None = Field(default=None, ge=0)
    notify_cents: int | None = Field(default=None, ge=0)
    confirm_cents: int | None = Field(default=None, ge=0)
    auto_fallback_cents: int | None = Field(default=None, ge=0)
    stop_cents: int | None = Field(default=None, ge=0)


class PainIn(_Model):
    fallen_back: dict[str, bool] = Field(default_factory=dict)
    confirmed: bool = False
    notify_count: int = Field(default=0, ge=0)


class OrderIn(_Model):
    order_id: str
    org_id: str
    lottery: int = Field(default=0, ge=0)
    tip_cents: int = Field(default=0, ge=0)
    hours: str
    tier_rank: int = 0
    rungs: list[RungIn] = Field(min_length=1)
    pain: PainIn | None = None


class SupplyTierIn(_Model):
    reserve_cents: int = Field(ge=0)
    hours: str


class AiuditorReviewCalibrateIn(_Model):
    method: Literal["measured", "estimated"] = "measured"
    customer_review_cost_usd: str | None = None
    customer_review_cost_token_usd: str | None = None
    customer_review_cost_hour_usd: str | None = None
    token_model_review_count: int | None = Field(
        default=None,
        ge=0,
        description=_PLANE_MODEL_REVIEW_COUNT_DESC + " Token sales attribution.",
    )
    hourly_model_review_count: int | None = Field(
        default=None,
        ge=0,
        description=_PLANE_MODEL_REVIEW_COUNT_DESC + " Hourly sales attribution.",
    )
    tokens_sold: int | None = Field(
        default=None,
        ge=0,
        description=(
            "Required for measured calibration (may be zero when calibrating per-request "
            "millicents only). Optional for estimated."
        ),
    )
    hours_sold: str | None = Field(
        default=None,
        description=(
            "Hours sold in the calibration window. Required for measured (may be zero when "
            "calibrating per-request millicents only). Optional for estimated."
        ),
    )
    model_costs: dict[str, dict[str, str | int | float]] | None = None
    reviewer_model: str | None = None
    input_tokens_per_review: int = Field(default=2200, ge=0)
    output_tokens_per_review: int = Field(default=150, ge=0)
    request_tokens_per_body: int = Field(
        default=2000,
        ge=1,
        description="Design content token cap (default 2000) recorded on estimated calibration output.",
    )
    model_cost_source: str | None = None
    review_fraction: str = Field(
        default="1",
        description=(
            "Fraction of requests that trigger a model review, for aggregate volume projections only; "
            "does not scale review_per_request_millicents. At most 6 decimal places; exponent not below 10^-6."
        ),
    )

    @field_validator("review_fraction")
    @classmethod
    def bound_review_fraction(cls, value: str) -> str:
        from pricing_core.aiuditor_review import parse_review_fraction

        parse_review_fraction(value)
        return value

    @model_validator(mode="after")
    def calibration_inputs(self) -> "AiuditorReviewCalibrateIn":
        from pricing_core.money import parse_decimal

        if self.method == "measured":
            if self.hours_sold is None:
                raise ValueError("hours_sold is required for measured calibration")
            if self.tokens_sold is None:
                raise ValueError("tokens_sold is required for measured calibration")
        hours = parse_decimal(self.hours_sold if self.hours_sold is not None else "0")
        if hours < 0:
            raise ValueError("hours_sold must be >= 0")
        if self.method == "measured" and self.customer_review_cost_usd is None:
            raise ValueError("customer_review_cost_usd is required when method is measured")
        if self.method == "measured":
            typed = self.customer_review_cost_token_usd is not None or self.customer_review_cost_hour_usd is not None
            if not typed:
                token_reviews = self.token_model_review_count or 0
                hour_reviews = self.hourly_model_review_count or 0
                if token_reviews == 0 and hour_reviews == 0:
                    raise ValueError(
                        "token_model_review_count or hourly_model_review_count is required "
                        "for measured calibration"
                    )
        return self


class AiuditorReviewCalibrateOut(_Model):
    engine_version: str
    method: str
    review_per_1k_cents: int = 0
    review_per_hour_cents: int
    review_per_1k_millicents: int | None = None
    review_per_request_millicents: int | None = Field(
        default=None,
        description=_AIUDITOR_REVIEW_PER_REQUEST_MILLICENTS_DESC,
    )
    customer_review_cost_usd: str | None = None
    tokens_sold: str | None = None
    hours_sold: str | None = None
    review_cost_token_share_usd: str | None = None
    review_cost_hour_share_usd: str | None = None
    token_model_review_count: str | None = Field(
        default=None,
        description=_PLANE_MODEL_REVIEW_COUNT_DESC + " Echoed from measured input.",
    )
    hourly_model_review_count: str | None = Field(
        default=None,
        description=_PLANE_MODEL_REVIEW_COUNT_DESC + " Echoed from measured input.",
    )
    cost_per_review_usd: str | None = None
    request_tokens_per_body: str | None = None
    review_fraction: str | None = None
    reviewer_model: str | None = None
    model_cost_source: str | None = None
    hourly_calibration: str | None = None
    content_token_cap: str | None = None
    tokens_per_review_input: str | None = None
    tokens_per_review_output: str | None = None
    request_hash: str
    idempotency_key: str | None = None


class PoolIn(_Model):
    pool_id: str
    class_id: str
    region: str
    supply_hours: str | None = None
    n_hosts: int = Field(ge=0)
    reserve_cents: int | None = Field(default=None, ge=0)
    supply_tiers: list[SupplyTierIn] | None = Field(default=None, min_length=1)
    prev_base_cents: int = Field(ge=0)
    trailing_util_24h: str
    day_ahead_median_7d_cents: int | None = Field(default=None, ge=0)
    offered_hours: str | None = None
    floor_cents: int | None = Field(default=None, ge=0)
    floor_usd: str | None = None
    take: str | None = None
    processor_pct: str | None = None
    processor_fixed_cents: int | None = Field(default=None, ge=0)
    expected_hours_per_txn: str | None = None
    ema_cents: int | None = Field(default=None, ge=0)
    boost: BoostIn | None = None
    aiuditor_review_per_hour_cents: int | None = Field(default=None, ge=0)
    reserve_includes_aiuditor_review: bool | None = Field(
        default=None,
        description="True when reserve_cents already includes the billed hourly AIuditor component.",
    )

    @model_validator(mode="after")
    def one_supply_form(self) -> "PoolIn":
        if self.supply_tiers:
            return self
        if not self.supply_hours or self.reserve_cents is None:
            raise ValueError("supply_hours and reserve_cents are required when supply_tiers is omitted")
        return self


class RoundIn(_Model):
    round_id: str
    round_start: str | None = None
    ruleset_version: str | None = None
    degraded: bool = Field(
        default=False,
        description="Hold the base and freeze boost and utilization memory. Day-ahead is refused.",
    )
    processor_pct: str | None = None
    processor_fixed_cents: int | None = Field(default=None, ge=0)
    expected_hours_per_txn: str | None = None
    pools: list[PoolIn] = Field(min_length=1)
    orders: list[OrderIn]


class FloorIn(_Model):
    ruleset_version: str | None = None
    aiuditor_review_per_hour_cents: int | None = Field(default=None, ge=0)
    loaded_kw: str
    tariff_per_kwh: str
    overhead: str
    capex: str
    residual: str | None = None
    u: str | None = None
    host_margin: str | None = None
    take: str
    boost: str
    processor_pct: str | None = None
    processor_fixed_cents: int | None = Field(default=None, ge=0)
    expected_hours_per_txn: str | None = None


class TokenPriceIn(_Model):
    ruleset_version: str | None = None
    pool_id: str | None = None
    class_id: str | None = None
    model_id: str | None = None
    base_cents: int = Field(ge=0)
    reserve_cents: int = Field(ge=0)
    take: str = Field(description="P2's own take for this model. The engine has no default fee.")
    input_tokens_per_second: str
    output_tokens_per_second: str
    u_batch: str = "1"
    aiuditor_review_per_request_millicents: int | None = Field(
        default=None,
        ge=0,
        description=_AIUDITOR_REVIEW_PER_REQUEST_MILLICENTS_DESC,
    )
    aiuditor_review_per_hour_cents: int | None = Field(default=None, ge=0)
    reserve_includes_aiuditor_review: bool | None = Field(
        default=None,
        description="True when base/reserve already include the billed hourly AIuditor component.",
    )
    processor_pct: str | None = None


class FillOut(_Model):
    order_id: str
    org_id: str
    pool_id: str
    rung_index: int
    hours: str
    pay_cents: int = Field(description="Per box-hour clearing price. Does not include the tip.")
    tip_cents: int = Field(
        description="Per box-hour priority tip actually charged. Zero unless the pool is scarce."
    )
    tip_total_cents: int = Field(description="tip_cents × hours, half-even to a cent.")
    total_cents: int = Field(description="pay_cents × hours + tip_total_cents.")
    price_lock_hours: str | None = Field(
        default=None,
        description="Real-time only. Hours this fill's clearing price stays locked, at most lock_hours_max.",
    )


class UnfilledOut(_Model):
    order_id: str
    org_id: str
    hours: str


class PoolOut(_Model):
    pool_id: str
    class_id: str
    region: str
    base_cents: int
    next_base_cents: int
    reserve_cents: int
    cap_cents: int
    utilization: str
    scarce: bool
    org_cap_applied: bool = Field(description="The 25% scarce-pool org cap bound at least one org.")
    rationed: bool
    boost_active: bool = Field(description="The floor boost multiple in force is above 1.")
    boost_multiple: str = Field(description="Current floor-boost multiple. Safe to show customers.")
    at_cap: bool = Field(description="The live price is at or above the spike cap.")
    at_floor: bool = Field(description="The live price is at the floor-based reserve, the minimum price.")
    degraded: bool = Field(description="True when this round held the base and froze boost and utilization memory.")
    ruleset_version: str = Field(description="Ruleset that priced this pool. Stamp it on the receipt.")
    demand_hours: str
    supply_hours: str
    supply_clamped: bool
    reserve_source: str
    reserve_includes_aiuditor_review: bool = Field(
        default=False,
        description="True when this pool's reserve includes billed hourly AIuditor review.",
    )
    boost: BoostOut
    next_ema_cents: int


class RoundOut(_Model):
    engine_version: str
    ruleset_version: str
    round_id: str
    round_start: str | None = None
    passes: int
    hit_iteration_cap: bool
    price_lock_hours_max: int = Field(description="Ruleset cap on a real-time price lock, in hours.")
    pools: list[PoolOut]
    fills: list[FillOut]
    unfilled: list[UnfilledOut]
    pain_by_order: dict[str, PainIn]
    upgrade_applied: bool | None = None
    upgrade_gains: int | None = None
    request_hash: str
    idempotency_key: str | None = None


class FloorOut(_Model):
    engine_version: str
    ruleset_version: str
    floor_cents: int
    reserve_cents: int
    reserve_includes_aiuditor_review: bool = Field(
        default=False,
        description="True when reserve_cents already includes the billed hourly AIuditor component.",
    )
    aiuditor_review_per_hour_cents: int = 0
    aiuditor_review_per_hour_billed_cents: int = Field(
        default=0,
        description="Hourly review cents billed into the reserve at cost (processor gross-up only).",
    )
    floor_usd: str
    reserve_usd: str
    u_used: str
    boost_used: str
    processor_pct: str
    processor_fixed_cents: int
    expected_hours_per_txn: str | None = None
    request_hash: str
    idempotency_key: str | None = None


class TokenPriceOut(_Model):
    engine_version: str
    ruleset_version: str
    pool_id: str | None = None
    class_id: str | None = None
    model_id: str | None = None
    take: str
    base_cents: int
    reserve_cents: int
    reference_cents: int = Field(description="max(reserve, base), before the take gross-up.")
    billed_hour_cents: int = Field(description="Ceiling of reference / (1 − take). The hour a renter is billed from.")
    input_per_1k_cents: int
    output_per_1k_cents: int
    loaded_hour_min_cents: int = Field(description="The pool reserve. A host hour is not priced below this.")
    u_batch: str
    aiuditor_review_per_request_millicents: int = Field(
        default=0,
        description=_AIUDITOR_REVIEW_PER_REQUEST_MILLICENTS_DESC,
    )
    aiuditor_review_per_request_billed_millicents: int = Field(
        default=0,
        description=_AIUDITOR_REVIEW_PER_REQUEST_BILLED_MILLICENTS_DESC,
    )
    request_hash: str
    idempotency_key: str | None = None


class RulesetEntry(_Model):
    version: str
    effective_from: str


class RulesetListOut(_Model):
    engine_version: str
    default: str
    rulesets: list[RulesetEntry]


class ChangelogOut(_Model):
    previous_version: str | None
    summary: str


class ParameterOut(_Model):
    path: str
    value: str | int | bool
    customer_visible: bool = Field(
        description="True when a renter or host dashboard may render this parameter."
    )


class RulesetDetailOut(_Model):
    engine_version: str
    version: str
    active: bool
    effective_from: str
    changelog: ChangelogOut
    public_summary: list[str]
    customer_visible: dict[str, bool]
    parameters: list[ParameterOut]


class HealthOut(_Model):
    status: str
    engine_version: str
