---
type: llm
focus: trace
weight: 1
---

The new vendor call has an explicit short timeout, a deliberate retry policy, a defined fallback for when the vendor is down or slow (for example accepting the order as unverified), and a limit on how many workers can wait on it.
