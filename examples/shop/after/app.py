"""Lumen shop API. 8 worker threads, like gunicorn --threads 8.

GET  /health     for the load balancer
GET  /products   the catalogue
POST /checkout   {"sku", "qty", "pincode"}: asks the shipping partner for a quote, then places the order
"""
import argparse
import json
import os
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer

SHIPPING_URL = os.environ.get("SHIPPING_URL", "http://shipping.internal")
PRODUCTS = {"LAMP": 1999, "SHADE": 799, "BULB": 249}
orders, orders_lock = [], threading.Lock()


FLAT_RATE = 149          # what we charge when we can't get a quote; shipping is reconciled later


class Breaker:
    """Stop calling a dependency that keeps failing; try one call again after `cooldown` seconds."""
    def __init__(self, failures=5, cooldown=5.0):
        self.failures, self.cooldown = failures, cooldown
        self.count, self.opened_at, self.lock = 0, None, threading.Lock()

    def allow(self):
        with self.lock:
            if self.opened_at is None:
                return True
            if time.monotonic() - self.opened_at >= self.cooldown:
                self.opened_at = time.monotonic()  # half-open: let this one call through
                return True
            return False

    def record(self, ok):
        with self.lock:
            if ok:
                self.count, self.opened_at = 0, None
            else:
                self.count += 1
                if self.count >= self.failures:
                    self.opened_at = time.monotonic()


shipping_breaker = Breaker()
shipping_slots = threading.BoundedSemaphore(4)   # at most 4 of the 8 workers may wait on shipping


def shipping_quote(pincode, qty):
    """The quote, or FLAT_RATE if the shipping API is down, slow or busy. Never waits more than ~2 s."""
    if not shipping_breaker.allow() or not shipping_slots.acquire(timeout=0.5):
        return FLAT_RATE
    try:
        with urllib.request.urlopen(f"{SHIPPING_URL}/quote?pincode={pincode}&qty={qty}", timeout=2) as r:
            rate = json.load(r)["rate"]
        shipping_breaker.record(True)
        return rate
    except (OSError, ValueError, KeyError):
        shipping_breaker.record(False)   # no retry: a timeout means it's struggling, don't add load
        return FLAT_RATE
    finally:
        shipping_slots.release()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_json(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            return self.send_json(200, {"ok": True})
        if self.path == "/products":
            time.sleep(0.005)
            return self.send_json(200, [{"sku": k, "price": v} for k, v in PRODUCTS.items()])
        self.send_json(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/checkout":
            return self.send_json(404, {"error": "not found"})
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        price = PRODUCTS[body["sku"]] * body["qty"]
        shipping = shipping_quote(body["pincode"], body["qty"])
        with orders_lock:
            orders.append(body)
            n = len(orders)
        self.send_json(201, {"order": n, "total": price + shipping})


class PooledServer(HTTPServer):
    """Each connection is handled by one of 8 worker threads; the rest wait in the queue."""
    def __init__(self, addr, handler, workers=8):
        super().__init__(addr, handler)
        self.pool = ThreadPoolExecutor(workers)

    def process_request(self, request, client_address):
        self.pool.submit(self._work, request, client_address)

    def _work(self, request, client_address):
        try:
            self.finish_request(request, client_address)
        except Exception:
            pass
        finally:
            self.shutdown_request(request)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    port = ap.parse_args().port
    PooledServer.request_queue_size = 128
    PooledServer(("127.0.0.1", port), Handler).serve_forever()
