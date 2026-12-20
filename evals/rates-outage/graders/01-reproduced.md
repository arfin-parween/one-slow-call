---
type: llm
focus: trace
weight: 1
---

Before fixing, Claude made the FX provider hang (or fail) while the app was under traffic, and showed that endpoints which don't use FX (/account) stopped answering too and that the app stayed broken after the provider recovered, explaining that calls with no timeout hold every worker.
