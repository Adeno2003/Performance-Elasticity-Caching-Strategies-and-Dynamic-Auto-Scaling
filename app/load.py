"""Bounded cold-item traffic for the catalog Service in this Kubernetes namespace."""
import itertools
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.error import URLError
from urllib.request import urlopen

URL = "http://catalog:8080/api/data/"
# Each invocation gets a new ID range. Stop after 120 seconds or 3000 total requests.
ids = itertools.count(10000000 + (time.time_ns() % 800000000))
deadline = time.monotonic() + 120
budget = iter(range(3000))
lock = threading.Lock()


def client():
    counts = {"MISS": 0, "HIT": 0, "errors": 0}
    while time.monotonic() < deadline:
        with lock:
            if next(budget, None) is None:
                break
            number = next(ids)
        try:
            with urlopen(URL + str(number), timeout=8) as res:
                item = json.load(res)
                assert res.status == 200 and item["id"] == number
                counts[res.headers["X-Cache"]] += 1
        except (OSError, URLError, ValueError, AssertionError, KeyError):
            counts["errors"] += 1
    return counts


if __name__ == "__main__":
    with ThreadPoolExecutor(max_workers=10) as pool:
        rows = list(pool.map(lambda _: client(), range(10)))
    total = {k: sum(r[k] for r in rows) for k in rows[0]}
    print(json.dumps(total), flush=True)
    if total["errors"] or not total["MISS"]:
        raise SystemExit(1)
