# AIuditor review cost in prices

Customer `aiuditor.review` model reviews are metered in Plane (`plane_ai_review_usage`, class
`aiuditor.review` only). Platform-paid `aiuditor.internal_evaluation` is excluded. Review cost is
built into normal hourly and per-1,000-token quotes—not a separate line item or renter ledger
debit ([AIuditor content review](https://github.com/hyperme-sh/docs/blob/main/design/aiuditor-content-review.md)).

## Calibration

`POST /v1/aiuditor-review/calibrate` (authenticated) turns Plane aggregates into cent components:

| `method` | Inputs | Output |
| --- | --- | --- |
| `measured` | `customer_review_cost_usd` (sum of non-`platform_only` `aiuditor.review` usage), `tokens_sold`, `hours_sold` | `review_per_1k_cents`, `review_per_hour_cents` |
| `estimated` | `model_costs` (same shape as Plane `AI_REVIEW_MODEL_COSTS_JSON`), `reviewer_model`, `inference_bodies`, `review_fraction`, plus `tokens_sold` / `hours_sold` | Same, using the design token budget defaults (`2200` input + `150` output per review) |

Publish calibrated `review_per_1k_cents` and `review_per_hour_cents` in a new immutable ruleset under
`pricing_core/rulesets/`. Ruleset `2026-12-31.1` ships zeros until calibration amounts are set.

## Quotes

- **`POST /v1/token-prices`:** adds grossed-up `aiuditor_review_per_1k_cents` equally to input and
  output per-1k quotes (`take` applies to the review component the same way as inference).
- **`POST /v1/floors`** and pool `reserve_cents` on rounds: optional `aiuditor_review_per_hour_cents`
  (request override or ruleset) increases the reserve after gross-up.

Allowed-model lists do not affect AIuditor; pricing does not model customer model pins for reviews.

## Operator dependencies

Plane `AI_REVIEW_MODEL_COSTS_JSON` must be set for live review attempts. Pricing does not embed
reviewer model rates; estimates and calibration inputs use operator-supplied rates matching that
JSON.