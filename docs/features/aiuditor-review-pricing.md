# AIuditor review cost in prices

Customer `aiuditor.review` model reviews are metered in Plane (`plane_ai_review_usage`, class
`aiuditor.review` only). Platform-paid `aiuditor.internal_evaluation` is excluded. Review cost is
built into normal hourly and per-1,000-token quotes—not a separate line item or renter ledger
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
| `estimated` | Optional `model_costs` / `reviewer_model` (else gpt-4o-mini list fallback), `request_tokens_per_body` (default `2000`), design overhead `2200` / `150` | `review_per_1k_millicents`, half-even `review_per_1k_cents`, `review_per_hour_cents` `0` until reviews/hour is sourced |

Estimated per-1k uses ``review_usd_per_1k_request = cost_per_review_usd / request_tokens_per_body × 1000`` with ``review_input = tokens_per_review_input + min(request_tokens_per_body, 2000)``. Measured calibration **rejects** a positive token-attributed cost when `tokens_sold` is zero (and symmetrically for hours).

Publish `review_per_1k_cents` and `review_per_hour_cents` in a new immutable ruleset under
`pricing_core/rulesets/`. Ruleset `2026-12-31.2` ships an estimated component from the design
defaults (`2200` / `150` tokens per review, `review_fraction` `1`) using operator model rates in
the Plane `AI_REVIEW_MODEL_COSTS_JSON` shape; measured calibration replaces the estimate in a later
ruleset when Plane volume is available.

## Quotes

- **`POST /v1/token-prices`:** strips the billed hourly review component from `reserve_cents` when
  inferring the inference reference, then adds `aiuditor_review_per_1k_cents` at cost equally to
  input and output per-1k quotes. Review cost is not grossed up by the platform take.
- **`POST /v1/floors`** and pool reserves: optional `aiuditor_review_per_hour_cents` may raise the
  ruleset component (`max(ruleset, override)`; omitted or null uses the ruleset). Hourly review
  passes through at cost into the reserve, grossing up only processor fees when they apply. The
  floors response sets `reserve_includes_aiuditor_review: true`
  when that billed component is included. Reuse that flag on token quotes and round pools so
  inference does not count hourly review twice. Legacy request reserves without the flag still
  receive the current billed hourly component on rounds.
- **Pinned rulesets:** a version that omits `aiuditor`, or pins only zero cent/millicent components
  (for example `2026-12-31.1`), is upgraded from the ruleset active at `round_start` once the
  review ruleset is effective. Historical replay before that time stays unchanged.
- **Round pools:** responses include `reserve_includes_aiuditor_review` for token-quote callers.
- **Fallback routes** include the same review components. Public transparency states review cost is
  included in all per-token and hourly prices, including fallback routes—not only certified pools.

Allowed-model lists do not affect AIuditor; pricing does not model customer model pins for reviews.

## Operator dependencies

Plane `AI_REVIEW_MODEL_COSTS_JSON` must be set for live review attempts. Pricing does not embed
reviewer model rates; estimates and calibration inputs use operator-supplied rates matching that
JSON.