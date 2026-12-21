#!/usr/bin/env python3
"""Take one dependency down while the app is under traffic, and see what happens to everything else.

    python outagecheck.py --serve "python app.py --port {port}" \\
        --dep SHIPPING_URL=stub \\
        --request "GET /products" --request "GET /health" \\
        --request 'POST /checkout {"sku": "LAMP", "qty": 1, "pincode": "302001"}'

Each --dep NAME=TARGET puts a proxy in front of a dependency and passes its address to the app in the
environment variable NAME (the app must read the dependency's base URL from it). TARGET is the real
base URL to forward to (a sandbox, a local container), or "stub" / "stub:<json>" for a built-in fake
that answers 200 after --dep-latency ms.

Three phases: healthy (--healthy s), the outage (--outage s, the first --dep fails as --fault says),
then the dependency is back (--recover s). Requests arrive at --rate per second in turn from the --request
mix, answered or not, and give up after --client-timeout s, like a user or a load balancer. Before the load, each request is sent
alone to learn which dependencies it calls.

--fault:  hang      accept the connection and never answer (a black hole, the worst and most common)
          slow=S    answer after S seconds
          error     answer 503 at once
          reset     close the connection without answering

Exit 1 when the outage spreads: an endpoint that doesn't call the dependency stops working, requests
hang until the client gives up, calls to the dependency pile up, or the app hasn't recovered by the end.
Python 3.8+, standard library only. Works on Windows, Linux and macOS.
"""
import argparse
import http.client
import json
import os
import select
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--serve", required=True, help='command that starts the app; {port} is replaced')
ap.add_argument("--dep", action="append", required=True, help="NAME=URL or NAME=stub[:json]; the first one fails")
ap.add_argument("--request", action="append", required=True, help='"METHOD /path [json body]"')
ap.add_argument("--fault", default="hang")
ap.add_argument("--healthy", type=float, default=5)
ap.add_argument("--outage", type=float, default=15)
ap.add_argument("--recover", type=float, default=15)
ap.add_argument("--rate", type=float, default=40, help="requests per second, spread over the --request mix")
ap.add_argument("--client-timeout", type=float, default=5)
ap.add_argument("--dep-latency", type=float, default=80, help="ms, for stub dependencies")
ap.add_argument("--cwd", default=None)
ap.add_argument("--json", dest="json_out")
a = ap.parse_args()


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# ------------------------------------------------------------------ dependency proxies
release = threading.Event()  # set at the end: hung calls are let go


def wait_or_hangup(conn, seconds):
    """Wait `seconds` (None = until the run ends). True if the caller hung up or the run ended first."""
    end = None if seconds is None else time.monotonic() + seconds
    while end is None or time.monotonic() < end:
        if release.wait(0.1):
            return True
        try:
            r, _, _ = select.select([conn], [], [], 0)
            if r and conn.recv(1, socket.MSG_PEEK) == b"":
                return True  # the app gave up on this call (its timeout fired)
        except OSError:
            return True
    return False


class QuietServer(ThreadingHTTPServer):
    """Keep-alive clients (Node fetch, Go, Java) reset idle connections; that's not an error worth printing."""
    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


