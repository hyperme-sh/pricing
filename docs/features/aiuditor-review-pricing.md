# AIuditor review cost in prices

Customer **model** `aiuditor.review` usage is metered in Plane (`plane_ai_review_usage`, class
`aiuditor.review` only). Platform-paid `aiuditor.internal_evaluation` is excluded. Token quotes
expose a **separate** flat unit rate per model-reviewed request; hourly review is **not**
published yet (`review_per_hour_cents` is **0** until throughput is calibrated). Pricing returns
unit prices only—the billing consumer adds the per-request millicents once when a model review
actually runs ([AIuditor content review](https://github.com/hyperme-sh/docs/blob/main/design/aiuditor-content-review.md)).

The flat charge applies **only** when a model review actually runs—not for rules-only,
`deterministic_only`, cached, or replayed outcomes.

## Plane counts for measured calibration

Measured inputs use **model-reviewed attempts only**, not every Plane usage row:

| Field | Counts |
| --- | --- |
| `token_model_review_count` | `plane_ai_review_usage` rows attributed to token sales where a **model** review ran with positive customer cost |
| `hourly_model_review_count` | Same for hourly sales |

**Exclude** `deterministic_only`, rules-only, cached, and replayed outcomes that did not invoke a
billed model review. Dividing measured cost by total attempt count (including zero-cost rows)
understates the unit rate.

## Calibration

`POST /v1/aiuditor-review/calibrate` (authenticated) turns Plane aggregates into published
components:

| `method` | Inputs | Output |
| --- | --- | --- |
| `measured` | `customer_review_cost_usd` (sum of non-`platform_only` `aiuditor.review` usage), `token_model_review_count` / `hourly_model_review_count`, `hours_sold` for the hour path | `review_per_request_millicents` (token path), `review_per_hour_cents`, plus cost shares |
| `estimated` | Optional `model_costs` / `reviewer_model` (else gpt-4o-mini list fallback), design overhead `2200` / `150` | `review_per_request_millicents`, `review_per_hour_cents` `0` until reviews/hour is sourced |

Measured spend is split by model-reviewed volume from Plane, not by raw ``tokens_sold``.
Token-path millicents are half-even ``cost_token / token_model_review_count``. Calibration
**rejects** positive token-attributed cost when `token_model_review_count` is zero.

Estimated calibration uses ``cost_per_review_usd`` with ``complete_flat_usd`` when set (Plane
shape). Measured calibration **rejects** orphaned split cost and a zero total with non-zero
per-type costs.

Publish `review_per_request_millicents` and `review_per_hour_cents` in a new immutable ruleset
under `pricing_core/rulesets/`. Ruleset `2026-12-31.3` ships **42** millicents per
model-reviewed request at gpt-4o-mini list rates ($0.00042 for 2200/150 tokens). Deprecated
`review_per_1k_*` fields stay **0**. Measured calibration replaces the estimate when Plane
volume is available.

**Interim model:** [gpt-4o-mini](https://developers.openai.com/api/docs/models/gpt-4o-mini)
(deprecated). **Planned replacement:** [GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna)
($0.10/$0.50 per 1M in/out—about **30** millicents per review at the same 2200/150 overhead
before reasoning tokens). Recalculate published millicents before gpt-4o-mini shutdown.

## Quotes

- **`POST /v1/token-prices`:** strips the billed hourly review component from `reserve_cents` when
  inferring the inference reference. Returns ``aiuditor_review_per_request_millicents`` as a
  separate unit rate at cost (not grossed up by take). Inference per-1k input/output quotes are
  unchanged by review. Billing adds the rate once per model-reviewed request.
- **`POST /v1/floors`** and pool reserves: optional `aiuditor_review_per_hour_cents` may raise the
  ruleset component when hourly review is calibrated. Until throughput exists, published hourly
  review is **0**.
- **Pinned rulesets:** a version that omits `aiuditor`, or pins only zero components (for example
  `2026-12-31.1`), is upgraded from the ruleset active at `round_start` once the review ruleset is
  effective.
- **Round pools:** responses include `reserve_includes_aiuditor_review` for token-quote callers.
- **Fallback routes** return the same per-request unit rate when published.

Allowed-model lists do not affect AIuditor; pricing does not model customer model pins for reviews.

## Operator dependencies

Plane `AI_REVIEW_MODEL_COSTS_JSON` must be set for live review attempts. Measured calibration and
custom estimates use operator-supplied rates in that JSON shape. Published rulesets embed interim
gpt-4o-mini list rates when deploy config does not name a model.