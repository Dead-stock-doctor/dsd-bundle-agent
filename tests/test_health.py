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
    assert p.items[0] == "MILK-1L" and set(p.items) <= in_stock
    assert p.price >= FIXTURE["limits"]["floor_price"] and p.bundle_price > p.price
