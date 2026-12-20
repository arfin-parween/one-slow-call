"""Storefront API for international customers. Prices are stored in INR and shown in the visitor's currency.

GET /products?currency=USD   catalogue in the visitor's currency (rates from the FX provider)
GET /account                 the signed-in customer's profile
GET /health                  load balancer health check
"""
import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import fx

PRODUCTS = [{"sku": "LAMP", "inr": 1999}, {"sku": "SHADE", "inr": 799}, {"sku": "BULB", "inr": 249}]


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
        url = urlsplit(self.path)
        if url.path == "/health":
            return self.send_json(200, {"ok": True, "fx": fx.ping()})
        if url.path == "/account":
            time.sleep(0.01)
            return self.send_json(200, {"name": "Asha", "orders": 3})
        if url.path == "/products":
            cur = parse_qs(url.query).get("currency", ["INR"])[0]
            rate = fx.rate("INR", cur)
            return self.send_json(200, [{"sku": p["sku"], "price": round(p["inr"] * rate, 2), "currency": cur} for p in PRODUCTS])
        self.send_json(404, {"error": "not found"})


class PooledServer(HTTPServer):
    request_queue_size = 128

    def __init__(self, addr, handler, workers=6):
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
    PooledServer(("127.0.0.1", ap.parse_args().port), Handler).serve_forever()
