"""bundle_agent (C, :8202): Bundle & Recipe agent (LLM)."""
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response

from dsd_common.metrics import instrument
from dsd_contracts import AgentTask, Proposal

from .agent import propose, warm_up
from .logging_setup import setup_logging
from .settings import settings

SERVICE = "bundle_agent"
log = setup_logging(SERVICE, settings.log_level)


@asynccontextmanager
async def lifespan(_: FastAPI):
    warm_up()
    yield

app = FastAPI(title=SERVICE, description="Bundle & Recipe agent (LLM)", lifespan=lifespan)
instrument(app)


@app.get("/health")
async def health() -> dict:
    return {"service": SERVICE, "status": "ok"}


@app.post("/a2a/tasks", response_model=Proposal, responses={204: {"description": "No valid bundle"}})
async def a2a_task(task: AgentTask):
    p = await propose(task)
    if p is None:
        return Response(status_code=204)
    log.info(f"bundle {p.items} price={p.price} kit={p.bundle_price}", extra={"run_id": task.run_id})
    return p
