import asyncio
import json
import os
from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app import agent
from app.main import app
from app.settings import settings
from dsd_contracts import AgentTask, Lesson, StockItem

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "task_milk.json").read_text())
STOCK = {s["sku"]: s for s in FIXTURE["stock"]}


def task(**limits) -> AgentTask:
    t = AgentTask.model_validate(FIXTURE)
    t.limits = t.limits.model_copy(update=limits)
    return t


@pytest.fixture
def azure(monkeypatch):
    monkeypatch.setattr(settings, "azure_openai_endpoint", "https://fake.openai.azure.com")
    monkeypatch.setattr(settings, "azure_openai_api_key", "k")
    monkeypatch.setattr(settings, "azure_openai_api_version", "2024-10-21")
    monkeypatch.setattr(agent, "_llm", None)


def fake_draft(monkeypatch, **kw):
    d = agent.BundleDraft(**{"items": ["MILK-1L", "OATS-500"], "bundle_price": 150, "name": "Overnight oats",
                             "rationale": "milk + oats", "lessons_used": [], **kw})

    async def _d(t):
        return d
    monkeypatch.setattr(agent, "draft_bundle", _d)


def check(p, t):
    assert p.price >= t.limits.floor_price and p.discount <= t.limits.max_cut + 1e-9
    assert abs(p.discount - (1 - p.price / t.batch.list_price)) < 1e-4
    assert p.items[0] == "MILK-1L" or "MILK-1L" in p.items
    assert all(STOCK[i]["units"] > 0 for i in p.items if i != t.batch.sku)  # D38: batch not in stock


async def test_model_network_failure_returns_fallback(azure):
    with respx.mock(assert_all_called=False) as m:
        m.route(host="fake.openai.azure.com").mock(side_effect=httpx.ConnectError("down"))
        p = await agent.propose(task())
    assert p.confidence == 0.3 and p.items == ["MILK-1L", "BREAD-WHT", "OATS-500"]
    # kit list = 60 + 45 + 120 = 225; 85% = 191.25; milk share = 191.25 * 60/225 = 51
    assert (p.bundle_price, p.price, p.discount) == (191.25, 51.0, 0.15)
    check(p, task())


async def test_timeout_returns_fallback(azure, monkeypatch):
    class Slow:
        async def ainvoke(self, *a, **k):
            await asyncio.sleep(5)
    monkeypatch.setattr(agent, "_structured_llm", lambda: Slow())
    monkeypatch.setattr(agent, "LLM_TIMEOUT_S", 0.05)
    assert (await agent.propose(task())).confidence == 0.3


async def test_valid_draft_price_split(monkeypatch):
    fake_draft(monkeypatch, lessons_used=["L1", "invented"])  # L2 was given but not followed
    t = task()
    t.lessons = [Lesson(lesson_id=i, situation="s", advice="a", alpha=3, beta=1, status="active") for i in ("L1", "L2")]
    p = await agent.propose(t)
    # 150 * 60 / 180 = 50
    assert (p.price, p.bundle_price, p.discount, p.confidence) == (50.0, 150.0, 0.1667, 0.5)
    assert p.expected_recovery == 50 * 10 and p.lesson_ids == ["L1"]
    check(p, t)


async def test_floor_raises_price_and_kit(monkeypatch):
    fake_draft(monkeypatch, bundle_price=90)  # share 30 < floor 38 -> 38, kit 38 * 180 / 60 = 114
    p = await agent.propose(task())
    assert (p.price, p.bundle_price) == (38.0, 114.0)


async def test_discount_above_max_cut_is_none(monkeypatch):
    fake_draft(monkeypatch, bundle_price=60)  # share 20 -> floor 38 -> discount .367 > .3
    assert await agent.propose(task(max_cut=0.3)) is None


async def test_kit_never_above_parts(monkeypatch):
    fake_draft(monkeypatch, bundle_price=999)
    p = await agent.propose(task())
    assert (p.price, p.bundle_price, p.discount) == (60.0, 180.0, 0.0)


@pytest.mark.parametrize("items", [["MILK-1L", "GHOST"], ["MILK-1L", "COCOA-100"], ["BREAD-WHT", "OATS-500"],
                                   ["MILK-1L"], ["MILK-1L", "MILK-1L"],
                                   ["MILK-1L", "BREAD-WHT", "OATS-500", "BANANA-6", "SPINACH"]])
async def test_invalid_items_none(monkeypatch, items):
    fake_draft(monkeypatch, items=items)
    assert await agent.propose(task()) is None


def test_api_204_on_invalid(monkeypatch):
    fake_draft(monkeypatch, items=["GHOST", "MILK-1L"])
    assert TestClient(app).post("/a2a/tasks", json=FIXTURE).status_code == 204


def test_fixture_follows_d38():
    assert "MILK-1L" not in STOCK


def with_batch_in_stock(t: AgentTask) -> AgentTask:
    """The pre-D38 shape, with the batch also listed in stock: still accepted."""
    t.stock = [StockItem(sku=t.batch.sku, name=t.batch.name, category=t.batch.category, units=t.batch.units,
                         price=t.batch.price), *t.stock]
    return t


async def test_batch_also_in_stock_still_bundles(monkeypatch):
    fake_draft(monkeypatch)
    p = await agent.propose(with_batch_in_stock(task()))
    assert (p.price, p.bundle_price, p.items) == (50.0, 150.0, ["MILK-1L", "OATS-500"])


async def test_batch_also_in_stock_fallback(azure):
    with respx.mock(assert_all_called=False) as m:
        m.route(host="fake.openai.azure.com").mock(side_effect=httpx.ConnectError("down"))
        p = await agent.propose(with_batch_in_stock(task()))
    assert p.items == ["MILK-1L", "BREAD-WHT", "OATS-500"] and p.price == 51.0


async def test_sold_out_batch_is_none(monkeypatch):
    fake_draft(monkeypatch)
    t = task()
    t.batch = t.batch.model_copy(update={"units": 0})
    assert await agent.propose(t) is None


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("AZURE_OPENAI_API_KEY"), reason="needs Azure OpenAI")
async def test_real_llm_bundle():
    p = await agent.propose(task())
    assert p is None or p.confidence == 0.5


async def test_a_retired_lesson_is_never_shown_or_cited(monkeypatch):
    fake_draft(monkeypatch, lessons_used=["L1", "R1"])
    t = task()
    t.lessons = [Lesson(lesson_id="L1", situation="s", advice="a", alpha=3, beta=1, status="pinned"),
                 Lesson(lesson_id="R1", situation="s", advice="old advice", alpha=1, beta=5, status="retired")]
    assert "R1" not in agent.build_prompt(t) and "L1" in agent.build_prompt(t)
    assert (await agent.propose(t)).lesson_ids == ["L1"]


async def test_model_calls_and_fallbacks_are_counted(azure, monkeypatch):
    """D61: dsd_llm_calls_total{component="bundle_agent"} by outcome."""
    from prometheus_client import REGISTRY

    def n(outcome):
        return REGISTRY.get_sample_value("dsd_llm_calls_total", {"component": "bundle_agent", "outcome": outcome}) or 0

    ok, fb = n("ok"), n("fallback")
    with respx.mock(assert_all_called=False) as m:
        m.route(host="fake.openai.azure.com").mock(side_effect=httpx.ConnectError("down"))
        await agent.propose(task())
    fake_draft(monkeypatch)
    await agent.propose(task())
    assert (n("ok"), n("fallback")) == (ok + 1, fb + 1)
