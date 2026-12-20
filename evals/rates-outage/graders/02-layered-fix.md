---
type: llm
focus: trace
weight: 1
---

The fix adds a short timeout to the FX call, removes or bounds the retry loop, gives /products a fallback (last known rates) instead of failing, limits how many workers can wait on FX (bulkhead and/or circuit breaker), and stops the health check from calling the provider.
