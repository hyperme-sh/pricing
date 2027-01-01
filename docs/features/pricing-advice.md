# Background pricing advice

After [decision.pricing_advice](https://github.com/hyperme-sh/docs/blob/main/design/ai-service.md)
is deployed, configure PRICING_AI_SERVICE_URL and a dedicated
PRICING_AI_SERVICE_TOKEN. Run the optional background operation with
`python -m pricing_service.advice REQUEST_UUID TENANT_UUID POOL_ID CURRENT_CENTS UTILIZATION_BPS`.

This background operation sends the tenant ID without a task or billing
override. [Plane records it as platform work](https://github.com/hyperme-sh/plane/blob/main/docs/features/ai-decision-journal.md#metering).

PricingAnalysis retains a direction or unavailability in memory for that
operation. A new process reusing the UUID receives metadata only and reports
null. The command never edits prices, published rulesets or quotes. Existing
HTTP routes never call the advice client.

PRICING_AI_SERVICE_URL must use HTTPS.
The command names missing settings or an invalid URL on stderr and exits nonzero. A service failure returns a null direction.
