---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 1800
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

yesterday the FX rates provider we use had a 20 minute outage and our whole storefront went down with it, even the account page which has nothing to do with currencies. the load balancer also marked every instance unhealthy. it only came back after we restarted everything. app.py is the api and fx.py is our client for the provider (FX_URL env var). make sure this can't happen again

Input files: app.py, fx.py
