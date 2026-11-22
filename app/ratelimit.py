"""Small in-memory rate limiter for sensitive endpoints (per process; fine for a demo)."""
import functools
import time
from collections import defaultdict, deque

from flask import current_app, render_template, request

_hits = defaultdict(deque)


def reset():
    _hits.clear()


def rate_limit(max_calls, window_seconds, scope="ip"):
    def deco(view):
        @functools.wraps(view)
        def wrapped(*args, **kwargs):
            if not current_app.config.get("RATE_LIMIT_ENABLED", True):
                return view(*args, **kwargs)
            if request.method not in ("POST", "GET") or (scope == "post_only" and request.method != "POST"):
                return view(*args, **kwargs)
            key = (request.endpoint, request.remote_addr)
            q, now = _hits[key], time.monotonic()
            while q and now - q[0] > window_seconds:
                q.popleft()
            if len(q) >= max_calls:
                return render_template("errors/429.html"), 429
            q.append(now)
            return view(*args, **kwargs)
        return wrapped
    return deco
