import pytest

from security import RateLimiter, RequestGate, allowed_hosts, allowed_origins
from database import make_engine


def test_client_churn_cannot_reset_an_active_quota():
    now = [0]
    limiter = RateLimiter(1, max_clients=2, clock=lambda: now[0])
    assert limiter.allow("victim")
    assert not limiter.allow("victim")
    assert limiter.allow("second")
    for n in range(100):
        assert not limiter.allow(f"new-{n}")
    assert not limiter.allow("victim")
    assert len(limiter.clients) == 2
    now[0] = 60
    assert limiter.allow("new-client")
    assert limiter.allow("victim")


def test_request_gate_rejects_instead_of_queueing_and_recovers():
    gate = RequestGate(2)
    assert gate.acquire() and gate.acquire()
    assert not gate.acquire()
    gate.release()
    assert gate.acquire()
    gate.release()
    gate.release()
    assert gate.active == 0


def test_production_host_and_origin_configuration():
    env = {"APP_ENV": "production"}
    with pytest.raises(ValueError, match="ALLOWED_HOSTS"):
        allowed_hosts(env)
    assert allowed_origins(env) == []
    assert allowed_hosts({**env, "RENDER_EXTERNAL_HOSTNAME": "api.onrender.com"}) == ["api.onrender.com"]
    assert allowed_origins({**env, "FRONTEND_URL": "https://dashboard.example.com/"}) == ["https://dashboard.example.com"]
    for value in ("*", "https://example.com", "example.com/path", "example.com:8000"):
        with pytest.raises(ValueError):
            allowed_hosts({**env, "ALLOWED_HOSTS": value})
    for value in ("http://public.example.com", "https://user:pass@example.com", "https://example.com/path"):
        with pytest.raises(ValueError):
            allowed_origins({**env, "FRONTEND_URL": value})


def test_production_database_disallows_plaintext_tls_fallback(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    for mode in ("disable", "allow", "prefer"):
        with pytest.raises(ValueError, match="require TLS"):
            make_engine(f"postgresql://user:pass@localhost/db?sslmode={mode}")


def test_external_workflow_actions_are_immutable_and_checkout_drops_credentials():
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    for path in (root / ".github" / "workflows").glob("*.yml"):
        source = path.read_text()
        actions = re.findall(r"uses:\s+([^\s#]+)", source)
        for action in actions:
            if action.startswith("./"):
                continue
            assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", action), (path.name, action)
        if "actions/checkout@" in source:
            assert source.count("persist-credentials: false") == source.count("actions/checkout@")
