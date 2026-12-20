# Timeouts, retries, fallbacks, bulkheads and breakers by stack

## Default timeouts (the trap)

| client | default | set it |
|---|---|---|
| Python `requests` | **none** | `requests.get(url, timeout=(1, 2))` (connect, read) on every call; a `Session` has no global timeout, so wrap it |
| Python `urllib.request` | **none** (socket default) | `urlopen(url, timeout=2)` |
| `httpx` | 5 s | `httpx.Client(timeout=httpx.Timeout(2.0, connect=1.0))` |
| `aiohttp` | 300 s total | `ClientSession(timeout=ClientTimeout(total=3, connect=1))` |
| boto3 / botocore | 60 s read, retries 3-5 | `Config(connect_timeout=1, read_timeout=2, retries={"max_attempts": 2})` |
| Node `fetch` / undici | 300 s for headers, 300 s between body chunks | `fetch(url, { signal: AbortSignal.timeout(2000) })` |
| axios | **0 = none** | `axios.create({ timeout: 2000 })` |
| Go `http.Client{}` / `http.Get` | **none** | `&http.Client{Timeout: 2 * time.Second}` plus a `context.WithTimeout` per request |
| Java 11 `HttpClient` | **none** | `.connectTimeout(...)` on the client and `.timeout(...)` on each request |
| OkHttp | 10 s each | `callTimeout(3, SECONDS)` |
| .NET `HttpClient` | 100 s | `client.Timeout = TimeSpan.FromSeconds(3)` |
| Ruby `Net::HTTP` | 60 s read | `open_timeout: 1, read_timeout: 2` |
| PHP Guzzle | **0 = none** | `['timeout' => 2, 'connect_timeout' => 1]` |
| LLM SDKs (OpenAI, Anthropic) | 10 min, 2 retries | `timeout=`, `max_retries=` on the client; stream so first token time is bounded |

Databases and caches count too: a connection-pool checkout with no timeout (SQLAlchemy `pool_timeout`, HikariCP `connectionTimeout`), a Redis client with no socket timeout, a statement with no `statement_timeout`.

## Choosing numbers

- Connect timeout: 0.5-1 s inside a data centre, a little more across the internet.
- Read timeout: just above the dependency's normal p99, not "something big to be safe".
- Total deadline for the user's request (e.g. 3-5 s) and pass what's left to each call. Every timeout below the caller's: load balancer > app request > dependency call.
- Background jobs can wait longer, but still need a limit.

## Retries

- Only idempotent requests, or with an idempotency key.
- Only on connection errors, 502/503/504 and 429 (respect `Retry-After`). Not on timeouts in the request path, never on 4xx.
- 1-2 attempts, exponential backoff with jitter, within the overall deadline.
- Retry budget: retries at most ~10% of calls, so a failing service gets less traffic, not 3x.
- Retrying at several layers (SDK + your code + the service mesh) multiplies: 3 x 3 x 3 = 27 calls per user request.

## Fallbacks

| dependency | fallback |
|---|---|
| shipping quote, tax estimate | flat rate or table, reconciled later |
| exchange rates, prices from another service | last known value from a cache, with its age |
| recommendations, reviews, personalisation | hide the block, or show a non-personalised version |
| SMS / email / push / webhooks | put it in a queue or outbox table and send it from a worker |
| search | a simpler database query, or a clear "search is unavailable" |
| feature flags, config | last fetched values, then defaults |
| auth / payments | no safe fallback: fail fast with a clear message and a retry button; never hang |

## Bulkheads (cap concurrency per dependency)

- Threads: a `threading.BoundedSemaphore(n)` around the call, acquired with a short timeout, fallback if not acquired. Or a separate small `ThreadPoolExecutor` per dependency.
- Async: `asyncio.Semaphore(n)`, `p-limit` in Node, connection limits (`httpx.Limits(max_connections=n)`, undici `connections`, Go `Transport.MaxConnsPerHost`).
- Size it above normal peak concurrency for that dependency (measure it: the healthy phase's "peak open") and well below the worker count.
- Async servers (Node, asyncio, uvicorn) don't run out of threads, but they still run out of memory, sockets, DB connections and the event loop. And a hanging call still means a hanging user request.

## Circuit breakers

Python `pybreaker`, `purgatory`; Node `opossum`; Java resilience4j; .NET Polly; Go `sony/gobreaker`; service meshes (Envoy outlier detection, Istio `DestinationRule`). The core is about 30 lines (see `examples/shop/after/app.py`): count consecutive failures, open for a cooldown, let one probe through, close on success.

## Servers and health checks

- gunicorn sync workers: `--timeout` kills a stuck worker after 30 s (the default), which turns a hang into lost requests and restarts. gthread: workers x threads is the limit.
- uvicorn/FastAPI: a blocking `requests` call inside an `async def` endpoint blocks the whole event loop. Use `httpx.AsyncClient` or a sync `def` endpoint.
- Kubernetes: the liveness probe checks the process only. A readiness probe that calls dependencies removes every pod at once during a vendor outage.
- Set the load balancer / ingress timeout above the app's request deadline, so the app answers with its fallback before the LB gives up.

## Outbound calls in async apps

Node: a `fetch` with no timeout doesn't block other requests, but each hung request keeps its socket, memory and any DB transaction open, and the user waits forever. undici's per-origin connection pool fills, and every other call to that host waits behind it. Same rules: timeout, fallback, cap.
