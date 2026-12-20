"""Orders API. 8 worker threads.

GET  /health
GET  /orders/<id>
POST /orders   {"sku", "qty", "address": {"line1", "city", "pincode"}}
"""
import argparse
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer

PRICES = {"LAMP": 1999, "SHADE": 799, "BULB": 249}
orders, lock = {}, threading.Lock()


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
        if self.path.startswith("/orders/"):
            o = orders.get(self.path.rsplit("/", 1)[1])
            return self.send_json(200, o) if o else self.send_json(404, {"error": "not found"})
        self.send_json(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/orders":
            return self.send_json(404, {"error": "not found"})
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with lock:
            oid = str(len(orders) + 1)
            orders[oid] = {"id": oid, "sku": body["sku"], "qty": body["qty"], "address": body["address"],
                           "total": PRICES[body["sku"]] * body["qty"]}
        self.send_json(201, orders[oid])


class PooledServer(HTTPServer):
    request_queue_size = 128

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
    PooledServer(("127.0.0.1", ap.parse_args().port), Handler).serve_forever()
