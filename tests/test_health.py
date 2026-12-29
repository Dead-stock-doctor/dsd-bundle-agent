import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.settings import settings
from dsd_contracts import Proposal

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "task_milk.json").read_text())
client = TestClient(app)


def test_health():
    assert client.get("/health").json() == {"service": "bundle_agent", "status": "ok"}


def test_settings_load():
    assert settings.env == "dev" and settings.log_level


def test_a2a_returns_valid_proposal():
    r = client.post("/a2a/tasks", json=FIXTURE)
    p = Proposal.model_validate(r.json())
    assert r.status_code == 200 and p.agent == "bundle" and p.action == "bundle"
    in_stock = {s["sku"] for s in FIXTURE["stock"] if s["units"] > 0}
    assert "MILK-1L" not in in_stock  # D38: the batch is only in task.batch
    assert "MILK-1L" in p.items and set(p.items) <= in_stock | {"MILK-1L"}
    assert p.price >= FIXTURE["limits"]["floor_price"] and p.bundle_price > p.price


def test_metrics_endpoint():
    """D61: every service serves Prometheus metrics at /metrics."""
    from fastapi.testclient import TestClient as _Client

    r = _Client(app).get("/metrics")
    assert r.status_code == 200 and "dsd_llm_calls_total" in r.text
