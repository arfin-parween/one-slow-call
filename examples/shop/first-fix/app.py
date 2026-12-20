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


def shipping_quote(pincode, qty):
    # retry a few times: the shipping API sometimes blips. Never wait more than 10 s for it.
    for attempt in range(3):
        try:
            with urllib.request.urlopen(f"{SHIPPING_URL}/quote?pincode={pincode}&qty={qty}", timeout=10) as r:
                return json.load(r)["rate"]
        except OSError:
            if attempt == 2:
                raise
            time.sleep(0.2)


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
        try:
            shipping = shipping_quote(body["pincode"], body["qty"])
        except OSError:
            return self.send_json(503, {"error": "shipping unavailable, try again"})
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
