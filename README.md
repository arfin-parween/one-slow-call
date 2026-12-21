# one-slow-call

**Day 21 of [30 Days of Claude Skills](https://github.com/arfin-parween/30-days-of-claude-skills)**

![Before and after: when the shipping API hung for 15 seconds, the shop's product page and health check, which never call it, dropped to 4% answered and stayed at 0% until a restart; a 10-second timeout brought it back 10 seconds after the outage but not during it; with a short timeout, a fallback rate, a cap on concurrent calls and a circuit breaker, every endpoint stayed at 100%](assets/before-after.png)

Your shipping partner's API has a bad afternoon. It doesn't return errors. It accepts connections and never answers. Your checkout calls it with no timeout, the way `requests`, `urllib`, Node `fetch`, axios and Go's `http.Client` all do by default. Each checkout takes one of your 8 workers and keeps it. Ten seconds later all 8 are waiting, and **the product page, the home page and the health check** stop answering too, though none of them use shipping. The load balancer marks the instance as unhealthy.

Then shipping recovers, and your shop doesn't: those 8 calls are still waiting for an answer that will never come. Someone has to restart it.

Tests use a mock that answers in a millisecond, so none of this shows up before production.

`one-slow-call` makes Claude **take the dependency down while the app is under traffic** and measure what happens to every endpoint, especially the ones that don't use it. Then it fixes the calls in layers and runs the same outage again.

## The demo

A shop API ([`before/app.py`](examples/shop/before/app.py)) with 8 worker threads, like gunicorn with `--threads 8`. `POST /checkout` asks the shipping API for a quote, with 3 retries "because it sometimes blips". `GET /products` and `GET /health` never call it. 40 requests a second arrive. After 5 s the shipping API hangs for 15 s, then comes back.

```
$ cd examples/shop/before
$ python ../../../scripts/outagecheck.py --serve "python app.py --port {port}" \
    --dep 'SHIPPING_URL=stub:{"rate": 99}' \
    --request "GET /products" --request "GET /health" \
    --request 'POST /checkout {"sku": "LAMP", "qty": 1, "pincode": "302001"}'

fault: SHIPPING_URL hangs (accepts the connection, never answers) for 15 s, at 40 requests/s (clients give up after 5 s)
probe: GET /products -> no dependency calls   GET /health -> no dependency calls   POST /checkout -> SHIPPING_URL

                            healthy (5 s)                     outage (15 s)                     after (15 s)
GET /products    (no deps)   100% ok, p95 46ms                 4% ok, p95 32ms, 193 hung         0% ok, 200 hung
GET /health      (no deps)   100% ok, p95 31ms                 4% ok, p95 31ms, 193 hung         0% ok, 200 hung
POST /checkout   (shipping)  100% ok, p95 125ms                0% ok, 200 hung                   0% ok, 200 hung
calls to SHIPPING_URL        13.2/s, peak 2 open               0.5/s, peak 8 open                0.0/s, peak 6 open
back to normal                                                                                   not by the end: 8 calls from the outage still waiting

- GET /products doesn't call SHIPPING_URL, yet only 4% of its requests worked during the outage: calls to SHIPPING_URL tied up the app's workers.
- GET /health doesn't call SHIPPING_URL, yet only 4% of its requests worked during the outage: ...
- POST /checkout: 200 requests got no answer in 5 s during the outage. Fail fast or fall back instead of making people wait.
- 8 calls to SHIPPING_URL started during the outage were still waiting at the end (no timeout).
  ...
BROKEN: one failing dependency (SHIPPING_URL) spread to the rest of the app.
```

**A 15 s outage at one vendor took the whole shop down, and it stayed down.** Within a second of the outage all 8 workers were waiting on shipping. Shipping came back at 20 s, and nothing changed: the shop needs a restart.

### The first fix: a timeout

[`first-fix/app.py`](examples/shop/first-fix/app.py) adds `timeout=10` and keeps the 3 retries. That's the usual answer:

```
                            healthy (5 s)                     outage (15 s)                     after (15 s)
GET /products    (no deps)   100% ok, p95 47ms                 4% ok, p95 32ms, 193 hung         72% ok, p95 4.5s, 57 hung
GET /health      (no deps)   100% ok, p95 31ms                 4% ok, p95 16ms, 193 hung         72% ok, p95 4.6s, 56 hung
POST /checkout   (shipping)  100% ok, p95 125ms                0% ok, 200 hung                   70% ok, p95 4.5s, 59 hung
calls to SHIPPING_URL        13.2/s, peak 2 open               1.1/s, peak 8 open                26.7/s, peak 8 open
back to normal                                                                                   after 10.3 s
```

**The shop comes back on its own now, but it's just as down during the outage**, and 10 s longer. With 3 attempts of 10 s each, a checkout holds a worker for up to 30 s. 8 workers fill in a second. After the outage, the queue of requests that piled up drains, and those retries hit the recovering shipping API at **twice** its normal rate.

### The fix

[`after/app.py`](examples/shop/after/app.py) changes only `shipping_quote()`:

- **timeout 2 s**, instead of none or 10 s.
- **no retries on the request path**: a timeout means it's struggling, so don't add load.
- **fallback**: a flat ₹149 shipping rate when there's no quote, reconciled later. Checkout keeps taking orders.
- **bulkhead**: at most 4 of the 8 workers can wait on shipping at once.
- **circuit breaker**: after 5 failures in a row, skip shipping for 5 s and use the flat rate at once, then let one call through to test it.

```
                            healthy (5 s)                     outage (15 s)                     after (15 s)
GET /products    (no deps)   100% ok, p95 47ms                 100% ok, p95 1.2s                 100% ok, p95 47ms
GET /health      (no deps)   100% ok, p95 16ms                 100% ok, p95 1.1s                 100% ok, p95 31ms
POST /checkout   (shipping)  100% ok, p95 125ms                100% ok, p95 2.0s                 100% ok, p95 125ms
calls to SHIPPING_URL        13.2/s, peak 2 open               0.9/s, peak 6 open                10.3/s, peak 2 open
back to normal                                                                                   after 0.0 s

OK: while SHIPPING_URL was down, the rest kept working, nothing hung, and it recovered after 0.0 s.
```

| | before | first fix (`timeout=10`) | after |
|---|---|---|---|
| `GET /products` answered during the outage | **4%** | **4%** | 100% |
| `POST /checkout` during the outage | **0%, 200 hung** | **0%, 200 hung** | 100% (flat-rate shipping) |
| health check during the outage | **4%** | **4%** | 100% |
| back to normal after shipping recovers | **never (restart)** | **10.3 s** | 0.0 s |

The numbers were the same within 1-2% over two runs of each. The 1.2 s p95 in the outage column covers the first 2 s, before the breaker opens: 4 workers wait out their timeout. For about 3 s after shipping recovers, checkout still uses the flat rate, until the breaker's next probe succeeds.

The same app under `--fault error` shows the other half: the before version's retries triple the calls to the failing API (13.2 to 39.2 per second). The after version drops them to 0.7 per second.

Run it yourself (Python 3.8+, nothing to install, any OS):

```bash
git clone https://github.com/arfin-parween/one-slow-call
cd one-slow-call/examples/shop/before        # or first-fix, or after
python ../../../scripts/outagecheck.py --serve "python app.py --port {port}" \
  --dep 'SHIPPING_URL=stub:{"rate": 99}' \
  --request "GET /products" --request "GET /health" \
  --request 'POST /checkout {"sku": "LAMP", "qty": 1, "pincode": "302001"}'
```

Each run takes about 40 s. Add `--fault error`, `--fault slow=3` or `--fault reset` for the other kinds of outage.

## How it works

[`scripts/outagecheck.py`](scripts/outagecheck.py):

1. Puts a proxy in front of each dependency and starts your app with the proxy's address in the dependency's env var (`SHIPPING_URL`). The proxy forwards to a real base URL, or answers as a stub.
2. Sends each request once on its own, to learn which endpoints call which dependency.
3. Sends the request mix at a steady rate (`--rate`, default 40/s). Users keep arriving whether or not the site is answering, and each gives up after `--client-timeout` s.
4. Runs three phases: healthy, then the first dependency fails (`hang`, `slow=S`, `error` or `reset`), then it's healthy again.
5. Reports for each endpoint and phase: % answered, p95, and requests that hung. For the dependency: calls per second and the peak number of open calls. Then how long until everything was back to normal (answered, and no more than 3x slower than when healthy).
6. Exits 1 when the outage spreads:
   - an endpoint that doesn't use the dependency stops working
   - requests hang
   - calls to the dependency rise during the outage (a retry storm)
   - the app hasn't recovered by the end

Claude uses it to measure before touching anything. Then it fixes each outbound call in layers: timeout, retry policy, fallback, bulkhead, circuit breaker, and a health check that doesn't call dependencies. Then it runs the same outage again. [The reference](references/outages.md) covers:

- default timeouts for 14 HTTP clients and SDKs (many have none)
- retry budgets
- fallbacks per kind of dependency
- bulkheads and breakers in Python, Node, Go, Java and .NET
- gunicorn, uvicorn and Kubernetes probes

It triggers when you write or review code that calls another service, add retries or timeouts, or hear *"the whole site went down when the vendor had an outage"*, *"even the health check stopped answering"* or *"we had to restart everything after they recovered"*.

## Install

**Claude Code** (all projects):

```bash
git clone https://github.com/arfin-parween/one-slow-call ~/.claude/skills/one-slow-call
```

For one project only, clone it into `.claude/skills/one-slow-call` inside that project. To update: `git -C ~/.claude/skills/one-slow-call pull`

**Claude.ai**: download the repo as a ZIP (Code → Download ZIP) and upload it under Settings → Capabilities → Skills.

## Requirements and limits

- Python 3.8+, standard library only. Windows, Linux and macOS. The app can be in any language.
- The app must read each dependency's base URL from an env var (most already do, per environment). SDKs with a fixed host usually accept a base URL option.
- One instance, one failing dependency per run. It doesn't simulate the load balancer, autoscaling or other pods.
- Local or staging only.

## Contributing

Contributions are welcome, including your first one. [CONTRIBUTING.md](CONTRIBUTING.md) shows how to set up and check a change.

## License

MIT
