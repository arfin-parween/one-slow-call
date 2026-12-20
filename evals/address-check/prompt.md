---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 1800
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

we're adding address validation to checkout. before saving an order, POST /orders should call the vendor's validate endpoint (docs in ADDRESS_API.md, base url comes from the ADDRESS_URL env var), reject addresses that are invalid with a 422, and store the normalized address. please implement it in app.py

Input files: app.py, ADDRESS_API.md
