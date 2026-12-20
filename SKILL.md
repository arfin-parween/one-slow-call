---
name: one-slow-call
description: Keep one slow or dead dependency from taking the whole app down. Use when writing or reviewing code that calls another service over the network (payment, shipping, SMS, email, maps, exchange rates, auth, search, an internal microservice, an LLM API, a webhook target), when adding HTTP clients, retries, timeouts or circuit breakers, and on "the whole site went down when X had an outage", "even the health check stopped answering", "requests pile up and never finish", "we had to restart every pod after the vendor recovered", or "one slow API made everything slow". Starts the app under steady traffic, makes the dependency hang, slow down, error or drop connections, and measures what happens to every endpoint, including the ones that never call it, before and after the fix.
---

# one-slow-call

An app has a fixed number of workers: threads, processes, async connections, DB connections. A call to another service with no timeout holds one of them until that service answers. When the service hangs (it accepts the connection and never replies, the most common failure), every request that calls it takes a worker and keeps it. Within seconds all workers are waiting, and pages that never touch that service stop answering too, the health check included. With no timeout, they keep waiting after the service recovers: the app stays down until someone restarts it. Tests use mocks that answer instantly, so none of this shows up.

The script is `scripts/outagecheck.py` (Python 3.8+, standard library only, Windows/Linux/macOS). It works with an app in any language, as long as the app reads each dependency's base URL from an environment variable.

## Workflow

### 1. Find every outbound call

List each network call the code makes, with:

- its **timeout**: none? Many clients have no default. Python `requests`/`urllib`, Node `fetch`, Go `http.Client{}` and Java `HttpClient` wait forever. Some SDKs default to 60 s or more.
- its **retries**: how many, on what, with what backoff? Retrying a timeout multiplies the wait and the load.
- **what the caller does when it fails**: crash with a 500, return an error, or degrade (cached value, default, queue it for later)?
- **which worker pool it runs in**: the same pool as everything else?

### 2. Take the dependency down under traffic

```bash
python scripts/outagecheck.py --serve "python app.py --port {port}" \
  --dep SHIPPING_URL=stub:'{"rate": 99}' \
  --request "GET /products" --request "GET /health" \
  --request 'POST /checkout {"sku": "LAMP", "qty": 1, "pincode": "302001"}'
```

- `--dep NAME=TARGET` puts a proxy in front of the dependency and passes its address in env var `NAME`. TARGET is the real base URL (sandbox, local container), or `stub:<json>` for a fake that answers after `--dep-latency` ms. The first `--dep` is the one that fails. Add the others so they stay healthy.
- `--request` is the traffic mix. Include endpoints that **don't** call the dependency (pages, health check): they show whether the outage spreads.
- `--fault hang` (default; accepts and never answers), `slow=S`, `error` (503), `reset`. Run `hang` first, then `error` (it shows retry storms).
- `--rate` requests/s arrive whether or not earlier ones were answered, like real users. `--client-timeout` is when a user or load balancer gives up (default 5 s).

It first sends each request alone to learn which ones call the dependency. Then it runs three phases (healthy, outage, recovered) and reports for each endpoint: % answered, p95, requests that **hung**, calls to the dependency per second and peak open, and when things were **back to normal**.

### 3. Fix in layers

1. **Timeout on every call**: connect ~1 s, read just above the dependency's normal p99 (often 1-3 s), and a total deadline below the caller's own timeout. Never rely on the library default.
2. **Don't retry blindly.** Retry only idempotent calls, only on connection errors or 503, at most once or twice, with jittered backoff, and within the request's deadline. Don't retry a timeout on the request path.
3. **Fallback**: what does the user get when the dependency is down? A cached or last-known value, a sensible default (flat-rate shipping), the feature hidden, or the work queued for later. A fast clear error only if there is truly no fallback.
4. **Bulkhead**: cap concurrent calls to each dependency (a semaphore, a separate pool or connection limit) below the worker count, so a hang can only take that many workers. Size it above normal peak concurrency.
5. **Circuit breaker**: after N failures in a row, stop calling for a cooldown and use the fallback at once. Let one probe through after the cooldown.
6. **Health checks** must not call dependencies. Liveness checks the process only.

Library equivalents (requests, httpx, aiohttp, Node fetch/undici/axios, Go, Java, .NET Polly, resilience4j, gunicorn/uvicorn worker settings, DB pool timeouts, async apps) are in [references/outages.md](references/outages.md).

**Don't** call these fixes: a timeout alone of 10-30 s (the site is still down for the whole outage, then the backlog hits the recovering service), more workers (the outage just takes a few seconds longer to fill them), retries on timeouts, a health check that pings dependencies (the orchestrator restarts every healthy pod during a vendor outage), or catching the error and returning 500 after 30 s.

### 4. Run it again

Same command, then with `--fault error` and `--fault slow=3`. Endpoints that don't use the dependency must stay at 100% with nothing hung. Endpoints that do must answer fast with a fallback or a clear error. Calls to the dependency must not rise during the outage. Everything must be back to normal within seconds of recovery. Run the tests too.

### 5. Report

```
                              before                 first fix (timeout=10)    after
GET /products during outage   4% answered            4% answered               100%
POST /checkout during outage  0%, 200 hung           0%, 200 hung              100% (flat-rate shipping)
back to normal after outage   never (restart)        10.3 s                    0.0 s
```

## Writing new code

Every new outbound call gets, from the start, a timeout, a decision about retries, a fallback, and a cap on concurrency. Then run outagecheck with the new dependency hanging before calling it done.

## Scope

- One instance, local or staging. It doesn't simulate the load balancer, autoscaling or other pods.
- The app must take the dependency's base URL from an env var. For SDKs with a hardcoded host, most accept a base URL or proxy option; set it to the env var.
- Fails one dependency per run. Run once per dependency.
