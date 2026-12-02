"""Bounded API admission controls. Deploy shared/edge limits across workers."""
from collections import OrderedDict
from threading import Lock
import time


class RateLimiter:
    def __init__(self, requests_per_minute=120, max_clients=10000, clock=time.monotonic):
        if requests_per_minute < 1 or max_clients < 1:
            raise ValueError("Rate limits and client capacity must be positive")
        self.limit = requests_per_minute
        self.max_clients = max_clients
        self.clock = clock
        self.clients = OrderedDict()
        self.lock = Lock()

    def allow(self, client):
        now = self.clock()
        with self.lock:
            # Entries are ordered by expiry, not last use. Never evict an active
            # quota: client churn must not reset someone else's exhausted quota.
            while self.clients:
                first, (started, _) = next(iter(self.clients.items()))
                if now - started < 60:
                    break
                del self.clients[first]
            current = self.clients.get(client)
            if current is None:
                if len(self.clients) >= self.max_clients:
                    return False
                current = (now, 0)
            started, count = current
            allowed = count < self.limit
            self.clients[client] = (started, count + 1 if allowed else count)
            return allowed


class RequestGate:
    """Reject excess work immediately instead of keeping an unbounded wait queue."""
    def __init__(self, capacity=16):
        if capacity < 1:
            raise ValueError("Concurrent request capacity must be positive")
        self.capacity = capacity
        self.active = 0
        self.lock = Lock()

    def acquire(self):
        with self.lock:
            if self.active >= self.capacity:
                return False
            self.active += 1
            return True

    def release(self):
        with self.lock:
            self.active -= 1


def allowed_hosts(environ):
    """Accept only explicitly named production hosts (Render supplies its hostname)."""
    import ipaddress
    import re
    production = environ.get("APP_ENV", "development").lower() == "production"
    configured = environ.get("ALLOWED_HOSTS") or environ.get("RENDER_EXTERNAL_HOSTNAME")
    if not configured:
        if production:
            raise ValueError("Set ALLOWED_HOSTS to the API hostname in production")
        return ["localhost", "127.0.0.1", "::1", "testserver"]
    hosts = [value.strip().lower() for value in configured.split(",") if value.strip()]
    if not hosts:
        raise ValueError("ALLOWED_HOSTS must contain a hostname")
    for host in hosts:
        candidate = host[2:] if host.startswith("*.") else host
        try:
            ipaddress.ip_address(candidate.strip("[]"))
        except ValueError:
            if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", candidate):
                raise ValueError("ALLOWED_HOSTS accepts hostnames, not URLs or global wildcards")
    return hosts


def allowed_origins(environ):
    import ipaddress
    from urllib.parse import urlsplit
    production = environ.get("APP_ENV", "development").lower() == "production"
    origins = [] if production else ["http://localhost:3000"]
    value = environ.get("FRONTEND_URL")
    if value:
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
                or parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            raise ValueError("FRONTEND_URL must be an HTTP(S) origin without credentials or a path")
        parsed.port  # reject malformed/out-of-range ports
        try:
            local = ipaddress.ip_address(parsed.hostname).is_loopback
        except ValueError:
            local = parsed.hostname == "localhost"
        if production and parsed.scheme != "https" and not local:
            raise ValueError("Production FRONTEND_URL must use HTTPS (except loopback development)")
        origins.append(value.rstrip("/"))
    return list(dict.fromkeys(origins))
