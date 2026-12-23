"""bundle_agent (C, :8202): Bundle & Recipe agent (LLM)."""
from fastapi import FastAPI

from dsd_contracts import AgentTask, Proposal

from .logging_setup import setup_logging
from .settings import settings

SERVICE = "bundle_agent"
log = setup_logging(SERVICE, settings.log_level)
app = FastAPI(title=SERVICE, description="Bundle & Recipe agent (LLM)")


@app.get("/health")
async def health() -> dict:
    return {"service": SERVICE, "status": "ok"}


@app.post("/a2a/tasks", response_model=Proposal, responses={204: {"description": "No proposal"}})
async def a2a_task(task: AgentTask) -> Proposal:
    # Milestone 1 stub: the batch plus the first other in-stock item, batch item at 10 % off list.
    b = task.batch
    other = next((s for s in task.stock if s.sku != b.sku and s.units > 0), None)
    items = [b.sku] + ([other.sku] if other else [])
    price = max(round(b.list_price * 0.9, 2), task.limits.floor_price)
    bundle_price = round(price + (other.price if other else 0), 2)
    log.info(f"stub bundle {items}", extra={"run_id": task.run_id})
    return Proposal(agent="bundle", batch_id=b.batch_id, action="bundle", price=price,
                    discount=round(1 - price / b.list_price, 4), bundle_price=bundle_price, items=items,
                    expected_recovery=round(price * min(b.units, 10), 2), confidence=0.5,
                    rationale="Stub: fixed two-item bundle.")
