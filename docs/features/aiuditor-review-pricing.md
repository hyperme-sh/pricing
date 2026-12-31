# AIuditor review cost in prices

Customer `aiuditor.review` model reviews are metered in Plane (`plane_ai_review_usage`, class
`aiuditor.review` only). Platform-paid `aiuditor.internal_evaluation` is excluded. Review cost is
built into normal per-token and hourly quotes—not a separate line item or renter ledger
debit ([AIuditor content review](https://github.com/hyperme-sh/docs/blob/main/design/aiuditor-content-review.md)).

## Calibration

`POST /v1/aiuditor-review/calibrate` (authenticated) turns Plane aggregates into cent components:

| `method` | Inputs | Output |
| --- | --- | --- |
| `measured` | `customer_review_cost_usd` (sum of non-`platform_only` `aiuditor.review` usage), `tokens_sold`, `hours_sold` (fractional hours allowed) | `review_per_1k_cents`, `review_per_hour_cents`, plus `review_cost_token_share_usd` / `review_cost_hour_share_usd` |

Measured spend is split by reviewed volume from the Plane ``plane_ai_review_usage``
aggregate (per sales type), not by raw ``tokens_sold`` / ``hours_sold``. Supply
``token_review_count`` and ``hourly_review_count``, or per-type measured USD
``customer_review_cost_token_usd`` and ``customer_review_cost_hour_usd``. With
counts:

`cost_token = customer_review_cost_usd × token_review_count / (token_review_count + hourly_review_count)`
(and the symmetric hour share). A single non-zero sales type receives the full cost.
| `estimated` | Optional `model_costs` / `reviewer_model` (else gpt-4o-mini list fallback), design overhead `2200` / `150` | `review_per_request_millicents`, `review_per_hour_cents` `0` until reviews/hour is sourced |

Estimated calibration uses ``cost_per_review_usd`` with ``complete_flat_usd`` when set (Plane
shape). Measured calibration **rejects** orphaned split cost and a zero total with non-zero
per-type costs.

Publish `review_per_request_millicents` and `review_per_hour_cents` in a new immutable ruleset
under `pricing_core/rulesets/`. Ruleset `2026-12-31.3` ships **42** millicents per reviewed
request ($0.00042 at gpt-4o-mini list rates). Deprecated `review_per_1k_*` fields stay **0**.
Measured calibration replaces the estimate when Plane volume is available.

**Interim model:** [gpt-4o-mini](https://developers.openai.com/api/docs/models/gpt-4o-mini)
(deprecated). **Planned replacement:** [GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna).
Recalculate published millicents before gpt-4o-mini shutdown.

## Quotes

- **`POST /v1/token-prices`:** strips the billed hourly review component from `reserve_cents` when
  inferring the inference reference. Returns flat ``aiuditor_review_per_request_millicents`` at
  cost (not grossed up by take). Inference per-1k input/output quotes are unchanged by review.
- **`POST /v1/floors`** and pool reserves: optional `aiuditor_review_per_hour_cents` may raise the
  ruleset component (`max(ruleset, override)`; omitted or null uses the ruleset). Hourly review
  passes through at cost into the reserve, grossing up only processor fees when they apply. Until
  a throughput source exists, published `review_per_hour_cents` is **0** and hourly prices do
  **not** include review cost in transparency summaries.
- **Pinned rulesets:** a version that omits `aiuditor`, or pins only zero components (for example
  `2026-12-31.1`), is upgraded from the ruleset active at `round_start` once the review ruleset is
  effective.
- **Round pools:** responses include `reserve_includes_aiuditor_review` for token-quote callers.
- **Fallback routes** include the same per-request review component when published.

Allowed-model lists do not affect AIuditor; pricing does not model customer model pins for reviews.

## Operator dependencies

Plane `AI_REVIEW_MODEL_COSTS_JSON` must be set for live review attempts. Measured calibration and
custom estimates use operator-supplied rates in that JSON shape. Published rulesets embed interim
gpt-4o-mini list rates when deploy config does not name a model.