class Dep:
    def __init__(self, spec):
        name, _, target = spec.partition("=")
        self.name, self.target = name.strip(), (target.strip() or "stub")
        self.stub = None
        if self.target.startswith("stub"):
            self.stub = self.target[5:] or '{"ok": true}'
        self.mode = "ok"
        self.lock = threading.Lock()
        self.inflight = 0
        self.peak = {}      # phase -> peak concurrent calls
        self.calls = []     # start times
        self.port = free_port()
        dep = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *x):
                pass

            def handle_one(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                with dep.lock:
                    dep.calls.append(time.monotonic())
                    dep.inflight += 1
                    ph = phase_now()
                    dep.peak[ph] = max(dep.peak.get(ph, 0), dep.inflight)
                try:
                    mode = dep.mode
                    if mode == "hang":
                        wait_or_hangup(self.connection, None)
                        return
                    if mode == "reset":
                        try:
                            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
                        except OSError:
                            pass
                        self.close_connection = True
                        self.connection.close()
                        return
                    if mode == "error":
                        return self.reply(503, b'{"error": "unavailable"}')
                    if mode.startswith("slow="):
                        if wait_or_hangup(self.connection, float(mode[5:])):
                            return
                    if dep.stub is not None:
                        time.sleep(a.dep_latency / 1000)
                        return self.reply(200, dep.stub.encode())
                    req = urllib.request.Request(dep.target.rstrip("/") + self.path, data=body or None, method=self.command,
                                                 headers={k: v for k, v in self.headers.items() if k.lower() not in ("host", "content-length", "connection")})
                    try:
                        with urllib.request.urlopen(req, timeout=30) as r:
                            self.reply(r.status, r.read(), r.headers.get("Content-Type"))
                    except urllib.error.HTTPError as e:
                        self.reply(e.code, e.read(), e.headers.get("Content-Type"))
                finally:
                    with dep.lock:
                        dep.inflight -= 1

            def reply(self, code, data, ctype="application/json"):
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", ctype or "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_one

        self.server = QuietServer(("127.0.0.1", self.port), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"


# ------------------------------------------------------------------ phases
T0 = None
t_fault = t_back = t_end = None


def phase_now(t=None):
    if T0 is None:
        return "probe"
    t = time.monotonic() if t is None else t
    if t < t_fault:
        return "healthy"
    if t < t_back:
        return "outage"
    return "after"


# ------------------------------------------------------------------ app
deps = [Dep(s) for s in a.dep]
failing = deps[0]
app_port = free_port()
env = dict(os.environ, **{d.name: d.url for d in deps}, PYTHONUNBUFFERED="1")
cmd = a.serve.replace("{port}", str(app_port))
popen_kw = {}
if os.name == "nt":
    popen_kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    argv = cmd
else:
    popen_kw["start_new_session"] = True
    argv = shlex.split(cmd)
log_path = os.path.join(a.cwd or ".", ".outagecheck-app.log")
log = open(log_path, "w")
proc = subprocess.Popen(argv, cwd=a.cwd, env=env, stdout=log, stderr=subprocess.STDOUT, **popen_kw)


def stop_app():
    if proc.poll() is None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
    try:
        proc.wait(5)
    except Exception:
        pass
    log.close()


def parse_req(r):
    parts = r.split(None, 2)
    method, path = parts[0].upper(), parts[1]
    body = parts[2].encode() if len(parts) > 2 else None
    return {"name": f"{method} {path}", "method": method, "path": path, "body": body}


reqs = [parse_req(r) for r in a.request]


def send(r, timeout):
    t = time.monotonic()
    try:
        c = http.client.HTTPConnection("127.0.0.1", app_port, timeout=timeout)
        hdr = {"Connection": "close"}
        if r["body"] is not None:
            hdr["Content-Type"] = "application/json"
        c.request(r["method"], r["path"], body=r["body"], headers=hdr)
        resp = c.getresponse()
        resp.read()
        c.close()
        out = "ok" if resp.status < 500 else "error"
        return t, time.monotonic(), out, resp.status
    except socket.timeout:
        return t, time.monotonic(), "timeout", None
    except (ConnectionError, http.client.HTTPException, OSError):
        return t, time.monotonic(), "error", None


try:
    deadline = time.monotonic() + 20
    while True:
        if proc.poll() is not None:
            log.flush()
            sys.exit(f"the app exited at startup (code {proc.returncode}); see {log_path}")
        try:
            socket.create_connection(("127.0.0.1", app_port), timeout=0.5).close()
            break
        except OSError:
            if time.monotonic() > deadline:
                sys.exit(f"the app never listened on port {app_port}; see {log_path}")
            time.sleep(0.1)
    time.sleep(0.3)

    # ---- probe: which request calls which dependency
    uses = {}
    for r in reqs:
        before = {d.name: len(d.calls) for d in deps}
        res = send(r, 10)
        time.sleep(0.05)
        uses[r["name"]] = [d.name for d in deps if len(d.calls) > before[d.name]]
        if res[2] != "ok":
            print(f"warning: {r['name']} failed while everything was healthy ({res[3] or res[2]})")

    # ---- load
    T0 = time.monotonic()
    t_fault = T0 + a.healthy
    t_back = t_fault + a.outage
    t_end = t_back + a.recover
    results = []
    rlock = threading.Lock()

    def one(r):
        res = send(r, a.client_timeout)
        with rlock:
            results.append((r["name"],) + res)

    def switcher():
        time.sleep(max(0, t_fault - time.monotonic()))
        failing.mode = a.fault
        time.sleep(max(0, t_back - time.monotonic()))
        failing.mode = "ok"

    # open model: requests keep arriving at --rate per second whether or not earlier ones were answered,
    # the way users (and load balancer health checks) do
    threading.Thread(target=switcher, daemon=True).start()
    threads, k, nxt = [], 0, T0
    while nxt < t_end:
        time.sleep(max(0, nxt - time.monotonic()))
        th = threading.Thread(target=one, args=(reqs[k % len(reqs)],), daemon=True)
        th.start()
        threads.append(th)
        k += 1
        nxt += 1 / a.rate
    for th in threads:
        th.join(max(0.1, a.client_timeout + 2 - max(0, time.monotonic() - t_end)))
    still_hung = failing.inflight
finally:
    release.set()
    stop_app()

try:
    os.remove(log_path)
except OSError:
    pass

# ------------------------------------------------------------------ report
fault_text = {"hang": "hangs (accepts the connection, never answers)", "error": "answers 503 at once",
              "reset": "drops every connection"}.get(a.fault, a.fault.replace("slow=", "answers after ") + " s")
print(f"fault: {failing.name} {fault_text} for {a.outage:g} s, at {a.rate:g} requests/s (clients give up after {a.client_timeout:g} s)")
print("probe: " + "   ".join(f"{n} -> " + (", ".join(u) if u else "no dependency calls") for n, u in uses.items()))
print()

phases = [("healthy", T0, t_fault), ("outage", t_fault, t_back), ("after", t_back, t_end)]


def pct(v, n):
    return f"{100 * v / n:.0f}%" if n else "-"


def p95(xs):
    if not xs:
        return "-"
    xs = sorted(xs)
    v = xs[min(len(xs) - 1, int(len(xs) * 0.95))]
    return f"{v * 1000:.0f}ms" if v < 1 else f"{v:.1f}s"


hdr = f"{'':28}" + "".join(f"{f'{p} ({e - s:g} s)':34}" for p, s, e in phases)
print(hdr)
stats = {}
for r in reqs:
    name = r["name"]
    rows = [x for x in results if x[0] == name]
    tag = "(" + ", ".join(u.replace("_URL", "").lower() for u in uses[name]) + ")" if uses[name] else "(no deps)"
    line = f"{name[:16]:16} {tag[:11]:11}"
    stats[name] = {}
    for p, s, e in phases:
        ph = [x for x in rows if s <= x[1] < e]
        n = len(ph)
        ok = sum(1 for x in ph if x[3] == "ok")
        to = sum(1 for x in ph if x[3] == "timeout")
        er = n - ok - to
        lat = [x[2] - x[1] for x in ph if x[3] == "ok"]
        cell = f"{pct(ok, n)} ok" + (f", p95 {p95(lat)}" if lat else "")
        if to:
            cell += f", {to} hung"
        if er:
            cell += f", {er} err"
        line += f" {cell:33}"
        stats[name][p] = {"n": n, "ok": ok, "timeout": to, "error": er, "p95": p95(lat)}
    # recovery: last failure after the dependency came back
    # normal = answered, and not much slower than when healthy (a backlog of queued requests isn't normal)
    hl = sorted(x[2] - x[1] for x in rows if T0 <= x[1] < t_fault and x[3] == "ok")
    slow_limit = max(1.0, 3 * (hl[min(len(hl) - 1, int(len(hl) * 0.95))] if hl else 0.3))
    after = sorted((x for x in rows if x[1] >= t_back), key=lambda x: x[1])
    fails = [x for x in after if x[3] != "ok" or x[2] - x[1] > slow_limit]
    if not fails:
        rec = 0.0
    elif after[-1] is fails[-1] or fails[-1][1] > t_end - 2:
        rec = None  # still failing when the run ended
    else:
        rec = fails[-1][2] - t_back
    stats[name]["recovered_after"] = rec
    print(line)

dl = f"{'calls to ' + failing.name:28}"
for p, s, e in phases:
    n = sum(1 for c in failing.calls if s <= c < e)
    cell = f"{n / (e - s):.1f}/s, peak {failing.peak.get(p, 0)} open"
    dl += f" {cell:33}"
print(dl)
rl = f"{'back to normal':28}" + " " * 68
worst = [stats[r['name']]['recovered_after'] for r in reqs]
if any(v is None for v in worst):
    rl += " not by the end" + (f": {still_hung} calls from the outage still waiting" if still_hung else "")
else:
    rl += f" after {max(worst):.1f} s"
print(rl)
print()

# ------------------------------------------------------------------ verdict
problems = []
for r in reqs:
    name, st = r["name"], stats[r["name"]]
    o, h = st["outage"], st["healthy"]
    if failing.name not in uses[name] and o["n"]:
        share = o["ok"] / o["n"]
        if share < 0.99:
            problems.append(f"{name} doesn't call {failing.name}, yet only {share:.0%} of its requests worked during the outage: "
                            f"calls to {failing.name} tied up the app's workers.")
    if o["timeout"]:
        problems.append(f"{name}: {o['timeout']} requests got no answer in {a.client_timeout:g} s during the outage. "
                        f"Fail fast or fall back instead of making people wait.")
    if st["recovered_after"] is None:
        problems.append(f"{name} was still failing or slow at the end, {a.recover:g} s after {failing.name} came back.")
hr = sum(1 for c in failing.calls if T0 <= c < t_fault) / a.healthy
orate = sum(1 for c in failing.calls if t_fault <= c < t_back) / a.outage
if hr and orate > hr * 1.5:
    problems.append(f"calls to {failing.name} went from {hr:.1f}/s to {orate:.1f}/s during the outage: "
                    f"retries pile more load on a service that is already struggling.")
if still_hung:
    problems.append(f"{still_hung} calls to {failing.name} started during the outage were still waiting at the end (no timeout).")

if a.json_out:
    with open(a.json_out, "w") as f:
        json.dump({"uses": uses, "stats": stats, "dep_calls": {p: sum(1 for c in failing.calls if s <= c < e) for p, s, e in phases},
                   "peak": failing.peak, "still_hung": still_hung, "problems": problems}, f, indent=1)

if problems:
    for p in problems:
        print("- " + p)
    print(f"\nBROKEN: one failing dependency ({failing.name}) spread to the rest of the app.")
    sys.exit(1)
print(f"OK: while {failing.name} was down, the rest kept working, nothing hung, and it recovered "
      f"after {max(worst):.1f} s.")
