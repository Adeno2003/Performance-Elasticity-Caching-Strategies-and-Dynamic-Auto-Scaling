import hashlib
import json
import os
import socket
import time
from pathlib import Path

import redis
from flask import Flask, jsonify, make_response, send_file

app = Flask(__name__)
POD = socket.gethostname()
TTL = 60
cache = redis.Redis.from_url(
    os.getenv("REDIS_URL", "redis://redis:6379/0"),
    decode_responses=True, max_connections=24, socket_connect_timeout=1, socket_timeout=1,
)
ITEMS = ["Graph paper", "Pencils", "File folders", "Packing tape", "Index cards"]


def catalog_lookup(item_id):
    # Model a slow inventory read and compute a stable revision for the sample record.
    time.sleep(.5)
    revision = hashlib.pbkdf2_hmac("sha256", str(item_id).encode(), b"shelf-catalog-v1", 120000).hex()[:12]
    return {
        "id": item_id, "item": ITEMS[(item_id - 1) % len(ITEMS)],
        "shelf": f"{chr(65 + item_id % 8)}-{item_id % 40 + 1:02}",
        "on_hand": (item_id * 17) % 129, "revision": revision,
    }


@app.after_request
def headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Pod"] = POD
    return response


@app.get("/")
def index():
    return send_file(Path(__file__).with_name("index.html"))


@app.get("/healthz")
def health():
    return jsonify(status="ok", pod=POD)


@app.get("/readyz")
def ready():
    cache.ping()
    return jsonify(status="ready", pod=POD)


@app.errorhandler(redis.RedisError)
def cache_error(exc):
    app.logger.warning("Redis unavailable (%s)", type(exc).__name__)
    return jsonify(error="Inventory cache is temporarily unavailable."), 503


@app.get("/api/data/<int:item_id>")
def lookup(item_id):
    if not 1 <= item_id <= 999999999:
        return jsonify(error="Use an item number between 1 and 999999999."), 400
    key = f"catalog:v1:{item_id}"
    saved = cache.get(key)
    if saved is None:
        item = catalog_lookup(item_id)
        cache.set(key, json.dumps(item), ex=TTL)
        state = "MISS"
    else:
        item = json.loads(saved)
        state = "HIT"
    response = make_response(jsonify(item))
    response.headers["X-Cache"] = state
    return response
