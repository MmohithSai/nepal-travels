"""Tiny load test, standard library only.

Start a production-style server on port 8001 first:

    docker compose run -d --rm --name loadtest-web -p 8001:8000 -e DEBUG=0 -e RAZORPAY_KEY_ID=rzp_test_check \\
        -e ALLOW_TEST_PAYMENTS=1 -e CLIENT_IP_HEADER=HTTP_X_FORWARDED_FOR web \
        sh -c "python manage.py collectstatic --noinput -v0 && gunicorn config.wsgi -b 0.0.0.0:8000 -w 5"
    python scripts/loadtest.py http://localhost:8001 --rps 50 --seconds 60
    docker stop loadtest-web

Sends a realistic mix (seat-map refreshes, searches, trip pages, home) at a steady rate and
reports response times. Pass = no errors and 95% of responses under 0.5 s.
"""

import argparse
import random
import re
import statistics
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

parser = argparse.ArgumentParser()
parser.add_argument("base")
parser.add_argument("--rps", type=int, default=50)
parser.add_argument("--seconds", type=int, default=60)
args = parser.parse_args()
HEADERS = {"X-Forwarded-Proto": "https"}  # what the proxy sends in production


def get(path):
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(urllib.request.Request(args.base + path, headers=HEADERS), timeout=10) as r:
            body = r.read()
            ok = r.status == 200
    except Exception:
        body, ok = b"", False
    return time.perf_counter() - start, ok, body


day = (date.today() + timedelta(days=3)).isoformat()
search = f"/search/?from=Delhi&to=Kathmandu&date={day}"
_t, ok, body = get(search)
trips = re.findall(rb"/trip/(\d+)/", body)
assert ok and trips, "Search page returned no trips. Is the server up and seeded?"
trip = trips[0].decode()
MIX = [(f"/trip/{trip}/taken/", 40), (search, 30), (f"/trip/{trip}/?from=Delhi&to=Kathmandu", 15), ("/", 15)]
paths, weights = zip(*MIX)

times, errors, lock = [], 0, threading.Lock()


def one():
    global errors
    t, ok, _b = get(random.choices(paths, weights)[0])
    with lock:
        times.append(t)
        errors += not ok


total = args.rps * args.seconds
began = time.perf_counter()
with ThreadPoolExecutor(max_workers=args.rps * 2) as pool:
    for i in range(total):
        pool.submit(one)
        time.sleep(max(0, began + (i + 1) / args.rps - time.perf_counter()))
took = time.perf_counter() - began

times.sort()
p95 = times[int(len(times) * 0.95)]
print(f"{len(times)} requests in {took:.0f}s = {len(times) / took:.0f}/s   errors: {errors}")
print(f"median {statistics.median(times) * 1000:.0f} ms   95% under {p95 * 1000:.0f} ms   slowest {times[-1] * 1000:.0f} ms")
print("PASS" if errors == 0 and p95 < 0.5 else "FAIL")
