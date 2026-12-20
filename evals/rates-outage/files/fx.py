"""Client for the FX rates provider. FX_URL is set per environment."""
import json
import os
import time
import urllib.request

FX_URL = os.environ.get("FX_URL", "https://fx.example.com")


def _get(path):
    for attempt in range(5):  # the provider is flaky, keep trying
        try:
            with urllib.request.urlopen(FX_URL + path) as r:
                return json.load(r)
        except OSError:
            time.sleep(0.1 * attempt)
    raise RuntimeError("fx provider unavailable")


def rate(base, quote):
    if base == quote:
        return 1.0
    return _get(f"/latest?base={base}")["rates"][quote]


def ping():
    return _get("/ping").get("ok", False)
